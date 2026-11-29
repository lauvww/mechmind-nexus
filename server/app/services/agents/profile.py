"""机理智枢：学习情况抽取 Agent（增量、静默、与问答解耦）。

职责边界：**只做画像抽取**，不回答专业问题、不产生对话气泡。
问答由 :mod:`app.services.agents.tutor` 负责，两者共享 ``user_id`` 与同一份画像。

三条硬约束：

1. **不做关键词判断**。有没有可记录的信息、记什么、置信度多少，全部由模型
   在固定 JSON 结构下判断；没有任何词表/正则参与决策。词表永远列不全，
   把"判断"写死成规则只会不断打补丁。
2. **没有可靠信息就不写库**。模型返回的六个字段全空时直接返回 None，
   不为了"更新而更新"；``confidence`` 全 0 同样视为无增量。
3. **不推断掌握程度**。只记录学生自己明确说过的内容；"学生问了齿轮题"
   不能推出"他掌握了齿轮"，也不能推出"他薄弱"。这一点写进提示词。

并发安全：写库用 ``revision`` 做乐观并发控制（读-合并-条件更新，冲突重试），
避免两轮问答同时更新时旧画像覆盖新画像。同一句话重复提交用
``last_evidence_hash`` 去重，不会把同一句话记两遍。
"""

from __future__ import annotations

import hashlib
import logging
from typing import Optional

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.db import engine
from app.models import LearningProfile
from app.models.profile import PROFILE_DIMENSIONS
from app.models.user import utcnow
from app.services.llm import gateway
from app.services.agents.runtime import profile_summary
from app.services.llm.async_bridge import run_async
from app.services.agents.validators import (
    ValidationFailure,
    extract_json,
    validate_profile,
)

logger = logging.getLogger(__name__)

# 乐观并发重试次数：两轮问答几乎同时完成时可能撞一次，重试足够。
MAX_UPDATE_RETRIES = 3

PROFILE_SYSTEM_PROMPT = (
    "你是一名学习分析专家。任务：从「学生这句话」里提取**学生明确说过的关于自己的信息**，"
    "严格返回 JSON，不要输出任何额外文字。\n"
    "JSON 字段（全部必填）：\n"
    "{\n"
    '  "knowledge_base": "学生自述已掌握的先修知识；没说就空字符串",\n'
    '  "cognitive_style": "学生自述偏好的讲解方式（视觉/文字/动手/逻辑推导）；没说就空字符串",\n'
    '  "pace": "学生自述可投入的学习节奏与时间；没说就空字符串",\n'
    '  "goal": "学生自述的学习目标；没说就空字符串",\n'
    '  "weaknesses": ["学生自述的薄弱环节"],\n'
    '  "interests": ["学生自述的兴趣方向"],\n'
    '  "confidence": {"knowledge_base": 0.0, "cognitive_style": 0.0, "pace": 0.0, '
    '"goal": 0.0, "weaknesses": 0.0, "interests": 0.0}\n'
    "}\n"
    "规则：\n"
    "1. 只记录学生**明确说过的关于自己**的信息。学生问的知识内容不属于个人信息。\n"
    "2. 学生只是提问（例如「齿轮的失效形式有哪些」）→ 六个字段全部留空、置信度全 0。\n"
    "3. 不得由提问内容推断学生的水平、薄弱点或兴趣；不得判断他掌握了什么。\n"
    "4. 置信度 0~1：明确直述 0.7~0.9；只说了一部分 0.4~0.6；没有信息必须 0。\n"
    "5. 不要臆测，不要为了填满字段而编造。"
)


# ---------------------------------------------------------------------------
# 读取
# ---------------------------------------------------------------------------


def get_profile(session: Session, user_id: int) -> Optional[LearningProfile]:
    """读取用户画像（不存在返回 None）。"""
    return session.exec(
        select(LearningProfile).where(LearningProfile.user_id == user_id)
    ).first()


# ---------------------------------------------------------------------------
# 抽取
# ---------------------------------------------------------------------------


def _digest(text: str) -> str:
    """同一句话的去重指纹（防止重试/重复提交把同一句记两遍）。"""
    body = " ".join((text or "").split())
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _has_signal(parsed: dict) -> bool:
    """模型是否真的抽到了**可靠**信息：非空且对应置信度 > 0。

    文件头承诺“六维全空且 confidence 全 0 视为没有增量”；只检查文本非空会
    让“有文字但置信度 0”的模型输出也落库，违背“没有可靠信息就不写库”。
    """
    confidence = parsed.get("confidence") or {}
    for dim in PROFILE_DIMENSIONS:
        value = parsed.get(dim)
        if float(confidence.get(dim, 0.0) or 0.0) <= 0:
            continue
        if isinstance(value, list) and any(str(item).strip() for item in value):
            return True
        if isinstance(value, str) and value.strip():
            return True
    return False


def merge_dimensions(old: dict, new: dict) -> dict:
    """合并新旧画像：标量只补不覆盖，列表维度做并集去重。"""
    defaults = {
        dim: ([] if dim in ("weaknesses", "interests") else "")
        for dim in PROFILE_DIMENSIONS
    }
    merged = {**defaults, **(old or {})}
    for dim in PROFILE_DIMENSIONS:
        value = new.get(dim)
        if isinstance(value, list):
            if value:
                # 列表维度是“学生说过的薄弱/兴趣”：新旧取并集，
                # 不能后一句把前一句整段覆盖掉。
                previous = merged.get(dim) or []
                merged[dim] = list(dict.fromkeys(
                    [str(item) for item in previous if str(item).strip()]
                    + [str(item) for item in value if str(item).strip()]
                ))
        elif isinstance(value, str):
            if value.strip():
                merged[dim] = value.strip()
        elif value is not None:
            merged[dim] = value
        merged.setdefault(dim, defaults[dim])
    return merged


def _build_messages(existing: Optional[LearningProfile], text: str) -> list[dict[str, str]]:
    messages: list[dict[str, str]] = [
        {"role": "system", "content": PROFILE_SYSTEM_PROMPT}
    ]
    if existing is not None and existing.dimensions:
        messages.append(
            {
                "role": "system",
                "content": "当前已知情况（仅供对照，不要重复记录）：\n"
                + profile_summary(existing.dimensions, existing.confidence or {}),
            }
        )
    messages.append({"role": "user", "content": f"学生这句话：{text}"})
    return messages


def extract_increment(session: Session, *, user_id: int, text: str) -> Optional[dict]:
    """调用模型抽取画像增量；没有可靠信息返回 None。

    模型不可用或结构不合法时同样返回 None——**不退回规则猜测**：
    猜出来的画像会污染后续所有资源生成与路径规划，代价远大于"这次没记住"。
    """
    existing = get_profile(session, user_id)
    result = run_async(
        gateway.generate(
            session,
            user_id=user_id,
            messages=_build_messages(existing, text),
            model_tier="fast",
            json_schema={"type": "object"},
            temperature=0.0,
        )
    )
    if result.degraded:
        logger.info("画像抽取跳过：LLM 不可用（%s）", result.reason)
        return None
    try:
        parsed = validate_profile(extract_json(result.text)).model_dump()
    except ValidationFailure as exc:
        logger.info("画像抽取跳过：结构不合法（%s）", exc.reason)
        return None
    if not _has_signal(parsed):
        return None
    return parsed


# ---------------------------------------------------------------------------
# 合并与写库（乐观并发）
# ---------------------------------------------------------------------------


def _merge_confidence(old: dict, incoming: dict) -> dict:
    """置信度只升不降：已确认过的信息不会因为一次模糊表述被降级。"""
    merged = dict(old or {})
    for dim in PROFILE_DIMENSIONS:
        previous = float(merged.get(dim, 0.0) or 0.0)
        value = float((incoming or {}).get(dim, 0.0) or 0.0)
        merged[dim] = round(max(previous, value), 4)
    return merged


def persist_increment(
    session: Session,
    *,
    user_id: int,
    parsed: dict,
    evidence_hash: str,
) -> Optional[LearningProfile]:
    """把增量合并进画像并落库；并发冲突时重试。

    返回更新后的画像；若画像已包含同一句话（hash 相同）则返回 None。
    """
    for _ in range(MAX_UPDATE_RETRIES):
        session.expire_all()
        existing = get_profile(session, user_id)
        if existing is None:
            record = LearningProfile(
                user_id=user_id,
                dimensions=merge_dimensions({}, parsed),
                confidence=_merge_confidence({}, parsed.get("confidence", {})),
                revision=1,
                last_evidence_hash=evidence_hash,
                updated_by_agent="agent:profile",
                created_at=utcnow(),
                updated_at=utcnow(),
            )
            try:
                session.add(record)
                session.commit()
                session.refresh(record)
                return record
            except IntegrityError:
                # 只有唯一约束冲突（并发首次插入）才重试；其他错误直接暴露。
                session.rollback()
                continue
            except Exception:
                session.rollback()
                logger.warning("画像首次写入失败（不重试）", exc_info=True)
                return None

        if existing.last_evidence_hash == evidence_hash:
            return None  # 同一句话已经处理过
        dimensions = merge_dimensions(existing.dimensions or {}, parsed)
        confidence = _merge_confidence(
            existing.confidence or {}, parsed.get("confidence", {})
        )
        now = utcnow()
        result = session.exec(
            update(LearningProfile)
            .where(
                LearningProfile.id == existing.id,
                LearningProfile.revision == existing.revision,
            )
            .values(
                dimensions=dimensions,
                confidence=confidence,
                revision=existing.revision + 1,
                last_evidence_hash=evidence_hash,
                updated_by_agent="agent:profile",
                updated_at=now,
            )
        )
        if result.rowcount:  # type: ignore[union-attr]
            session.commit()
            session.expire_all()
            return get_profile(session, user_id)
        session.rollback()  # revision 被别人推进了，重读再合并
    logger.warning("画像更新连续冲突 %s 次，放弃本次增量", MAX_UPDATE_RETRIES)
    return None


# ---------------------------------------------------------------------------
# 入口：后台执行（不阻塞答疑）
# ---------------------------------------------------------------------------


def learn_from_question(user_id: int, text: str) -> Optional[LearningProfile]:
    """在独立会话里跑一次增量抽取 + 落库（供后台任务/线程调用）。

    任何异常都在这里拦住并记日志：画像失败绝不影响已经完成的问答。
    """
    body = (text or "").strip()
    if not body:
        return None
    try:
        with Session(engine) as session:
            parsed = extract_increment(session, user_id=user_id, text=body)
            if parsed is None:
                return None
            return persist_increment(
                session, user_id=user_id, parsed=parsed, evidence_hash=_digest(body)
            )
    except Exception as exc:  # noqa: BLE001 - 后台任务不能把异常抛给调用方
        logger.warning("学习情况后台更新失败（不影响答疑）：%s", exc)
        return None


async def learn_from_question_async(user_id: int, text: str) -> Optional[LearningProfile]:
    """异步包装：在线程里跑同步的数据库与 LLM 调用，不占事件循环。"""
    import asyncio

    return await asyncio.to_thread(learn_from_question, user_id, text)


__all__ = [
    "PROFILE_SYSTEM_PROMPT",
    "extract_increment",
    "get_profile",
    "learn_from_question",
    "learn_from_question_async",
    "merge_dimensions",
    "persist_increment",
]

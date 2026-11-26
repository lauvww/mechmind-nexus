"""机理智枢：画像 Agent（对话式六维抽取）。

流程：
1. 取历史对话（最近 20 条）+ 当前用户消息，要求 LLM 输出严格 JSON；
2. pydantic 校验（:func:`validate_profile`），失败重试一次；
3. 仍失败 → 规则抽取（关键词/句式启发式）+ 低置信度标记，trace 标 ``degraded``；
4. 合并进 ``LearningProfile``（新值覆盖，旧值保留），保存两条 ``ProfileMessage``。

设计取舍：无论 LLM 是否可用，画像都会写入——规则抽取虽然粗糙，但比"什么都没发生"
对用户更诚实，且置信度会明确标低，前端可以提示用户补充信息。
"""

from __future__ import annotations

import logging
import re
from typing import Optional

from sqlmodel import Session, select

from app.models import LearningProfile, ProfileMessage
from app.models.profile import PROFILE_DIMENSIONS
from app.models.user import utcnow
from app.services import gateway
from app.services.async_bridge import run_async
from app.services.agents.orchestrator import (
    RunContext,
    begin,
    finish_run,
    profile_summary,
)
from app.services.trace import StepTimer
from app.services.validators import ValidationFailure, extract_json, validate_profile

logger = logging.getLogger(__name__)

HISTORY_LIMIT = 20

# 规则抽取使用的关键词表（LLM 不可用时的兜底，明确标注低置信）
_STYLE_HINTS = {
    "visual": ("图", "视频", "动画", "可视化"),
    "verbal": ("讲解", "阅读", "文字", "教材"),
    "kinesthetic": ("动手", "实验", "操作", "拆装"),
    "logical": ("推导", "公式", "原理", "计算"),
}
_PACE_HINTS = {
    "fast": ("快速", "速成", "集中", "突击"),
    "slow": ("慢慢", "零基础", "循序渐进", "细"),
    "steady": ("每天", "每周", "稳定", "坚持"),
}

PROFILE_SYSTEM_PROMPT = (
    "你是一名学习分析专家。请从对话中整理学习者的学习情况，并严格返回 JSON，不要输出任何额外文字。\n"
    "JSON 字段（全部必填，缺失则用空字符串/空数组）：\n"
    "{\n"
    '  "knowledge_base": "对先修知识的掌握情况描述",\n'
    '  "cognitive_style": "偏好的信息呈现方式（视觉/文字/动手/逻辑推导）",\n'
    '  "pace": "可投入的学习节奏与时间安排",\n'
    '  "goal": "明确的学习目标",\n'
    '  "weaknesses": ["薄弱知识点"],\n'
    '  "interests": ["兴趣方向"],\n'
    '  "confidence": {"knowledge_base": 0.0, "cognitive_style": 0.0, "pace": 0.0, '
    '"goal": 0.0, "weaknesses": 0.0, "interests": 0.0},\n'
    '  "reply": "面向学生的一两句自然语言回复，可追问缺失信息"\n'
    "}\n"
    "置信度取 0~1，只有对话中明确出现的信息才可高于 0.5；不要臆测。\n"
    "reply 字段面向学生，使用自然、友好的中文，不要出现画像、置信度、模型、抽取等内部术语。"
)


# ---------------------------------------------------------------------------
# 规则抽取（降级路径）
# ---------------------------------------------------------------------------


def rule_extract(messages: list[str]) -> dict:
    """基于关键词与句式的规则抽取，输出仍满足六维结构。

    所有维度置信度上限 0.35，明确告诉上层这是不可靠推断。
    """
    corpus = "\n".join(messages)
    lowered = corpus.lower()

    style = ""
    for label, words in _STYLE_HINTS.items():
        if any(word in corpus for word in words):
            style = label
            break

    pace = ""
    for label, words in _PACE_HINTS.items():
        if any(word in corpus for word in words):
            pace = label
            break

    # 目标：截到逗号/句号为止，避免把整段自述都当成目标
    goal_match = re.search(r"(?:想|计划|准备|目标(?:是)?)([^。；;，,.\n]{2,40})", corpus)
    goal = goal_match.group(1).strip() if goal_match else ""

    weakness_match = re.search(
        r"(?:薄弱|不熟|不会|不懂|弱项)(?:环节|点)?(?:在|是|于|：|:)?([^。；;.\n]{2,40})", corpus
    )
    weaknesses = []
    if weakness_match:
        # 只取到第一个分句，再按顿号/逗号拆分；避免把后面新起的句子也纳入
        clause = re.split(r"[。；;，,]|另外|还有|而且", weakness_match.group(1))[0]
        weaknesses = [
            item.strip()
            for item in re.split(r"[、,]和?", clause)
            if item.strip() and len(item.strip()) <= 30
        ]

    interests: list[str] = []
    for word in ("机器人", "机械臂", "控制", "编程", "视觉", "电机", "液压", "传感器"):
        if word in corpus:
            interests.append(word)

    knowledge_base = ""
    if any(word in lowered for word in ("零基础", "没学过", "beginner")):
        knowledge_base = "自述为零基础"
    elif any(word in corpus for word in ("学过", "已经掌握", "熟悉")):
        knowledge_base = "自述已有相关基础"

    values = {
        "knowledge_base": knowledge_base,
        "cognitive_style": style,
        "pace": pace,
        "goal": goal,
        "weaknesses": weaknesses,
        "interests": interests,
    }
    return {
        **values,
        "confidence": {dim: (0.35 if value else 0.0) for dim, value in values.items()},
        "reply": "已根据你提供的信息更新学习情况。补充学习目标与薄弱环节，可以让建议更准确。",
    }


# ---------------------------------------------------------------------------
# 画像合并
# ---------------------------------------------------------------------------


def merge_dimensions(old: dict, new: dict) -> dict:
    """合并新旧画像：新值为空时保留旧值，避免一次模糊回答把已有信息抹掉。"""
    defaults = {dim: ([] if dim in ("weaknesses", "interests") else "") for dim in PROFILE_DIMENSIONS}
    merged = {**defaults, **(old or {})}
    for dim in PROFILE_DIMENSIONS:
        value = new.get(dim)
        if isinstance(value, list):
            # 空数组表示"这轮没提到"，保留旧值；非空则覆盖
            if value:
                merged[dim] = value
        elif isinstance(value, str):
            if value.strip():
                merged[dim] = value.strip()
        elif value is not None:
            merged[dim] = value
        # 无论如何都保证键存在（前端六维渲染依赖固定键）
        merged.setdefault(dim, defaults[dim])
    return merged


def get_profile(session: Session, user_id: int) -> Optional[LearningProfile]:
    """读取用户画像（不存在返回 None）。"""
    return session.exec(
        select(LearningProfile).where(LearningProfile.user_id == user_id)
    ).first()


def _history(session: Session, user_id: int) -> list[ProfileMessage]:
    """取最近的历史消息（按时间正序返回，便于拼提示词）。"""
    rows = list(
        session.exec(
            select(ProfileMessage)
            .where(ProfileMessage.user_id == user_id)
            .order_by(ProfileMessage.id.desc())  # type: ignore[attr-defined]
            .limit(HISTORY_LIMIT)
        ).all()
    )
    return list(reversed(rows))


def run_profile_chat(
    session: Session,
    *,
    user_id: int,
    message: str,
    queue=None,
) -> dict:
    """执行一轮画像对话，返回画像与回复。

    返回结构：``{"profile": {...}, "reply": str, "degraded": bool, "run_id": int, "trace": [...]}``
    """
    ctx: RunContext = begin(
        session,
        user_id=user_id,
        agent_type="profile",
        input_payload={"message": message},
        queue=queue,
    )
    try:
        history = _history(session, user_id)
        existing = get_profile(session, user_id)

        timer = StepTimer()
        messages: list[dict[str, str]] = [{"role": "system", "content": PROFILE_SYSTEM_PROMPT}]
        if existing and existing.dimensions:
            messages.append(
                {
                    "role": "system",
                    "content": "当前已知画像（可据此补全，不要重复询问）：\n"
                    + profile_summary(existing.dimensions, existing.confidence),
                }
            )
        for row in history[-HISTORY_LIMIT:]:
            messages.append({"role": row.role, "content": row.content})
        messages.append({"role": "user", "content": message})

        ctx.trace.emit_sync("llm_call", "抽取六维画像", run_id=ctx.run_id)
        degraded = False
        result = run_async(
            gateway.generate(
                session,
                user_id=user_id,
                messages=messages,
                model_tier="standard",
                json_schema={"type": "object"},
                agent_run=ctx.run,
            )
        )

        # 规则抽取只看用户自己说的话：assistant 的回复文案里也有"薄弱环节"等词，
        # 混进来会把系统提示语误当成学习者画像（已实测踩到）。
        # 只取**最近 2 条**用户消息作为本轮证据：旧写法把全部历史拼进来，
        # 于是"准备明年的工业机器人技能大赛"这类早已说过的目标会在每一轮
        # 被重新抽取并写回，学生无法通过新对话纠正。
        recent_user_messages = [row.content for row in history if row.role == "user"][-2:]
        corpus = recent_user_messages + [message]
        if result.degraded:
            degraded = True
            ctx.trace.emit_sync(
                "degraded", f"LLM 不可用，改用规则抽取：{result.reason}", step_ms=timer.ms()
            )
            parsed = validate_profile(rule_extract(corpus))
        else:
            try:
                parsed = validate_profile(extract_json(result.text))
            except ValidationFailure as first_error:
                ctx.trace.emit_sync(
                    "validation", f"画像 JSON 校验失败，重试一次：{first_error.reason}"
                )
                retry_messages = messages + [
                    {
                        "role": "user",
                        "content": "上一次输出不是合法的六维 JSON。请只输出 JSON 对象，字段与置信度齐全。",
                    }
                ]
                retry = run_async(
                    gateway.generate(
                        session,
                        user_id=user_id,
                        messages=retry_messages,
                        model_tier="standard",
                        json_schema={"type": "object"},
                        agent_run=ctx.run,
                    )
                )
                if retry.degraded:
                    degraded = True
                    parsed = validate_profile(rule_extract(corpus))
                else:
                    try:
                        parsed = validate_profile(extract_json(retry.text))
                    except ValidationFailure as second_error:
                        degraded = True
                        ctx.trace.emit_sync(
                            "validation",
                            f"重试仍失败，降级为规则抽取：{second_error.reason}",
                            step_ms=timer.ms(),
                        )
                        parsed = validate_profile(rule_extract(corpus))

        extracted = parsed.model_dump()
        reply = (extracted.pop("reply", "") or "").strip() or "学习情况已更新。"
        confidence = {
            dim: float(extracted["confidence"].get(dim, 0.0)) for dim in PROFILE_DIMENSIONS
        }
        dimensions = {dim: extracted.get(dim) for dim in PROFILE_DIMENSIONS}

        ctx.trace.emit_sync("validation", "画像六维结构校验通过", step_ms=timer.ms())

        # 写库：一人一条画像，合并而非覆盖
        if existing is None:
            existing = LearningProfile(
                user_id=user_id,
                dimensions={},
                confidence={},
                created_at=utcnow(),
            )
        # 降级（规则抽取）时只补空缺维度，不覆盖已有高置信内容：
        # 规则只能给出 visual/steady 这类粗值，实测会把"视觉型，偏好动画演示"
        # 覆盖成"visual"，学生看到画像"越用越差"。
        old_dimensions = existing.dimensions or {}
        old_confidence = existing.confidence or {}
        new_dimensions = dict(dimensions)
        if degraded:
            for dim in PROFILE_DIMENSIONS:
                previous_conf = float(old_confidence.get(dim, 0.0) or 0.0)
                incoming_conf = float(confidence.get(dim, 0.0) or 0.0)
                has_old = bool(old_dimensions.get(dim))
                if has_old and incoming_conf < previous_conf:
                    new_dimensions[dim] = old_dimensions.get(dim)
        existing.dimensions = merge_dimensions(old_dimensions, new_dimensions)
        # 置信度只能"提高或保持"，不能被一次降级抽取清零。
        # 旧写法 `{**old, **new}` 会用规则抽取给的 0.0 覆盖掉之前 90% 的置信度：
        # 用户随便说一句"今天随便看看"，整份画像就被标成全部低置信，
        # 后续路径与资源生成的质量随之崩塌。
        merged_confidence = dict(existing.confidence or {})
        for key, value in confidence.items():
            previous = float(merged_confidence.get(key, 0.0) or 0.0)
            merged_confidence[key] = round(max(previous, float(value or 0.0)), 4)
        existing.confidence = merged_confidence
        existing.updated_by_agent = f"agent:{ctx.run_id}" if not degraded else "rule:fallback"
        existing.updated_at = utcnow()
        session.add(existing)

        session.add(
            ProfileMessage(user_id=user_id, role="user", content=message, created_at=utcnow())
        )
        session.add(
            ProfileMessage(
                user_id=user_id,
                role="assistant",
                content=reply,
                agent_run_id=ctx.run_id,
                created_at=utcnow(),
            )
        )
        session.commit()
        session.refresh(existing)

        output = {
            "profile_id": existing.id,
            "dimensions": existing.dimensions,
            "confidence": existing.confidence,
            "reply": reply,
            "degraded": degraded,
        }
        ctx.trace.emit_sync("agent_end", "画像更新完成", profile_id=existing.id)
        finish_run(
            session,
            ctx.run,
            status="degraded" if degraded else "succeeded",
            output=output,
            citations=[],
            trace=ctx.trace.events,
        )
        return {**output, "run_id": ctx.run_id, "trace": ctx.trace.events}
    except Exception as exc:  # pragma: no cover - 兜底，保证运行记录可追溯
        logger.exception("画像 Agent 执行失败")
        ctx.trace.emit_sync("error", f"画像执行失败：{exc}")
        finish_run(
            session,
            ctx.run,
            status="failed",
            trace=ctx.trace.events,
            error=str(exc)[:900],
        )
        raise


__all__ = [
    "PROFILE_SYSTEM_PROMPT",
    "get_profile",
    "merge_dimensions",
    "rule_extract",
    "run_profile_chat",
]

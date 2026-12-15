"""机理智枢：个性化学习路径 Agent。

输入：学习者画像 + 课程知识点树 + 已有掌握度。
输出：有序步骤（每步绑定真实知识点），写 ``LearningPath`` + ``LearningPathStep``。

校验要点（决定"能不能用"，不是演示）：
- 每一步的 ``kp_id``/``kp_code`` 必须解析到本课程真实存在的知识点；
- ``est_minutes`` 必须在 1~120；
- 同一知识点最多出现两次（学习 + 复习），不得重复灌水；
- 至少 2 步、至多 20 步。

LLM 不可用时走确定性规则：薄弱点优先 → 未学知识点按课程顺序 →
每步时长按难度估算。规则路径同样标注 ``degraded=True``。
"""

from __future__ import annotations

import logging
import re
from typing import Optional

from sqlalchemy.exc import IntegrityError, OperationalError
from sqlmodel import Session, select

from app.core.time import iso_utc
from app.models import (
    Course,
    KnowledgePoint,
    LearningPath,
    LearningPathStep,
    LearningProfile,
    MasteryRecord,
)
from app.models.user import utcnow
from app.services.knowledge import evidence as evidence_engine
from app.services.knowledge import retrieval
from app.services.llm import gateway
from app.services.agents.runtime import (
    RunContext,
    begin,
    finish_run,
    profile_summary,
)
from app.services.llm.async_bridge import run_async
from app.services.agents.runtime import StepTimer
from app.services.agents.validators import ValidationFailure, extract_json, validate_path

logger = logging.getLogger(__name__)

# 掌握度低于该值视为薄弱，优先安排
WEAK_MASTERY = 0.6


class PathGenerationConflict(RuntimeError):
    """同一用户/课程并发生成路径，重试后仍然冲突（API 转 409）。"""


# 每步默认时长（分钟）。知识点是章级单元，不再有难度字段：
# 章内容多、前置少时由 LLM 自行估计，规则路径用统一值。
DEFAULT_STEP_MINUTES = 35

PATH_SYSTEM_PROMPT = (
    "你是一名学习路径规划师。请根据学习者画像、课程知识点与掌握度，输出一条有序学习路径。\n"
    "严格要求：\n"
    "1) 只能使用给定知识点列表中的 kp_code，不得虚构；\n"
    "2) 每步 est_minutes 必须在 1~120 之间；\n"
    "3) 同一知识点最多出现两次（学习 + 复习）；\n"
    "4) 薄弱知识点优先、并安排 review/practice；\n"
    "5) 只输出 JSON，结构：\n"
    '{"goal": "路径目标", "rationale": "规划理由（引用画像与掌握度）", '
    '"steps": [{"kp_code": "1.1", "action": "learn|practice|review|assess", '
    '"est_minutes": 30, "reason": "本步理由"}]}'
)


def load_points(session: Session, course_uuid: str) -> list[KnowledgePoint]:
    """取本课程全部章级知识点（按 sort_order、chapter_no、code 排序）。"""
    course = session.exec(
        select(Course).where(Course.course_uuid == course_uuid)
    ).first()
    if course is None or course.id is None:
        return []
    return list(
        session.exec(
            select(KnowledgePoint)
            .where(KnowledgePoint.course_id == int(course.id))
            .order_by(
                KnowledgePoint.sort_order.asc(),  # type: ignore[attr-defined]
                KnowledgePoint.chapter_no.asc(),  # type: ignore[attr-defined]
                KnowledgePoint.code.asc(),  # type: ignore[attr-defined]
            )
        ).all()
    )


def load_mastery(session: Session, user_id: int) -> dict[int, MasteryRecord]:
    """取用户的全部掌握度记录。"""
    rows = session.exec(
        select(MasteryRecord).where(MasteryRecord.user_id == user_id)
    ).all()
    return {row.kp_id: row for row in rows}


def build_rule_plan(
    points: list[KnowledgePoint],
    mastery: dict[int, MasteryRecord],
    profile: Optional[LearningProfile],
    goal: str = "",
) -> dict:
    """确定性路径：薄弱点 → 目标相关 → 未学点。

    ``goal`` 是本次请求里的学习目标（``run_path_generation`` 的入参）。
    早期只从画像里取 goal，LLM 不可用时学生说的"我想学齿轮"完全不生效。
    """
    if not points:
        raise ValueError("课程没有知识点，无法规划路径")

    dimensions = (profile.dimensions if profile else {}) or {}
    weaknesses = dimensions.get("weaknesses")
    weakness_text = " ".join(weaknesses) if isinstance(weaknesses, list) else str(weaknesses or "")

    # 目标关键词：用户说"想掌握齿轮传动"时，含"齿轮/传动"的知识点优先。
    # 早期实现完全忽略 goal，无论学生说想学什么，都返回课程前 12 个知识点。
    goal_text = (goal or "").strip()
    if not goal_text and profile is not None:
        dimensions_all = profile.dimensions or {}
        goal_value = dimensions_all.get("goal")
        if isinstance(goal_value, list):
            goal_text = " ".join(str(item) for item in goal_value)
        else:
            goal_text = str(goal_value or "")
    goal_terms = [term for term in re.split(r"[\s,，、;；/]+", goal_text) if len(term) >= 2]
    # 中文目标通常是一整句（“我想学齿轮传动”），只按空格切词永远不会命中标题。
    # 用标题与目标的二元字串交集判定，过滤掉“机构/传动”这类几乎每章都有的通用词。
    generic_terms = {"机构", "传动", "设计", "机械", "原理", "零件", "系统", "分析", "计算", "方法", "概述", "绪论"}

    def goal_matches(title: str) -> bool:
        if not goal_text or not title:
            return False
        if title in goal_text or goal_text in title:
            return True
        if any(term in title for term in goal_terms):
            return True
        for index in range(len(title) - 1):
            pair = title[index : index + 2]
            if pair not in generic_terms and pair in goal_text:
                return True
        return False

    def priority(point: KnowledgePoint) -> tuple[int, int, float, int]:
        record = mastery.get(int(point.id or 0))
        score = record.mastery if record else 0.0
        # 画像里明确提到薄弱 → 最高优先级
        hinted = 0 if (weakness_text and point.title and point.title in weakness_text) else 1
        matched_goal = 0 if goal_matches(point.title or "") else 1
        return (hinted, matched_goal, score, point.sort_order)

    ordered = sorted(points, key=priority)

    # 知识点已经是章级单元，没有父子重复问题；直接用排序结果。
    candidates = ordered

    steps = []
    for point in candidates:
        if len(steps) >= 12:
            break
        record = mastery.get(int(point.id or 0))
        score = record.mastery if record else 0.0
        if score >= 0.8:
            continue
        action = "review" if score >= WEAK_MASTERY else ("practice" if score > 0 else "learn")
        minutes = DEFAULT_STEP_MINUTES
        steps.append(
            {
                "kp_code": point.code,
                "kp_id": point.id,
                "action": action,
                "est_minutes": minutes,
                "reason": (
                    f"当前掌握度 {score:.2f}，"
                    + ("属于薄弱环节，安排复习与练习" if score < WEAK_MASTERY else "需巩固提升")
                ),
            }
        )

    if len(steps) < 2:
        # 全部已掌握（或知识点太少）：给出复习 + 测评两步，保证路径可执行
        steps = [
            {
                "kp_code": points[0].code,
                "kp_id": points[0].id,
                "action": "review",
                "est_minutes": 20,
                "reason": "整体掌握良好，安排一次系统复习",
            },
            {
                "kp_code": points[-1].code,
                "kp_id": points[-1].id,
                "action": "assess",
                "est_minutes": 30,
                "reason": "通过测评确认掌握度是否稳定",
            },
        ]

    return {
        "goal": f"完成《{points[0].title}》等 {len(steps)} 个知识点的学习与巩固",
        "rationale": "按掌握度由低到高安排，优先补齐薄弱环节。",
        "steps": steps,
    }


def _step_payload(step: LearningPathStep, point_map: dict[int, KnowledgePoint]) -> dict:
    """路径步骤的唯一序列化形状；详情与生成接口共用，避免字段漂移。"""
    point = point_map.get(step.kp_id)
    return {
        "id": step.id,
        "order_index": step.order_index,
        "kp_id": step.kp_id,
        "kp_code": point.code if point else "",
        "kp_title": point.title if point else "",
        "action": step.action,
        "est_minutes": step.est_minutes,
        "reason": step.reason,
        "resource_id": step.resource_id,
        "status": step.status,
        "completed_at": iso_utc(step.completed_at),
    }


def _path_payload(
    path: LearningPath, steps: list[LearningPathStep], point_map: dict[int, KnowledgePoint]
) -> dict:
    """路径的对外结构（含知识点标题与完成进度）。"""
    return {
        "id": path.id,
        "user_id": path.user_id,
        "course_uuid": path.course_uuid,
        "goal": path.goal,
        "rationale": path.rationale,
        "status": path.status,
        "degraded": path.degraded,
        "agent_run_id": path.agent_run_id,
        "created_at": iso_utc(path.created_at),
        "steps": [
            _step_payload(step, point_map)
            for step in sorted(steps, key=lambda row: row.order_index)
        ],
        "completed_steps": sum(1 for step in steps if step.status == "completed"),
        "total_steps": len(steps),
    }


def load_path_payload(session: Session, path: LearningPath) -> dict:
    """加载路径详情（步骤 + 知识点标题）。"""
    steps = list(
        session.exec(
            select(LearningPathStep)
            .where(LearningPathStep.path_id == path.id)
            .order_by(LearningPathStep.order_index.asc())
        ).all()
    )
    kp_ids = {step.kp_id for step in steps}
    points: list[KnowledgePoint] = []
    if kp_ids:
        points = list(
            session.exec(
                select(KnowledgePoint).where(KnowledgePoint.id.in_(kp_ids))  # type: ignore[attr-defined]
            ).all()
        )
    return _path_payload(path, steps, {int(p.id): p for p in points if p.id})


def _write_path(
    session: Session,
    *,
    user_id: int,
    course_uuid: str,
    goal: str,
    plan: dict,
    degraded: bool,
    agent_run_id: int,
) -> tuple[LearningPath, list[LearningPathStep]]:
    """在一个事务里归档旧 active、插入新路径与全部步骤。

    入口先 ``rollback`` 结束规划阶段的读事务：SQLite 的读快照不会自动看到
    并发请求刚提交的 active 路径，必须开新事务再归档。
    """
    session.rollback()
    others = list(
        session.exec(
            select(LearningPath).where(
                LearningPath.user_id == user_id,
                LearningPath.course_uuid == course_uuid,
                LearningPath.status == "active",
            )
        ).all()
    )
    for other in others:
        other.status = "archived"
        other.updated_at = utcnow()
        session.add(other)

    path = LearningPath(
        user_id=user_id,
        course_uuid=course_uuid,
        goal=plan.get("goal") or goal or "课程学习路径",
        rationale=plan.get("rationale", ""),
        status="active",
        degraded=degraded,
        agent_run_id=agent_run_id,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    session.add(path)
    session.flush()  # 拿到自增 id，供步骤外键使用；不提交

    step_rows: list[LearningPathStep] = []
    for order, step in enumerate(plan["steps"], start=1):
        row = LearningPathStep(
            path_id=int(path.id),
            order_index=order,
            kp_id=int(step["kp_id"]),
            action=step.get("action", "learn"),
            est_minutes=int(step.get("est_minutes", 30)),
            status="pending",
            reason=str(step.get("reason", ""))[:500],
            created_at=utcnow(),
        )
        session.add(row)
        step_rows.append(row)
    session.commit()
    session.refresh(path)
    for row in step_rows:
        session.refresh(row)
    return path, step_rows


def _persist_path(
    session: Session,
    *,
    user_id: int,
    course_uuid: str,
    goal: str,
    plan: dict,
    degraded: bool,
    agent_run_id: int,
) -> tuple[LearningPath, list[LearningPathStep]]:
    """落库路径；唯一索引冲突/写锁冲突时回滚并重试一次。

    两次请求同时生成同一 user+course 时，后提交者会撞
    ``ux_mm_path_active``（或 SQLite 的写锁快照错误）。回滚后在新事务里
    重新归档再插入；仍冲突则抛领域异常，由 API 转 409，不能 500。
    """
    last_error: Optional[Exception] = None
    for attempt in range(2):
        try:
            return _write_path(
                session,
                user_id=user_id,
                course_uuid=course_uuid,
                goal=goal,
                plan=plan,
                degraded=degraded,
                agent_run_id=agent_run_id,
            )
        except IntegrityError as exc:
            session.rollback()
            last_error = exc
            logger.warning("路径写入唯一约束冲突（第 %d 次），准备重试", attempt + 1)
        except OperationalError as exc:
            session.rollback()
            message = str(exc).lower()
            if "locked" not in message and "busy" not in message:
                raise
            last_error = exc
            logger.warning("路径写入遇到 SQLite 写锁（第 %d 次），准备重试", attempt + 1)
    raise PathGenerationConflict("路径正在生成，请稍后重试") from last_error


def run_path_generation(
    session: Session,
    *,
    user_id: int,
    course_uuid: str,
    goal: str = "",
    queue=None,
) -> dict:
    """生成并落库一条学习路径。"""
    ctx: RunContext = begin(
        session,
        user_id=user_id,
        agent_type="path",
        course_uuid=course_uuid,
        input_payload={"goal": goal},
        queue=queue,
    )
    try:
        timer = StepTimer()
        points = load_points(session, course_uuid)
        if not points:
            finish_run(
                session,
                ctx.run,
                status="failed",
                trace=ctx.trace.events,
                error="课程没有知识点",
            )
            return {
                "path": None,
                "degraded": False,
                "reason": "该课程还没有知识点，请先创建知识点",
                "run_id": ctx.run_id,
                "trace": ctx.trace.events,
            }

        mastery = load_mastery(session, user_id)
        profile = session.exec(
            select(LearningProfile).where(LearningProfile.user_id == user_id)
        ).first()

        valid_ids = {int(point.id) for point in points if point.id is not None}
        code_to_id = {
            point.code: int(point.id)
            for point in points
            if point.id is not None and point.code
        }

        ctx.trace.emit_sync(
            "retrieval",
            f"加载 {len(points)} 个知识点、{len(mastery)} 条掌握度记录",
            step_ms=timer.ms(),
        )
        # 学习路径的检索范围 = 当前课程 + 规划出的各知识点（含其关联知识点），
        # 供后续资源/答疑沿用同一条范围口径；这里只记录范围规模。
        from app.services.knowledge import scope as scope_mod

        plan_scope = scope_mod.for_points(
            course_uuid, [int(point.id) for point in points if point.id is not None]
        )
        related_count = len(
            scope_mod.scope_point_ids(session, plan_scope) or set()
        )
        ctx.trace.emit_sync(
            "retrieval",
            f"检索范围：本课程 {len(points)} 个知识点（含关联共 {related_count} 个）",
        )
        # 学习路径相关知识检索：统一走 Knowledge Engine（for_points 范围），
        # 为路径输出保留可追溯依据；证据整理不阻塞路径规划（不使用 LLM 判证据）。
        path_query = (goal or "").strip() or " ".join(
            point.title for point in points[:3]
        )
        path_retrieval = retrieval.retrieve(
            session, plan_scope, path_query, top_k=5
        )
        path_evidence = evidence_engine.evaluate_evidence(
            session,
            path_query,
            path_retrieval,
            use_llm=False,
            user_id=user_id,
        )
        ctx.trace.emit_sync(
            "retrieval",
            f"相关知识检索：候选 {len(path_retrieval.candidates)} 条，"
            f"证据状态 {path_evidence.status}",
        )

        mastery_lines = "\n".join(
            (
                f"- {point.code} {point.title}：掌握度 "
                f"{mastery[int(point.id or 0)].mastery:.2f}"
                if int(point.id or 0) in mastery
                else f"- {point.code} {point.title}：未测评"
            )
            for point in points
        )
        prompt = [
            {"role": "system", "content": PATH_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    "【学习者画像】\n"
                    + (
                        profile_summary(profile.dimensions, profile.confidence)
                        if profile
                        else "（未采集）"
                    )
                    + f"\n\n【目标】{goal or '系统默认：按课程大纲推进'}\n\n"
                    + f"【知识点与掌握度】\n{mastery_lines}"
                ),
            },
        ]

        timer = StepTimer()
        ctx.trace.emit_sync("llm_call", "规划学习路径", run_id=ctx.run_id)
        llm_result = run_async(
            gateway.generate(
                session,
                user_id=user_id,
                messages=prompt,
                model_tier="pro",
                json_schema={"type": "object"},
                agent_run=ctx.run,
            )
        )

        degraded = llm_result.degraded
        plan: Optional[dict] = None
        validation_error: Optional[str] = None

        if llm_result.degraded:
            plan = validate_path(
                build_rule_plan(points, mastery, profile, goal), valid_ids, code_to_id
            ).model_dump()
            ctx.trace.emit_sync(
                "degraded", f"LLM 不可用，改用规则规划：{llm_result.reason}", step_ms=timer.ms()
            )
        else:
            try:
                plan = validate_path(
                    extract_json(llm_result.text), valid_ids, code_to_id
                ).model_dump()
            except ValidationFailure as first_error:
                ctx.trace.emit_sync(
                    "validation",
                    f"路径校验失败，重试一次：{first_error.reason}",
                    step_ms=timer.ms(),
                )
                retry = run_async(
                    gateway.generate(
                        session,
                        user_id=user_id,
                        messages=prompt
                        + [
                            {
                                "role": "user",
                                "content": (
                                    f"上次输出不合法：{first_error.reason}。"
                                    "请只使用给定 kp_code 重新输出 JSON。"
                                ),
                            }
                        ],
                        model_tier="pro",
                        json_schema={"type": "object"},
                        agent_run=ctx.run,
                    )
                )
                if retry.degraded:
                    degraded = True
                    plan = validate_path(
                        build_rule_plan(points, mastery, profile, goal), valid_ids, code_to_id
                    ).model_dump()
                else:
                    try:
                        plan = validate_path(
                            extract_json(retry.text), valid_ids, code_to_id
                        ).model_dump()
                    except ValidationFailure as second_error:
                        validation_error = second_error.reason
                        plan = validate_path(
                            build_rule_plan(points, mastery, profile, goal), valid_ids, code_to_id
                        ).model_dump()
                        degraded = True
                        ctx.trace.emit_sync(
                            "validation",
                            f"重试仍不合格，改用规则规划：{validation_error}",
                            step_ms=timer.ms(),
                        )

        assert plan is not None
        ctx.trace.emit_sync("validation", f"路径校验通过，共 {len(plan['steps'])} 步")

        # 归档、建路径、写步骤放在同一个事务里：任何一步失败都不能留下
        # 一条 total_steps=0 的 active 路径，也不能出现两条 active。
        path, step_rows = _persist_path(
            session,
            user_id=user_id,
            course_uuid=course_uuid,
            goal=goal,
            plan=plan,
            degraded=degraded,
            agent_run_id=ctx.run_id,
        )

        point_map = {int(point.id): point for point in points if point.id is not None}
        steps_payload = [_step_payload(row, point_map) for row in step_rows]

        output = {
            "path_id": path.id,
            "goal": path.goal,
            "rationale": path.rationale,
            "degraded": degraded,
            "steps": steps_payload,
            "related_knowledge": {
                "evidence_status": path_evidence.status,
                "citations": path_evidence.citations,
                "candidates": [
                    {
                        "chunk_id": row.chunk_id,
                        "kp_ids": list(row.kp_ids),
                        "title": row.title,
                        "segment_id": row.best_segment_id,
                        "score": row.score,
                    }
                    for row in path_retrieval.candidates
                ],
            },
            "completed_steps": sum(1 for row in step_rows if row.status == "completed"),
            "total_steps": len(step_rows),
        }
        ctx.trace.emit_sync("agent_end", "路径生成完成", path_id=path.id)
        finish_run(
            session,
            ctx.run,
            status="degraded" if degraded else "succeeded",
            output=output,
            trace=ctx.trace.events,
            error=validation_error,
        )
        return {**output, "run_id": ctx.run_id, "trace": ctx.trace.events}
    except PathGenerationConflict:
        ctx.trace.emit_sync("error", "路径正在生成，请稍后重试")
        finish_run(
            session,
            ctx.run,
            status="failed",
            trace=ctx.trace.events,
            error="路径正在生成，请稍后重试",
        )
        raise
    except Exception as exc:  # pragma: no cover
        logger.exception("路径 Agent 执行失败")
        ctx.trace.emit_sync("error", f"路径生成失败：{exc}")
        finish_run(
            session, ctx.run, status="failed", trace=ctx.trace.events, error=str(exc)[:900]
        )
        raise


__all__ = [
    "PATH_SYSTEM_PROMPT",
    "PathGenerationConflict",
    "WEAK_MASTERY",
    "build_rule_plan",
    "load_mastery",
    "load_path_payload",
    "load_points",
    "run_path_generation",
]

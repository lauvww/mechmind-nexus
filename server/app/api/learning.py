"""机理智枢：课程学习中心接口（学习概览 / 章节学习 / 章节进度 / 学习建议）。

与既有能力的关系（不造第二套）：

- **掌握度**直接读 :mod:`app.services.agents.assess` 的 ``list_mastery``，
  EMA 算法、薄弱阈值（0.6）都不在这里重复实现；
- **学习路径**直接读 :mod:`app.services.agents.path` 的 ``load_path_payload``；
- **知识正文**走 ``mm_chunk_knowledge_point`` 的 ``core / supplementary /
  reference`` 分区，与检索口径一致（只取 ``published`` + ``approved``）；
- **前置知识**只认 ``mm_knowledge_point_relation`` 里 ``relation_type='prerequisite'``
  的记录，不臆造关系；
- **章节进度**落在新增的 ``mm_knowledge_point_progress``，课程进度按真实章节
  记录计算，不用知识内容条数近似。

权限：所有接口都要求登录；课程可见性沿用 ``ensure_can_view``（草稿只对作者与
教师/管理员开放）。进度与掌握度**按用户隔离**：只读当前登录用户自己的记录，
教师/管理员也不能通过这里读别人的私人学习记录（与 ``/assess/mastery`` 一致）。
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlmodel import Session, select

from app.api.courses import course_payload
from app.core.deps import can_view, ensure_can_view, get_course_or_404
from app.core.security import get_current_user
from app.core.time import iso_utc
from app.db import get_session
from app.models import (
    Asset3D,
    ChunkKnowledgePoint,
    Course,
    KnowledgeChunk,
    KnowledgePoint,
    KnowledgePointProgress,
    KnowledgePointRelation,
    LearningPath,
    LearningPathStep,
    LearningResource,
    ProgressStatus,
    User,
    UserRole,
)
from app.models.course import PointStatus
from app.models.user import utcnow
from app.services.agents import assess as assess_agent
from app.services.agents import path as path_agent
from app.services.agents.assess import WEAK_THRESHOLD

router = APIRouter()

# 薄弱阈值与 assess Agent 同一来源，不新造第二套判定
WEAK_MASTERY = WEAK_THRESHOLD
# 掌握良好：用于"学完了推荐复习"时挑最需要巩固的一章
STRONG_MASTERY = 0.8
# 学习建议里最多列几章，避免一门 165 章的课程把建议区撑爆
MAX_REVIEW_SUGGESTIONS = 5

# 章节内容分区 → 展示顺序（与 mm_chunk_knowledge_point.relation_type 对应）
SECTION_ORDER: tuple[str, ...] = ("core", "supplementary", "reference")
SECTION_LABELS: dict[str, str] = {
    "core": "核心知识",
    "supplementary": "拓展知识",
    "reference": "参考资料",
}

ACTION_LABELS: dict[str, str] = {
    "learn": "学习",
    "practice": "练习",
    "review": "复习",
    "assess": "测评",
}


# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------


def _ordered_points(session: Session, course: Course) -> list[KnowledgePoint]:
    """课程章级知识点（展示顺序，与课程详情接口一致）。

    只取已发布章：草稿/归档章是教师维护态，不进学生学习目录。
    """
    return list(
        session.exec(
            select(KnowledgePoint)
            .where(
                KnowledgePoint.course_id == course.id,
                KnowledgePoint.status == PointStatus.PUBLISHED,
            )
            .order_by(
                KnowledgePoint.sort_order.asc(),  # type: ignore[attr-defined]
                KnowledgePoint.chapter_no.asc(),  # type: ignore[attr-defined]
                KnowledgePoint.code.asc(),  # type: ignore[attr-defined]
            )
        ).all()
    )


def _progress_map(
    session: Session, user_id: int, point_ids: list[int]
) -> dict[int, KnowledgePointProgress]:
    """当前用户在给定知识点上的进度记录（只读自己的）。"""
    if not point_ids:
        return {}
    rows = session.exec(
        select(KnowledgePointProgress).where(
            KnowledgePointProgress.user_id == user_id,
            KnowledgePointProgress.knowledge_point_id.in_(point_ids),  # type: ignore[attr-defined]
        )
    ).all()
    return {int(row.knowledge_point_id): row for row in rows}


def _mastery_map(session: Session, user_id: int, course_uuid: str) -> dict[int, dict]:
    """当前用户在本课程的掌握度（复用 assess Agent 的 list_mastery）。

    没有记录时返回空字典——前端据此显示"暂无掌握度记录"，**不默认 0**。
    """
    rows = assess_agent.list_mastery(session, user_id=user_id, course_uuid=course_uuid)
    return {int(row["kp_id"]): row for row in rows}


def _progress_payload(row: Optional[KnowledgePointProgress]) -> Optional[dict]:
    if row is None:
        return None
    return {
        "status": row.status,
        "first_accessed_at": iso_utc(row.first_accessed_at),
        "last_accessed_at": iso_utc(row.last_accessed_at),
        "completed_at": iso_utc(row.completed_at),
    }


def _chapter_state(
    row: Optional[KnowledgePointProgress],
) -> str:
    """目录上的章节状态：没有记录 = 未开始（not_started 不落库）。"""
    if row is None:
        return ProgressStatus.NOT_STARTED
    return row.status


def _point_and_course(
    session: Session, course_uuid: str, point_id: int, viewer: User
) -> tuple[Course, KnowledgePoint]:
    """取课程与知识点，并校验归属与可见性。

    三个调用方（章节详情 / 进入章节 / 完成本章）都走这里，草稿课程对学生
    返回 403，草稿/归档章节或跨课程章节返回 404，不再有“GET 拦住、POST 放行”
    的裂缝。
    """
    course = get_course_or_404(session, course_uuid)
    ensure_can_view(viewer, course)
    point = session.exec(
        select(KnowledgePoint).where(
            KnowledgePoint.id == point_id,
            KnowledgePoint.course_id == course.id,
            KnowledgePoint.status == PointStatus.PUBLISHED,
        )
    ).first()
    if point is None:
        raise HTTPException(status_code=404, detail="章节不存在")
    return course, point


def _chapter_sections(
    session: Session, point_id: int
) -> dict[str, list[dict]]:
    """按 core / supplementary / reference 分区取本章知识正文。

    口径与检索一致：只取 ``status='published'`` 且 ``quality_status='approved'``
    的内容，草稿/驳回内容不进学习视图（教师在「课程资料」页维护）。
    不返回书籍信息、chunk 归属堆列与数据库内部字段。
    """
    rows = session.exec(
        select(ChunkKnowledgePoint, KnowledgeChunk)
        .join(KnowledgeChunk, KnowledgeChunk.id == ChunkKnowledgePoint.chunk_id)
        .where(
            ChunkKnowledgePoint.kp_id == point_id,
            KnowledgeChunk.status == "published",
            KnowledgeChunk.quality_status == "approved",
        )
    ).all()
    sections: dict[str, list[dict]] = {name: [] for name in SECTION_ORDER}
    for link, chunk in rows:
        # related/extension 不是章节正文分区，显式忽略，不静默并进拓展知识
        if link.relation_type not in sections:
            continue
        sections[link.relation_type].append(
            {
                "title": chunk.title or "未命名内容",
                "content": chunk.content or "",
            }
        )
    for name in SECTION_ORDER:
        sections[name].sort(key=lambda item: item["title"])
    return sections


def _visible_points(session: Session, points: list[KnowledgePoint], viewer: User) -> set[int]:
    """过滤出当前用户可见的知识点 id（跨课程的前置知识要用）。"""
    if not points:
        return set()
    course_ids = {int(point.course_id) for point in points}
    courses = session.exec(select(Course).where(Course.id.in_(course_ids))).all()  # type: ignore[attr-defined]
    visible_courses = {int(row.id) for row in courses if row.id is not None and can_view(viewer, row)}
    return {int(point.id or 0) for point in points if int(point.course_id) in visible_courses}


def _prerequisites_of(
    session: Session, point_id: int, viewer: User, progress_map: dict[int, KnowledgePointProgress]
) -> list[dict]:
    """本章的前置知识（只认 prerequisite 关系，不臆造）。

    ``mm_knowledge_point_relation`` 里 ``target_kp_id == point_id`` 且
    ``relation_type='prerequisite'`` 的记录，其 ``source_kp_id`` 就是前置章节。
    前置章节可能属于其它课程：逐个做可见性判断，学生不能借此枚举草稿课程章节。
    """
    rows = session.exec(
        select(KnowledgePointRelation).where(
            KnowledgePointRelation.target_kp_id == point_id,
            KnowledgePointRelation.relation_type == "prerequisite",
        )
    ).all()
    if not rows:
        return []
    source_ids = [int(row.source_kp_id) for row in rows]
    points = {
        int(row.id): row
        for row in session.exec(
            select(KnowledgePoint).where(KnowledgePoint.id.in_(source_ids))  # type: ignore[attr-defined]
        ).all()
        if row.id is not None
    }
    visible = _visible_points(session, list(points.values()), viewer)
    # 前置章节可能属于其它课程：按 source_ids 补查一次当前用户进度，
    # 否则跨课程前置状态会恒为“未开始”。
    state_map = dict(progress_map)
    state_map.update(_progress_map(session, int(viewer.id), source_ids))
    result: list[dict] = []
    for kp_id in source_ids:
        point = points.get(kp_id)
        if point is None or kp_id not in visible:
            continue
        course = session.get(Course, point.course_id)
        result.append(
            {
                "kp_id": kp_id,
                "course_uuid": course.course_uuid if course else "",
                "course_name": course.name if course else "",
                "title": point.title,
                "chapter_no": point.chapter_no,
                "status": _chapter_state(state_map.get(kp_id)),
            }
        )
    result.sort(key=lambda item: (item["chapter_no"], item["kp_id"]))
    return result


def _active_path(session: Session, user_id: int, course_uuid: str) -> Optional[dict]:
    """当前用户在本课程的当前路径（与 `/paths/current` 同口径：最新一条）。

    路径全部完成后状态是 `completed`，但仍是“当前路径”；概览不能因此
    说“没有路径”，否则与路径页自相矛盾。
    """
    path_row = session.exec(
        select(LearningPath)
        .where(
            LearningPath.user_id == user_id,
            LearningPath.course_uuid == course_uuid,
        )
        .order_by(LearningPath.id.desc())  # type: ignore[attr-defined]
        .limit(1)
    ).first()
    if path_row is None:
        return None
    payload = path_agent.load_path_payload(session, path_row)
    pending = [
        step for step in payload.get("steps", []) if step.get("status") != "completed"
    ]
    payload["next_step"] = pending[0] if pending else None
    return payload


def _build_suggestions(
    points: list[KnowledgePoint],
    progress_map: dict[int, KnowledgePointProgress],
    mastery_map: dict[int, dict],
    path: Optional[dict],
) -> dict:
    """智能续学与学习建议（全部来自真实记录，没有就留空态）。

    继续学习优先级（与任务书一致）：
    1. 最近未完成章节（in_progress 里 last_accessed_at 最新的一条）；
    2. 当前有效学习路径的下一个待学步骤；
    3. 薄弱章节复习（掌握度 < 0.6 且未完成）；
    4. 第一个未开始章节；
    5. 全部完成 → 推荐复习（掌握度最低的一章）。
    """
    titles = {int(p.id): p for p in points if p.id is not None}
    completed_ids = {
        kp_id for kp_id, row in progress_map.items() if row.status == ProgressStatus.COMPLETED
    }

    def brief(kp_id: int, reason: str, kind: str) -> dict:
        point = titles.get(kp_id)
        return {
            "kind": kind,
            "kp_id": kp_id,
            "title": point.title if point else "",
            "chapter_no": point.chapter_no if point else 0,
            "reason": reason,
        }

    # 1. 最近未完成章节
    resume = [
        (kp_id, row)
        for kp_id, row in progress_map.items()
        if row.status == ProgressStatus.IN_PROGRESS and kp_id in titles
    ]
    if resume:
        kp_id, row = max(resume, key=lambda item: item[1].last_accessed_at)
        return {"continue": brief(kp_id, "上次学到这一章，接着往下学", "resume")}

    # 2. 学习路径的下一个待学步骤
    next_step = (path or {}).get("next_step")
    if next_step:
        kp_id = int(next_step.get("kp_id") or 0)
        if kp_id in titles:
            action = ACTION_LABELS.get(str(next_step.get("action")), "学习")
            reason = str(next_step.get("reason") or "").strip()
            text = f"学习路径第 {next_step.get('order_index')} 步：{action}这一章"
            if reason:
                text = f"{text}（{reason}）"
            return {"continue": brief(kp_id, text, "path")}

    # 3. 薄弱章节复习（只来自真实掌握度记录）
    weak = [
        (kp_id, row)
        for kp_id, row in mastery_map.items()
        if kp_id in titles
        and row["mastery"] < WEAK_MASTERY
        and kp_id not in completed_ids
        and row.get("attempts", 0) > 0
    ]
    if weak:
        kp_id, row = min(weak, key=lambda item: item[1]["mastery"])
        reason = f"掌握度 {row['mastery'] * 100:.0f}%，先补这一章"
        return {"continue": brief(kp_id, reason, "weak")}

    # 4. 第一个未开始章节
    for point in points:
        kp_id = int(point.id or 0)
        if kp_id not in progress_map:
            return {"continue": brief(kp_id, "从这里开始这门课", "first")}

    # 5. 全部完成 → 推荐复习
    if points and len(completed_ids) >= len(points):
        candidates = [
            (kp_id, row)
            for kp_id, row in mastery_map.items()
            if kp_id in titles and kp_id in completed_ids
        ]
        if candidates:
            kp_id, row = min(candidates, key=lambda item: item[1]["mastery"])
            reason = f"全部章节都学完了，复习掌握度最低的一章（{row['mastery'] * 100:.0f}%）"
            return {"continue": brief(kp_id, reason, "all_done")}
        return {
            "continue": brief(int(points[0].id or 0), "全部章节都学完了，回顾一下开头", "all_done")
        }

    return {"continue": None}


def _review_suggestions(
    points: list[KnowledgePoint],
    progress_map: dict[int, KnowledgePointProgress],
    mastery_map: dict[int, dict],
) -> list[dict]:
    """建议复习列表：只来自真实掌握度/学习记录，没有就返回空列表。"""
    titles = {int(p.id): p for p in points if p.id is not None}
    rows = [
        (kp_id, row)
        for kp_id, row in mastery_map.items()
        if kp_id in titles and row["mastery"] < WEAK_MASTERY and row.get("attempts", 0) > 0
    ]
    rows.sort(key=lambda item: (item[1]["mastery"], -item[1].get("attempts", 0)))
    result: list[dict] = []
    for kp_id, row in rows[:MAX_REVIEW_SUGGESTIONS]:
        point = titles.get(kp_id)
        result.append(
            {
                "kp_id": kp_id,
                "title": point.title if point else "",
                "chapter_no": point.chapter_no if point else 0,
                "mastery": row["mastery"],
                "attempts": row.get("attempts", 0),
                "completed": kp_id in progress_map
                and progress_map[kp_id].status == ProgressStatus.COMPLETED,
            }
        )
    return result


# ---------------------------------------------------------------------------
# 章节进度写入口（学习路径完成步骤时也走这里，保持两处口径一致）
# ---------------------------------------------------------------------------


_PROGRESS_TOUCH_SQL = text(
    """
    INSERT INTO mm_knowledge_point_progress
        (user_id, knowledge_point_id, status, first_accessed_at, last_accessed_at,
         completed_at, created_at, updated_at)
    VALUES
        (:user_id, :point_id, :in_progress, :now, :now, NULL, :now, :now)
    ON CONFLICT(user_id, knowledge_point_id) DO UPDATE SET
        last_accessed_at = excluded.last_accessed_at,
        updated_at = excluded.updated_at
    RETURNING id
    """
)

_PROGRESS_COMPLETE_SQL = text(
    """
    INSERT INTO mm_knowledge_point_progress
        (user_id, knowledge_point_id, status, first_accessed_at, last_accessed_at,
         completed_at, created_at, updated_at)
    VALUES
        (:user_id, :point_id, :completed, :now, :now, :now, :now, :now)
    ON CONFLICT(user_id, knowledge_point_id) DO UPDATE SET
        status = :completed,
        last_accessed_at = excluded.last_accessed_at,
        updated_at = excluded.updated_at,
        completed_at = COALESCE(mm_knowledge_point_progress.completed_at, excluded.completed_at)
    RETURNING id
    """
)


def _run_progress_upsert(
    session: Session, statement, *, user_id: int, point_id: int, commit: bool
) -> KnowledgePointProgress:
    """执行章节进度原子 upsert，按需提交并返回 ORM 行。"""
    now = utcnow()
    row_id = session.execute(
        statement,
        {
            "user_id": user_id,
            "point_id": point_id,
            "in_progress": ProgressStatus.IN_PROGRESS,
            "completed": ProgressStatus.COMPLETED,
            "now": now,
        },
    ).scalar_one()
    row = session.get(KnowledgePointProgress, int(row_id))
    if row is None:  # pragma: no cover - 数据库刚写入，理论上不会发生
        raise HTTPException(status_code=500, detail="章节进度写入失败")
    if commit:
        session.commit()
    return row


def touch_progress(
    session: Session, *, user_id: int, point_id: int, commit: bool = True
) -> KnowledgePointProgress:
    """进入章节：首次建 ``in_progress``，重复进入只更新 ``last_accessed_at``。

    用 ``ON CONFLICT`` 原子写入，并发首次进入不会撞唯一约束；已完成状态
    只改时间字段，**不打回**。
    """
    return _run_progress_upsert(
        session, _PROGRESS_TOUCH_SQL, user_id=user_id, point_id=point_id, commit=commit
    )


def complete_progress(
    session: Session, *, user_id: int, point_id: int, commit: bool = True
) -> KnowledgePointProgress:
    """明确完成本章：写 ``completed`` 与 ``completed_at``（幂等）。"""
    return _run_progress_upsert(
        session, _PROGRESS_COMPLETE_SQL, user_id=user_id, point_id=point_id, commit=commit
    )


def mark_completed_by_path_step(
    session: Session, *, user_id: int, point_id: int, commit: bool = True
) -> None:
    """学习路径里完成某一步时，同步把对应章节标记为已完成。

    这是“既有可靠完成条件”的唯一来源：用户在学习路径中**明确**完成了该
    知识点的步骤。浏览章节、答错一题都不会触发。
    """
    complete_progress(session, user_id=user_id, point_id=point_id, commit=commit)


def _sync_path_steps_completed(
    session: Session, *, user_id: int, point_id: int, commit: bool = True
) -> None:
    """章节「完成本章」后，同步把当前 active 路径里对应章节的待学步骤标记完成。

    与 ``mark_completed_by_path_step`` 对称：两个“完成”入口互为镜像，不会
    出现路径建议指向一个用户早已在本页完成的章节。
    """
    now = utcnow()
    steps = list(
        session.exec(
            select(LearningPathStep)
            .join(LearningPath, LearningPath.id == LearningPathStep.path_id)
            .where(
                LearningPath.user_id == user_id,
                LearningPath.status == "active",
                LearningPathStep.kp_id == point_id,
                LearningPathStep.status != "completed",
            )
        ).all()
    )
    if not steps:
        return
    path_ids = {int(step.path_id) for step in steps}
    for step in steps:
        step.status = "completed"
        step.completed_at = step.completed_at or now
        session.add(step)
    for path_id in path_ids:
        pending = session.exec(
            select(LearningPathStep).where(
                LearningPathStep.path_id == path_id,
                LearningPathStep.status != "completed",
            )
        ).all()
        if not pending:
            path = session.get(LearningPath, path_id)
            if path is not None and path.status != "completed":
                path.status = "completed"
                path.updated_at = now
                session.add(path)
    if commit:
        session.commit()


# ---------------------------------------------------------------------------
# 接口
# ---------------------------------------------------------------------------


@router.get("/courses/{course_uuid}/learning", summary="课程学习概览")
def learning_overview(
    course_uuid: str,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """课程学习首页所需的一切：章节状态、课程进度、掌握度、学习路径与学习建议。

    课程进度按真实章节记录（``mm_knowledge_point_progress``）计算，
    不用知识内容条数近似；没有掌握度记录时 ``mastery`` 为空数组，
    前端显示"暂无掌握度记录"而不是 0%。
    """
    course = get_course_or_404(session, course_uuid)
    ensure_can_view(user, course)

    points = _ordered_points(session, course)
    point_ids = [int(p.id) for p in points if p.id is not None]
    progress_map = _progress_map(session, int(user.id), point_ids)
    mastery_map = _mastery_map(session, int(user.id), course.course_uuid)
    path = _active_path(session, int(user.id), course.course_uuid)

    chapters = []
    for point in points:
        kp_id = int(point.id or 0)
        row = progress_map.get(kp_id)
        mastery = mastery_map.get(kp_id)
        chapters.append(
            {
                "kp_id": kp_id,
                "title": point.title,
                "description": point.description,
                "chapter_no": point.chapter_no,
                "status": _chapter_state(row),
                "mastery": mastery["mastery"] if mastery else None,
            }
        )

    completed = sum(1 for row in chapters if row["status"] == ProgressStatus.COMPLETED)
    in_progress = sum(1 for row in chapters if row["status"] == ProgressStatus.IN_PROGRESS)
    not_started = sum(1 for row in chapters if row["status"] == ProgressStatus.NOT_STARTED)
    total = len(chapters)
    percent = int(completed * 100 / total + 0.5) if total else 0
    mastered = sum(1 for row in mastery_map.values() if row["mastery"] >= STRONG_MASTERY)
    weak = sum(1 for row in mastery_map.values() if row["mastery"] < WEAK_MASTERY)

    suggestions = _build_suggestions(points, progress_map, mastery_map, path)
    continue_target = suggestions.get("continue")
    prerequisites = (
        _prerequisites_of(session, int(continue_target["kp_id"]), user, progress_map)
        if continue_target
        else []
    )
    return {
        "course": course_payload(course),
        "summary": {
            "total_chapters": total,
            "completed": completed,
            "in_progress": in_progress,
            "not_started": not_started,
            "progress_percent": percent,
            "mastered": mastered,
            "weak": weak,
            "has_mastery_records": bool(mastery_map),
        },
        "chapters": chapters,
        "mastery": [mastery_map[kp_id] for kp_id in sorted(mastery_map)],
        "suggestions": {
            "continue": continue_target,
            "review": _review_suggestions(points, progress_map, mastery_map),
            "prerequisites": prerequisites,
        },
    }


@router.get(
    "/courses/{course_uuid}/chapters/{knowledge_point_id}",
    summary="章节学习详情",
)
def chapter_detail(
    course_uuid: str,
    knowledge_point_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """章节学习工作区：正文分区、学习资源、三维演示、章节练习与上下章。"""
    course, point = _point_and_course(session, course_uuid, knowledge_point_id, user)

    points = _ordered_points(session, course)
    progress_map = _progress_map(session, int(user.id), [int(p.id) for p in points if p.id])
    mastery_map = _mastery_map(session, int(user.id), course.course_uuid)
    progress = progress_map.get(knowledge_point_id)
    mastery = mastery_map.get(knowledge_point_id)

    # 学习资源：课程级（kp_id 为空）+ 本章级，学生只看已审核通过的
    statement = select(LearningResource).where(
        LearningResource.course_uuid == course.course_uuid
    )
    if user.role == UserRole.STUDENT:
        statement = statement.where(LearningResource.status == "approved")
    resources = list(session.exec(statement.order_by(LearningResource.id.desc())).all())  # type: ignore[attr-defined]
    chapter_resources = [
        {
            "id": row.id,
            "title": row.title,
            "resource_type": row.resource_type,
            "degraded": row.degraded,
            "scope": "chapter" if row.kp_id == knowledge_point_id else "course",
        }
        for row in resources
        if row.kp_id is None or row.kp_id == knowledge_point_id
    ]

    # 三维演示：只有关联了资产才给，前端据此决定是否渲染查看器
    assets = [
        {
            "id": row.id,
            "name": row.name,
            "glb_path": row.glb_path,
            "manifest": row.manifest or {},
            "hotspots": row.hotspots or [],
        }
        for row in session.exec(
            select(Asset3D).where(
                Asset3D.course_uuid == course.course_uuid,
                Asset3D.kp_id == knowledge_point_id,
                Asset3D.status == "published",
            )
        ).all()
    ]

    # 章节练习：按知识点 id 筛选，不混入其它课程/章节的测验
    quizzes = [
        {
            "id": row.id,
            "title": row.title,
            "question_count": len((row.content or {}).get("questions") or []),
            "degraded": row.degraded,
        }
        for row in resources
        if row.resource_type == "quiz" and row.kp_id == knowledge_point_id
    ]

    index = next(
        (i for i, p in enumerate(points) if int(p.id or 0) == knowledge_point_id), None
    )
    previous_point = points[index - 1] if index is not None and index > 0 else None
    next_point = points[index + 1] if index is not None and index + 1 < len(points) else None

    def neighbor(row: Optional[KnowledgePoint]) -> Optional[dict]:
        if row is None:
            return None
        return {
            "id": int(row.id or 0),
            "title": row.title,
        }

    return {
        "course": course_payload(course),
        "chapter": {
            "id": knowledge_point_id,
            "title": point.title,
            "description": point.description,
            "chapter_no": point.chapter_no,
            "status": _chapter_state(progress),
        },
        "progress": _progress_payload(progress),
        "mastery": mastery,
        "sections": _chapter_sections(session, knowledge_point_id),
        "section_labels": SECTION_LABELS,
        "section_order": list(SECTION_ORDER),
        "resources": chapter_resources,
        "assets3d": assets,
        "quizzes": quizzes,
        "prerequisites": _prerequisites_of(session, knowledge_point_id, user, progress_map),
        "neighbors": {"previous": neighbor(previous_point), "next": neighbor(next_point)},
    }


@router.post(
    "/courses/{course_uuid}/chapters/{knowledge_point_id}/progress",
    summary="进入章节（建立/刷新学习进度）",
)
def touch_chapter_progress(
    course_uuid: str,
    knowledge_point_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """首次进入建立 ``in_progress``；重复进入只更新 ``last_accessed_at``。

    已完成的状态不会被打回进行中；答错一题、刷新页面都不会改变完成状态。
    """
    _point_and_course(session, course_uuid, knowledge_point_id, user)
    row = touch_progress(session, user_id=int(user.id), point_id=knowledge_point_id)
    return {"progress": _progress_payload(row)}


@router.post(
    "/courses/{course_uuid}/chapters/{knowledge_point_id}/complete",
    summary="完成本章",
)
def complete_chapter(
    course_uuid: str,
    knowledge_point_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """明确点击「完成本章」后才写 ``completed``（幂等，可重复调用）。"""
    _point_and_course(session, course_uuid, knowledge_point_id, user)
    row = complete_progress(
        session, user_id=int(user.id), point_id=knowledge_point_id, commit=False
    )
    _sync_path_steps_completed(
        session, user_id=int(user.id), point_id=knowledge_point_id, commit=False
    )
    session.commit()
    return {"progress": _progress_payload(row)}


__all__ = [
    "complete_progress",
    "mark_completed_by_path_step",
    "router",
    "touch_progress",
]

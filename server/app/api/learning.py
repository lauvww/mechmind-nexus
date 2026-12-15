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

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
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
    LearningResource,
    ProgressStatus,
    User,
    UserRole,
)
from app.models.course import PointStatus
from app.services.agents import assess as assess_agent
from app.services.agents import path as path_agent
from app.services.agents.assess import WEAK_THRESHOLD
from app.services.agents.progress import (
    complete_progress,
    sync_path_steps_completed,
    touch_progress,
)
from app.services.learning import wrong_questions as wrong_question_service

router = APIRouter()

# 薄弱阈值与 assess Agent 同一来源，不新造第二套判定
WEAK_MASTERY = WEAK_THRESHOLD
# 掌握良好：用于"学完了推荐复习"时挑最需要巩固的一章
STRONG_MASTERY = 0.8
# 学习建议里最多列几章，避免一门 165 章的课程把建议区撑爆
MAX_REVIEW_SUGGESTIONS = 5
# 章节详情首屏每个分区返回的条数；剩余正文走分页接口按需加载。
# 单章正文可达 4 MB+，不能一次性传输（网络与 JSON 解析都会卡首屏）。
SECTION_PAGE_SIZE = 20
MAX_SECTION_PAGE_SIZE = 50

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

    排序：先 ``sort_order``（导入时按教材顺序写入的课程内整体次序），再 ``id``
    兜底。**不按 ``chapter_no`` 全局排序**：一门课由两本教材合并时（工程力学 =
    理力 + 材力），两本书的章号都从 1 开始，按章号排会把材力第1章插到理力
    第1章后面，打乱 ``sort_order`` 已经确定的教材顺序。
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
                KnowledgePoint.id.asc(),  # type: ignore[attr-defined]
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


def _section_filters(point_id: int, section: str) -> list:
    """章节正文的可见性 + 分区过滤条件（详情与分页共用同一份口径）。"""
    return [
        ChunkKnowledgePoint.kp_id == point_id,
        # related/extension 不是章节正文分区，显式排除，不静默并进拓展知识
        ChunkKnowledgePoint.relation_type == section,
        KnowledgeChunk.status == "published",
        KnowledgeChunk.quality_status == "approved",
    ]


def _section_order_by() -> tuple:
    """章节正文的阅读顺序：导入顺序优先，chunk_id 兜底。

    **不按标题重排**——标题排序会把“（1）”“（2）”跨节拼在一起，
    破坏教材阅读顺序。
    """
    return (
        ChunkKnowledgePoint.order_index.asc(),  # type: ignore[attr-defined]
        ChunkKnowledgePoint.chunk_id.asc(),  # type: ignore[attr-defined]
    )


def _section_count(session: Session, point_id: int, section: str) -> int:
    """某一分区的正文条数（只 COUNT，不把正文读进内存）。"""
    return int(
        session.exec(
            select(func.count())
            .select_from(ChunkKnowledgePoint)
            .join(KnowledgeChunk, KnowledgeChunk.id == ChunkKnowledgePoint.chunk_id)
            .where(*_section_filters(point_id, section))
        ).one()
    )


def _section_page(
    session: Session, point_id: int, section: str, offset: int, limit: int
) -> list[dict]:
    """取某一分区的一页正文（SQL 层 LIMIT/OFFSET，不加载整章）。"""
    rows = session.exec(
        select(KnowledgeChunk)
        .join(ChunkKnowledgePoint, ChunkKnowledgePoint.chunk_id == KnowledgeChunk.id)
        .where(*_section_filters(point_id, section))
        .order_by(*_section_order_by())
        .offset(offset)
        .limit(limit)
    ).all()
    return [
        {"title": chunk.title or "未命名内容", "content": chunk.content or ""}
        for chunk in rows
    ]


def _section_summary(session: Session, point_id: int) -> dict[str, dict]:
    """章节详情的分区摘要：总数 + 首屏若干条，正文不随详情全量返回。

    每个分区各发一条 ``COUNT`` 与一条带 ``LIMIT`` 的查询；单章正文可达 4 MB+
    （实测机械设计第 2 章 1,384 篇），不能为了取前面 20 条把整章读进来。
    """
    return {
        section: {
            "total": _section_count(session, point_id, section),
            "items": _section_page(session, point_id, section, 0, SECTION_PAGE_SIZE),
        }
        for section in SECTION_ORDER
    }


def _visible_points(session: Session, points: list[KnowledgePoint], viewer: User) -> set[int]:
    """过滤出当前用户可见的知识点 id（跨课程的前置知识要用）。"""
    if not points:
        return set()
    course_ids = {int(point.course_id) for point in points}
    courses = session.exec(select(Course).where(Course.id.in_(course_ids))).all()  # type: ignore[attr-defined]
    visible_courses = {int(row.id) for row in courses if row.id is not None and can_view(viewer, row)}
    # 草稿/归档章节是教师维护态：即使课程可见，也不能作为前置知识展示给学生。
    return {
        int(point.id or 0)
        for point in points
        if point.status == PointStatus.PUBLISHED
        and int(point.course_id) in visible_courses
    }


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
    """当前用户在本课程的有效路径。

    优先取 ``status='active'`` 的最新一条；没有 active 时退回最新一条
    ``completed``（全部学完后仍要显示 100% 的路径）。**不取 archived**：
    归档路径是历史记录，不能让概览把它的下一步当成当前建议。
    """
    base = select(LearningPath).where(
        LearningPath.user_id == user_id,
        LearningPath.course_uuid == course_uuid,
    )
    path_row = session.exec(
        base.where(LearningPath.status == "active")
        .order_by(LearningPath.id.desc())  # type: ignore[attr-defined]
        .limit(1)
    ).first()
    if path_row is None:
        path_row = session.exec(
            base.where(LearningPath.status == "completed")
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
            }
        )
    return result



# ---------------------------------------------------------------------------
# 章节正文分页
# ---------------------------------------------------------------------------


@router.get(
    "/courses/{course_uuid}/chapters/{knowledge_point_id}/sections/{section}",
    summary="章节正文分页接口",
)
def chapter_sections_page(
    course_uuid: str,
    knowledge_point_id: int,
    section: str,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=SECTION_PAGE_SIZE, ge=1, le=MAX_SECTION_PAGE_SIZE),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """返回章节正文的分页数据，配合章节详情首屏使用。

    ``section`` 必须为 core / supplementary / reference 之一；``offset`` 从
    首屏之后的位置继续取。返回 ``total``（全部条数）与 ``items``（本页内容），
    不截断正文，前端按需继续加载。
    """
    if section not in SECTION_ORDER:
        raise HTTPException(status_code=404, detail="未知分区")

    _course, point = _point_and_course(session, course_uuid, knowledge_point_id, user)
    point_id = int(point.id or 0)
    total = _section_count(session, point_id, section)
    items = [
        {"index": offset + position, **row}
        for position, row in enumerate(
            _section_page(session, point_id, section, offset, limit)
        )
    ]
    return {
        "section": section,
        "total": total,
        "offset": offset,
        "limit": limit,
        "items": items,
    }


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
                "chapter_no": point.chapter_no,
                "group_label": point.group_label,
                "status": _chapter_state(row),
                "mastery": mastery["mastery"] if mastery else None,
            }
        )

    completed = sum(1 for row in chapters if row["status"] == ProgressStatus.COMPLETED)
    in_progress = sum(1 for row in chapters if row["status"] == ProgressStatus.IN_PROGRESS)
    not_started = sum(1 for row in chapters if row["status"] == ProgressStatus.NOT_STARTED)
    total = len(chapters)
    percent = int(completed * 100 / total + 0.5) if total else 0
    # 掌握度统计只算本课程**已发布**章节：草稿/归档章的旧记录不能进「掌握良好 /
    # 待加强」，否则概览会出现学生看不到的章节在计数。
    visible_point_ids = set(point_ids)
    visible_mastery = {
        kp_id: row for kp_id, row in mastery_map.items() if kp_id in visible_point_ids
    }
    mastered = sum(1 for row in visible_mastery.values() if row["mastery"] >= STRONG_MASTERY)
    weak = sum(1 for row in visible_mastery.values() if row["mastery"] < WEAK_MASTERY)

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
            "has_mastery_records": bool(visible_mastery),
        },
        "chapters": chapters,
        "mastery": [visible_mastery[kp_id] for kp_id in sorted(visible_mastery)],
        "suggestions": {
            "continue": continue_target,
            # 复习与统计同口径：只在本课程已发布章节范围内推荐
            "review": _review_suggestions(points, visible_mastery),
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

    # 学习资源：课程级（kp_id 为空）+ 本章级，学生只看已审核通过的。
    # 过滤下推到 SQL：不要为了取本章资源把整门课的历史资源全读进内存。
    statement = select(LearningResource).where(
        LearningResource.course_uuid == course.course_uuid,
        or_(
            LearningResource.kp_id.is_(None),
            LearningResource.kp_id == knowledge_point_id,
        ),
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
                # 包含课程级（kp_id 为空）和本章级（等于当前知识点）
                or_(Asset3D.kp_id == knowledge_point_id, Asset3D.kp_id.is_(None)),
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

    section_summary = _section_summary(session, knowledge_point_id)
    return {
        "course": course_payload(course),
        "chapter": {
            "id": knowledge_point_id,
            "title": point.title,
            "chapter_no": point.chapter_no,
            "group_label": point.group_label,
            "status": _chapter_state(progress),
        },
        "progress": _progress_payload(progress),
        "mastery": mastery,
        "sections": section_summary,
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
    sync_path_steps_completed(
        session, user_id=int(user.id), point_id=knowledge_point_id, commit=False
    )
    session.commit()
    return {"progress": _progress_payload(row)}


# ---------------------------------------------------------------------------
# 学生错题本与复习中心
# ---------------------------------------------------------------------------


class WrongQuestionPracticeRequest(BaseModel):
    answer: str = Field(default="", max_length=4000)


@router.get("/wrong-questions", summary="我的错题本列表与统计")
def list_wrong_questions_api(
    course_uuid: Optional[str] = Query(default=None),
    kp_id: Optional[int] = Query(default=None),
    question_type: Optional[str] = Query(default=None),
    review_status: Optional[str] = Query(default=None, pattern="^(new|reviewing|mastered)$"),
    wrong_since: Optional[str] = Query(default=None, description="最近错误时间下界 YYYY-MM-DD"),
    wrong_until: Optional[str] = Query(default=None, description="最近错误时间上界 YYYY-MM-DD"),
    sort: str = Query(default="recent", pattern="^(recent|wrong_count|status)$"),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """错题列表：只返回当前用户自己的错题；顶部统计按全部错题计算。"""
    return wrong_question_service.list_wrong_questions(
        session,
        int(user.id),
        course_uuid=course_uuid,
        kp_id=kp_id,
        question_type=question_type,
        review_status=review_status,
        wrong_since=wrong_since,
        wrong_until=wrong_until,
        sort=sort,
    )


@router.get("/wrong-questions/stats", summary="我的错题复习统计")
def wrong_questions_stats_api(
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    data = wrong_question_service.list_wrong_questions(session, int(user.id))
    return {"stats": data["stats"], "filters": data["filters"]}


@router.get("/wrong-questions/{wrong_id}", summary="错题详情")
def wrong_question_detail_api(
    wrong_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    return wrong_question_service.wrong_question_detail(session, int(user.id), wrong_id)


@router.get("/wrong-questions/{wrong_id}/attempts", summary="错题历史作答记录")
def wrong_question_attempts_api(
    wrong_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    return wrong_question_service.wrong_question_attempts(session, int(user.id), wrong_id)


@router.post("/wrong-questions/{wrong_id}/practice", summary="错题重新练习（复用现有评分）")
def wrong_question_practice_api(
    wrong_id: int,
    payload: WrongQuestionPracticeRequest,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    return wrong_question_service.practice_wrong_question(
        session, int(user.id), wrong_id, payload.answer
    )


__all__ = ["router"]

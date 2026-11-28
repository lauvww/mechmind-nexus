"""课程域接口：课程 / 章级知识点 / 内容块。

权限模型：
- 读取：已发布课程对全部登录用户开放；草稿只对作者与教师/管理员开放；
- 写入：教师及以上，且教师只能改自己创建的课程（管理员不限）；
- 内容块与知识点继承课程的编辑权限。

结构（2026-11-27 重构后）：课程直接包含章级知识点，没有独立的章节接口；
课程详情页的目录就是知识点列表（按 ``chapter_no`` / ``sort_order`` 排序）。
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, func, or_
from sqlalchemy.exc import IntegrityError
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.core.deps import (
    can_edit,
    ensure_can_edit,
    ensure_can_teach,
    ensure_can_view,
    get_course_or_404,
)
from app.core.security import get_current_user, get_optional_user
from app.core.time import iso_utc
from app.db import get_session
from app.models import (
    Asset3D,
    BlockType,
    ChunkKnowledgePoint,
    ContentBlock,
    Course,
    CourseStatus,
    KnowledgePoint,
    KnowledgePointRelation,
    LearningResource,
    PointStatus,
    QuizAttempt,
    QuizItem,
    User,
    UserRole,
)
from app.models.user import utcnow
from app.services.knowledge import ingestion
from app.services.knowledge.cache import invalidate_retrieval

logger = logging.getLogger(__name__)


def _update_fields(payload: BaseModel, required: tuple[str, ...]) -> dict:
    """PATCH 字段清洗：显式 null 只允许写可空列。

    ``exclude_unset`` 会保留用户显式传的 ``null``，直接 setattr 到 NOT NULL 列
    就是 500（实测 ``PATCH /courses {name: null}``）。这里对必填列直接 422。
    """
    data = payload.model_dump(exclude_unset=True)
    for field in required:
        if field in data and data[field] is None:
            raise HTTPException(status_code=422, detail=f"{field} 不能为空")
    return data


router = APIRouter()


# ---------------------------------------------------------------------------
# 请求体
# ---------------------------------------------------------------------------


class CourseCreate(BaseModel):
    """创建课程。"""

    name: str = Field(min_length=1, max_length=200)
    category: str = Field(default="", max_length=64)
    description: str = ""
    sort_order: int = 0
    status: str = Field(default=CourseStatus.DRAFT, pattern="^(draft|published|archived)$")


class CourseUpdate(BaseModel):
    """更新课程。"""

    name: Optional[str] = None
    category: Optional[str] = None
    description: Optional[str] = None
    sort_order: Optional[int] = None
    status: Optional[str] = Field(default=None, pattern="^(draft|published|archived)$")


class KnowledgePointCreate(BaseModel):
    """创建章级知识点。"""

    code: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=200)
    description: str = ""
    chapter_no: int = 0
    sort_order: int = 0
    status: str = Field(default=PointStatus.PUBLISHED, pattern="^(draft|published|archived)$")


class KnowledgePointUpdate(BaseModel):
    """更新知识点（全部字段可选）。"""

    code: Optional[str] = None
    title: Optional[str] = None
    description: Optional[str] = None
    chapter_no: Optional[int] = None
    sort_order: Optional[int] = None
    status: Optional[str] = Field(default=None, pattern="^(draft|published|archived)$")


class PointRelationCreate(BaseModel):
    """创建知识点关联。"""

    target_kp_id: int
    relation_type: str = Field(default="related", pattern="^(prerequisite|related|extension)$")
    weight: float = Field(default=1.0, ge=0.0, le=10.0)


class BlockCreate(BaseModel):
    """创建内容块。"""

    kp_id: Optional[int] = None
    block_type: str = Field(default=BlockType.MARKDOWN, pattern="^markdown$")
    title: str = ""
    payload: dict = Field(default_factory=dict)
    order_index: Optional[int] = None
    origin: str = "manual"
    visible: bool = True


class BlockUpdate(BaseModel):
    """更新内容块。"""

    title: Optional[str] = None
    payload: Optional[dict] = None
    order_index: Optional[int] = None
    visible: Optional[bool] = None


# ---------------------------------------------------------------------------
# 序列化
# ---------------------------------------------------------------------------


def course_payload(course: Course) -> dict:
    """课程的对外结构（只暴露前端需要的字段）。"""
    return {
        "course_uuid": course.course_uuid,
        "name": course.name,
        "category": course.category,
        "description": course.description,
        "sort_order": course.sort_order,
        "status": course.status,
        "owner_id": course.owner_id,
        "created_at": iso_utc(course.created_at),
        "updated_at": iso_utc(course.updated_at),
    }


def point_payload(point: KnowledgePoint) -> dict:
    """知识点的对外结构（章级，无父子层级）。"""
    return {
        "id": point.id,
        "course_id": point.course_id,
        "code": point.code,
        "title": point.title,
        "description": point.description,
        "chapter_no": point.chapter_no,
        "sort_order": point.sort_order,
        "status": point.status,
        "created_at": iso_utc(point.created_at),
        "updated_at": iso_utc(point.updated_at),
    }


def block_payload(block: ContentBlock) -> dict:
    """内容块的对外结构（payload 原样返回）。"""
    return {
        "id": block.id,
        "course_uuid": block.course_uuid,
        "kp_id": block.kp_id,
        "block_type": block.block_type,
        "title": block.title,
        "payload": block.payload or {},
        "order_index": block.order_index,
        "origin": block.origin,
        "visible": block.visible,
        "created_at": iso_utc(block.created_at),
    }


# ---------------------------------------------------------------------------
# 课程
# ---------------------------------------------------------------------------


@router.get("/courses", summary="课程列表")
def list_courses(
    status: Optional[str] = Query(default=None),
    category: Optional[str] = Query(default=None),
    mine: bool = Query(default=False, description="只看我创建的课程"),
    session: Session = Depends(get_session),
    user: Optional[User] = Depends(get_optional_user),
) -> dict:
    """学生看到已发布课程；教师/管理员额外看到草稿。"""
    statement = select(Course)
    if status:
        statement = statement.where(Course.status == status)
    if category:
        statement = statement.where(Course.category == category)
    if mine:
        if user is None:
            raise HTTPException(status_code=401, detail="请先登录")
        statement = statement.where(Course.owner_id == user.id)
    rows = list(
        session.exec(
            statement.order_by(Course.sort_order.asc(), Course.id.asc())  # type: ignore[attr-defined]
        ).all()
    )

    if user is None:
        rows = [row for row in rows if row.status == CourseStatus.PUBLISHED]
    elif user.role == UserRole.STUDENT:
        rows = [
            row
            for row in rows
            if row.status == CourseStatus.PUBLISHED or row.owner_id == user.id
        ]
    return {"count": len(rows), "courses": [course_payload(row) for row in rows]}


@router.post("/courses", summary="创建课程（教师/管理员）")
def create_course(
    payload: CourseCreate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """新建课程，作者即当前用户。``sort_order`` 缺省时排到最后。"""
    ensure_can_teach(user)
    order = payload.sort_order
    if not order:
        existing = list(session.exec(select(Course.sort_order)).all())
        order = max((int(row) for row in existing), default=0) + 1
    course = Course(
        name=payload.name,
        category=payload.category,
        description=payload.description,
        sort_order=order,
        status=payload.status,
        owner_id=user.id,
    )
    session.add(course)
    session.commit()
    session.refresh(course)
    return course_payload(course)


@router.get("/courses/{course_uuid}", summary="课程详情（含知识点与内容块）")
def get_course(
    course_uuid: str,
    session: Session = Depends(get_session),
    user: Optional[User] = Depends(get_optional_user),
) -> dict:
    """一次性返回课程、知识点（即章节目录）与内容块，前端少发几个请求。"""
    course = get_course_or_404(session, course_uuid)
    if user is None:
        if course.status != CourseStatus.PUBLISHED:
            raise HTTPException(status_code=404, detail="课程不存在")
    else:
        ensure_can_view(user, course)

    points = list(
        session.exec(
            select(KnowledgePoint)
            .where(KnowledgePoint.course_id == course.id)
            .order_by(
                KnowledgePoint.sort_order.asc(),  # type: ignore[attr-defined]
                KnowledgePoint.chapter_no.asc(),  # type: ignore[attr-defined]
                KnowledgePoint.code.asc(),  # type: ignore[attr-defined]
            )
        ).all()
    )
    blocks = list(
        session.exec(
            select(ContentBlock)
            .where(ContentBlock.course_uuid == course_uuid)
            .order_by(ContentBlock.order_index.asc(), ContentBlock.id.asc())
        ).all()
    )
    # visible=false 是教师暂存/隐藏的内容（草稿试题、内部说明）；
    # 只有编辑者能看到，学生与匿名访客必须过滤掉。
    if not can_edit(user, course):
        blocks = [row for row in blocks if row.visible]
    # 每章内容数：详情页直接显示"本章有多少条知识内容"，不必再发一次请求
    counts = _chunk_counts(session, [int(row.id) for row in points if row.id is not None])
    return {
        "course": course_payload(course),
        "knowledge_points": [
            {**point_payload(row), "chunk_count": counts.get(int(row.id or 0), 0)}
            for row in points
        ],
        "content_blocks": [block_payload(row) for row in blocks],
    }


def _chunk_counts(session: Session, kp_ids: list[int]) -> dict[int, int]:
    """知识点 → 关联知识内容条数。"""
    if not kp_ids:
        return {}
    rows = session.exec(
        select(ChunkKnowledgePoint.kp_id, func.count())
        .where(ChunkKnowledgePoint.kp_id.in_(kp_ids))  # type: ignore[attr-defined]
        .group_by(ChunkKnowledgePoint.kp_id)
    ).all()
    return {int(kp_id): int(count) for kp_id, count in rows}


@router.patch("/courses/{course_uuid}", summary="更新课程")
def update_course(
    course_uuid: str,
    payload: CourseUpdate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """更新课程基本信息与发布状态。"""
    course = get_course_or_404(session, course_uuid)
    ensure_can_edit(user, course)
    data = _update_fields(
        payload, ("name", "category", "description", "sort_order", "status")
    )
    for field, value in data.items():
        setattr(course, field, value)
    course.updated_at = utcnow()
    session.add(course)
    session.commit()
    session.refresh(course)
    # 课程状态/名称决定全局检索的可见集合与引用里的课程名，必须同时清
    # BM25 与向量矩阵两份缓存；只清一份会出现"下架后仍能检索到"。
    invalidate_retrieval()
    return course_payload(course)


@router.delete("/courses/{course_uuid}", summary="删除课程")
def delete_course(
    course_uuid: str,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """删除课程及其全部关联数据，在同一个事务内提交。

    顺序：作答 → 路径步骤 → 路径 → 题目 → 资源 → 内容块 → 3D 资产 →
    知识点（含内容关联与知识点关系）→ 课程。

    知识内容本身**不随课程删除**：一段内容可能被别的课程通过多对多关联复用，
    删课只解除关联。没有任何知识点关联的内容由
    ``scripts/ops/database/prune_orphan_chunks.py`` 清理（也可在此显式调用）。

    媒体文件不随课程删除：``MediaFile`` 没有课程外键，可能被其他课程/资产共享。
    """
    from app.models import LearningPath, LearningPathStep

    course = get_course_or_404(session, course_uuid)
    ensure_can_edit(user, course)
    uuid = course.course_uuid

    path_rows = list(
        session.exec(select(LearningPath).where(LearningPath.course_uuid == uuid)).all()
    )
    resource_rows = list(
        session.exec(
            select(LearningResource).where(LearningResource.course_uuid == uuid)
        ).all()
    )
    point_rows = list(
        session.exec(
            select(KnowledgePoint).where(KnowledgePoint.course_id == course.id)
        ).all()
    )
    path_ids = [row.id for row in path_rows if row.id is not None]
    resource_ids = [row.id for row in resource_rows if row.id is not None]
    point_ids = [row.id for row in point_rows if row.id is not None]

    if path_ids:
        for step in session.exec(
            select(LearningPathStep).where(LearningPathStep.path_id.in_(path_ids))  # type: ignore[attr-defined]
        ).all():
            session.delete(step)
    for row in session.exec(select(QuizAttempt).where(QuizAttempt.course_uuid == uuid)).all():
        session.delete(row)
    if resource_ids or point_ids:
        # 资源下的题目，以及已失去资源但 kp 仍属于本课程的孤儿题目。
        item_filter = QuizItem.resource_id.in_(resource_ids)  # type: ignore[attr-defined]
        if point_ids:
            item_filter = or_(
                item_filter,
                and_(
                    QuizItem.resource_id.is_(None),  # type: ignore[attr-defined]
                    QuizItem.kp_id.in_(point_ids),  # type: ignore[attr-defined]
                ),
            )
        for item in session.exec(select(QuizItem).where(item_filter)).all():
            session.delete(item)
    for row in path_rows:
        session.delete(row)
    for row in resource_rows:
        session.delete(row)
    for row in session.exec(select(Asset3D).where(Asset3D.course_uuid == uuid)).all():
        session.delete(row)
    for row in session.exec(select(ContentBlock).where(ContentBlock.course_uuid == uuid)).all():
        session.delete(row)
    if point_ids:
        # 内容关联与知识点关系都是外键 CASCADE，这里显式删一遍便于统计与跨库一致。
        for link in session.exec(
            select(ChunkKnowledgePoint).where(
                ChunkKnowledgePoint.kp_id.in_(point_ids)  # type: ignore[attr-defined]
            )
        ).all():
            session.delete(link)
        for relation in session.exec(
            select(KnowledgePointRelation).where(
                (KnowledgePointRelation.source_kp_id.in_(point_ids))  # type: ignore[attr-defined]
                | (KnowledgePointRelation.target_kp_id.in_(point_ids))  # type: ignore[attr-defined]
            )
        ).all():
            session.delete(relation)
    for row in point_rows:
        session.delete(row)
    # 先落知识点删除，再删课程：没有 ORM relationship 时 UoW 不保证
    # 子表先删，避免数据库 CASCADE 先删掉后出现 "0 rows matched"。
    session.flush()

    session.delete(course)
    session.commit()
    # 分块是批量删的，绕过了 ingestion 的缓存失效入口：
    # 不在这里清，删除后同一进程仍能检索到已删课程的内容。
    invalidate_retrieval()
    return {"deleted": uuid}


# ---------------------------------------------------------------------------
# 章级知识点
# ---------------------------------------------------------------------------


def _get_point_or_404(session: Session, point_id: int) -> KnowledgePoint:
    point = session.get(KnowledgePoint, point_id)
    if point is None:
        raise HTTPException(status_code=404, detail="知识点不存在")
    return point


def _course_of_point(session: Session, point: KnowledgePoint) -> Course:
    """知识点所属课程（权限校验的入口）。"""
    course = session.get(Course, point.course_id)
    if course is None:
        raise HTTPException(status_code=404, detail="课程不存在")
    return course


@router.get("/courses/{course_uuid}/knowledge-points", summary="知识点列表（即章节目录）")
def list_points(
    course_uuid: str,
    session: Session = Depends(get_session),
    user: Optional[User] = Depends(get_optional_user),
) -> dict:
    """返回课程的知识点列表（无父子层级）与每章内容数。"""
    course = get_course_or_404(session, course_uuid)
    if user is None:
        if course.status != CourseStatus.PUBLISHED:
            raise HTTPException(status_code=404, detail="课程不存在")
    else:
        ensure_can_view(user, course)

    points = list(
        session.exec(
            select(KnowledgePoint)
            .where(KnowledgePoint.course_id == course.id)
            .order_by(
                KnowledgePoint.sort_order.asc(),  # type: ignore[attr-defined]
                KnowledgePoint.chapter_no.asc(),  # type: ignore[attr-defined]
                KnowledgePoint.code.asc(),  # type: ignore[attr-defined]
            )
        ).all()
    )
    counts = _chunk_counts(session, [int(row.id) for row in points if row.id is not None])
    payload = []
    for row in points:
        item = point_payload(row)
        item["chunk_count"] = counts.get(int(row.id or 0), 0)
        payload.append(item)
    return {"count": len(payload), "points": payload}


@router.post("/courses/{course_uuid}/knowledge-points", summary="创建知识点")
def create_point(
    course_uuid: str,
    payload: KnowledgePointCreate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """创建章级知识点；同一课程内 ``code`` 唯一。"""
    course = get_course_or_404(session, course_uuid)
    ensure_can_edit(user, course)

    duplicate = session.exec(
        select(KnowledgePoint).where(
            KnowledgePoint.course_id == course.id,
            KnowledgePoint.code == payload.code,
        )
    ).first()
    if duplicate is not None:
        raise HTTPException(status_code=409, detail=f"知识点编码 {payload.code} 已存在")

    order = payload.sort_order
    if not order:
        existing = list(
            session.exec(
                select(KnowledgePoint.sort_order).where(KnowledgePoint.course_id == course.id)
            ).all()
        )
        order = max((int(row) for row in existing), default=0) + 10
    point = KnowledgePoint(
        course_id=int(course.id),
        code=payload.code.strip(),
        title=payload.title.strip(),
        description=payload.description,
        chapter_no=payload.chapter_no,
        sort_order=order,
        status=payload.status,
    )
    session.add(point)
    try:
        session.commit()
    except IntegrityError:
        # 并发下"先查后插"会漏，靠数据库唯一索引兜底
        session.rollback()
        raise HTTPException(status_code=409, detail=f"知识点编码 {payload.code} 已存在") from None
    session.refresh(point)
    return point_payload(point)


@router.patch("/knowledge-points/{point_id}", summary="更新知识点")
def update_point(
    point_id: int,
    payload: KnowledgePointUpdate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """局部更新知识点。"""
    point = _get_point_or_404(session, point_id)
    ensure_can_edit(user, _course_of_point(session, point))

    data = _update_fields(
        payload,
        ("code", "title", "description", "chapter_no", "sort_order", "status"),
    )
    if "code" in data and data["code"] != point.code:
        duplicate = session.exec(
            select(KnowledgePoint).where(
                KnowledgePoint.course_id == point.course_id,
                KnowledgePoint.code == data["code"],
            )
        ).first()
        if duplicate is not None:
            raise HTTPException(status_code=409, detail="知识点编码已存在")
    for field, value in data.items():
        setattr(point, field, value)
    point.updated_at = utcnow()
    session.add(point)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="知识点编码已存在") from None
    session.refresh(point)
    # 知识点状态决定它是否进入检索范围，向量矩阵也必须跟着失效。
    invalidate_retrieval()
    return point_payload(point)


@router.delete("/knowledge-points/{point_id}", summary="删除知识点")
def delete_point(
    point_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """删除知识点：内容关联、知识点关系、掌握度随外键级联清理。

    知识内容本身保留（可能仍被其它知识点引用）；没有任何关联的内容由
    独立清理脚本回收，避免误删跨课程复用的正文。
    """
    point = _get_point_or_404(session, point_id)
    ensure_can_edit(user, _course_of_point(session, point))

    removed_links = ingestion.delete_kp_links(session, point_id)
    for relation in session.exec(
        select(KnowledgePointRelation).where(
            (KnowledgePointRelation.source_kp_id == point_id)
            | (KnowledgePointRelation.target_kp_id == point_id)
        )
    ).all():
        session.delete(relation)
    session.delete(point)
    session.commit()
    invalidate_retrieval()
    return {"deleted": point_id, "removed_chunk_links": removed_links}


# ---------------------------------------------------------------------------
# 知识点关联
# ---------------------------------------------------------------------------


@router.get("/knowledge-points/{point_id}/relations", summary="知识点的关联知识点")
def list_point_relations(
    point_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """列出与某知识点有关的关联（前置有方向，相关/拓展无向）。

    源知识点所在课程必须对当前用户可见；返回的其它知识点也要逐个做可见性
    判断，避免学生通过连续 id 枚举出草稿课程的章节标题。
    """
    point = _get_point_or_404(session, point_id)
    ensure_can_view(user, _course_of_point(session, point))
    rows = list(
        session.exec(
            select(KnowledgePointRelation).where(
                (KnowledgePointRelation.source_kp_id == point_id)
                | (KnowledgePointRelation.target_kp_id == point_id)
            )
        ).all()
    )
    other_ids = {
        row.target_kp_id if row.source_kp_id == point_id else row.source_kp_id for row in rows
    }
    points = {
        int(row.id): row
        for row in session.exec(
            select(KnowledgePoint).where(
                KnowledgePoint.id.in_(other_ids)  # type: ignore[attr-defined]
            )
        ).all()
        if row.id is not None
    }
    visible_points: dict[int, KnowledgePoint] = {}
    for kp_id, row in points.items():
        course = session.get(Course, row.course_id)
        if course is not None and can_edit(user, course):
            visible_points[kp_id] = row
            continue
        if course is None:
            continue
        try:
            ensure_can_view(user, course)
        except HTTPException:
            continue
        visible_points[kp_id] = row
    rows = [
        row
        for row in rows
        if (row.target_kp_id if row.source_kp_id == point_id else row.source_kp_id)
        in visible_points
    ]
    points = visible_points
    return {
        "count": len(rows),
        "relations": [
            {
                "id": row.id,
                "source_kp_id": row.source_kp_id,
                "target_kp_id": row.target_kp_id,
                "relation_type": row.relation_type,
                "weight": row.weight,
                "other_kp_id": (
                    row.target_kp_id if row.source_kp_id == point_id else row.source_kp_id
                ),
                "other_kp_code": (
                    points.get(
                        row.target_kp_id if row.source_kp_id == point_id else row.source_kp_id
                    ).code
                    if points
                    else ""
                ),
                "other_kp_title": (
                    points.get(
                        row.target_kp_id if row.source_kp_id == point_id else row.source_kp_id
                    ).title
                    if points
                    else ""
                ),
            }
            for row in rows
        ],
    }


@router.post("/knowledge-points/{point_id}/relations", summary="创建知识点关联")
def create_point_relation(
    point_id: int,
    payload: PointRelationCreate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """建立教学关联：支持跨课程；``related`` / ``extension`` 按无向去重。"""
    point = _get_point_or_404(session, point_id)
    ensure_can_edit(user, _course_of_point(session, point))
    if payload.target_kp_id == point_id:
        raise HTTPException(status_code=422, detail="知识点不能关联自身")
    target = session.get(KnowledgePoint, payload.target_kp_id)
    if target is None:
        raise HTTPException(status_code=422, detail="目标知识点不存在")
    target_course = _course_of_point(session, target)
    # 已发布的跨课程知识点任何人都可以关联；草稿知识点只有该课程的负责人
    # 能关联。否则教师可以把别人的草稿章节挂进自己的课，变相公开备课内容。
    if target_course.status != CourseStatus.PUBLISHED or target.status != PointStatus.PUBLISHED:
        ensure_can_edit(user, target_course)

    source_id, target_id = int(point_id), int(payload.target_kp_id)
    if payload.relation_type in ("related", "extension"):
        # 无向关系：统一成 (小 id, 大 id)，避免 A→B 与 B→A 各存一条
        source_id, target_id = min(source_id, target_id), max(source_id, target_id)

    existing = session.exec(
        select(KnowledgePointRelation).where(
            KnowledgePointRelation.source_kp_id == source_id,
            KnowledgePointRelation.target_kp_id == target_id,
            KnowledgePointRelation.relation_type == payload.relation_type,
        )
    ).first()
    if existing is not None:
        raise HTTPException(status_code=409, detail="该关联已存在")

    relation = KnowledgePointRelation(
        source_kp_id=source_id,
        target_kp_id=target_id,
        relation_type=payload.relation_type,
        weight=payload.weight,
    )
    session.add(relation)
    session.commit()
    session.refresh(relation)
    # 知识点范围会按关系扩展，关系变化必须让两份检索缓存失效。
    invalidate_retrieval()
    return {
        "id": relation.id,
        "source_kp_id": relation.source_kp_id,
        "target_kp_id": relation.target_kp_id,
        "relation_type": relation.relation_type,
        "weight": relation.weight,
    }


@router.delete("/knowledge-point-relations/{relation_id}", summary="删除知识点关联")
def delete_point_relation(
    relation_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """删除一条知识点关联。"""
    relation = session.get(KnowledgePointRelation, relation_id)
    if relation is None:
        raise HTTPException(status_code=404, detail="关联不存在")
    endpoints: list[KnowledgePoint] = []
    for kp_id in (relation.source_kp_id, relation.target_kp_id):
        point = session.get(KnowledgePoint, kp_id)
        if point is not None:
            endpoints.append(point)
    if not endpoints:
        raise HTTPException(status_code=404, detail="知识点不存在")
    # 无向关系在写入时被归一化成 (小 id, 大 id)，创建者可能不是 source。
    # 只要当前用户能编辑任意一端，就允许解除这条关联。
    if not any(can_edit(user, _course_of_point(session, point)) for point in endpoints):
        raise HTTPException(status_code=403, detail="只有课程创建者或管理员可以编辑")
    session.delete(relation)
    session.commit()
    invalidate_retrieval()
    return {"deleted": relation_id}


# ---------------------------------------------------------------------------
# 内容块
# ---------------------------------------------------------------------------


@router.get("/courses/{course_uuid}/blocks", summary="内容块列表")
def list_blocks(
    course_uuid: str,
    kp_id: Optional[int] = Query(default=None),
    session: Session = Depends(get_session),
    user: Optional[User] = Depends(get_optional_user),
) -> dict:
    """按课程（可选知识点）列出内容块。"""
    course = get_course_or_404(session, course_uuid)
    if user is None:
        if course.status != CourseStatus.PUBLISHED:
            raise HTTPException(status_code=404, detail="课程不存在")
    else:
        ensure_can_view(user, course)
    statement = select(ContentBlock).where(ContentBlock.course_uuid == course_uuid)
    if kp_id is not None:
        statement = statement.where(ContentBlock.kp_id == kp_id)
    rows = list(
        session.exec(
            statement.order_by(ContentBlock.order_index.asc(), ContentBlock.id.asc())
        ).all()
    )
    if not can_edit(user, course):
        rows = [row for row in rows if row.visible]
    return {"count": len(rows), "blocks": [block_payload(row) for row in rows]}


@router.post("/courses/{course_uuid}/blocks", summary="创建内容块")
def create_block(
    course_uuid: str,
    payload: BlockCreate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """在课程下创建内容块（知识点可选）。"""
    course = get_course_or_404(session, course_uuid)
    ensure_can_edit(user, course)
    # 知识点必须属于本课程：否则 A 课程的内容块会挂到 B 课程的知识点上。
    if payload.kp_id is not None:
        point = session.get(KnowledgePoint, payload.kp_id)
        if point is None or point.course_id != course.id:
            raise HTTPException(status_code=422, detail="知识点不存在或不属于该课程")
    order = payload.order_index
    if order is None:
        existing = list(
            session.exec(
                select(ContentBlock.order_index).where(ContentBlock.course_uuid == course_uuid)
            ).all()
        )
        order = max((int(row) for row in existing), default=0) + 1
    block = ContentBlock(
        course_uuid=course_uuid,
        kp_id=payload.kp_id,
        block_type=payload.block_type,
        title=payload.title,
        payload=payload.payload,
        order_index=order,
        origin=payload.origin,
        visible=payload.visible,
    )
    session.add(block)
    session.commit()
    session.refresh(block)
    return block_payload(block)


@router.patch("/blocks/{block_id}", summary="更新内容块")
def update_block(
    block_id: int,
    payload: BlockUpdate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """更新内容块标题/内容/顺序/可见性。"""
    block = session.get(ContentBlock, block_id)
    if block is None:
        raise HTTPException(status_code=404, detail="内容块不存在")
    course = get_course_or_404(session, block.course_uuid)
    ensure_can_edit(user, course)
    for field, value in _update_fields(
        payload, ("title", "payload", "order_index", "visible")
    ).items():
        setattr(block, field, value)
    block.updated_at = utcnow()
    session.add(block)
    session.commit()
    session.refresh(block)
    return block_payload(block)


@router.delete("/blocks/{block_id}", summary="删除内容块")
def delete_block(
    block_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """删除内容块。"""
    block = session.get(ContentBlock, block_id)
    if block is None:
        raise HTTPException(status_code=404, detail="内容块不存在")
    course = get_course_or_404(session, block.course_uuid)
    ensure_can_edit(user, course)
    session.delete(block)
    session.commit()
    return {"deleted": block_id}


__all__ = ["router"]

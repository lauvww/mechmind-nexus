"""课程域接口：课程 / 章节 / 知识点 / 内容块。

权限模型：
- 读取：已发布课程对全部登录用户开放；草稿只对作者与教师/管理员开放；
- 写入：教师及以上，且教师只能改自己创建的课程（管理员不限）；
- 内容块与章节继承课程的编辑权限。
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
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
from app.db import get_session
from app.services import retrieval, vector_index
from app.models import (
    BlockType,
    Chapter,
    ContentBlock,
    Course,
    CourseStatus,
    KnowledgePoint,
    User,
    UserRole,
)
from app.models.user import utcnow

logger = logging.getLogger(__name__)


def _update_fields(payload: BaseModel, required: tuple[str, ...]) -> dict:
    """PATCH 字段清洗：显式 null 只允许写可空列。

    ``exclude_unset`` 会保留用户显式传的 ``null``，直接 setattr 到 NOT NULL 列
    就是 500（实测 ``PATCH /courses {title: null}``）。这里对必填列直接 422。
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

    title: str = Field(min_length=1, max_length=200)
    description: str = ""
    cover: str = ""
    status: str = Field(default=CourseStatus.DRAFT, pattern="^(draft|published|archived)$")


class CourseUpdate(BaseModel):
    """更新课程。"""

    title: Optional[str] = None
    description: Optional[str] = None
    cover: Optional[str] = None
    status: Optional[str] = Field(default=None, pattern="^(draft|published|archived)$")


class ChapterCreate(BaseModel):
    """创建章节。"""

    title: str = Field(min_length=1, max_length=200)
    description: str = ""
    order_index: Optional[int] = None


class ChapterUpdate(BaseModel):
    """更新章节。"""

    title: Optional[str] = None
    description: Optional[str] = None
    order_index: Optional[int] = None


class KnowledgePointCreate(BaseModel):
    """创建知识点。"""

    chapter_id: Optional[int] = None
    code: str = Field(min_length=1, max_length=64)
    parent_code: Optional[str] = None
    title: str = Field(min_length=1, max_length=200)
    objectives: list[str] = Field(default_factory=list)
    difficulty: str = Field(default="medium", pattern="^(easy|medium|hard)$")
    keywords: list[str] = Field(default_factory=list)
    content: str = ""
    order_index: int = 0


class KnowledgePointUpdate(BaseModel):
    """更新知识点（全部字段可选）。"""

    chapter_id: Optional[int] = None
    code: Optional[str] = None
    parent_code: Optional[str] = None
    title: Optional[str] = None
    objectives: Optional[list[str]] = None
    difficulty: Optional[str] = Field(default=None, pattern="^(easy|medium|hard)$")
    keywords: Optional[list[str]] = None
    content: Optional[str] = None
    order_index: Optional[int] = None


class BlockCreate(BaseModel):
    """创建内容块。"""

    chapter_id: Optional[int] = None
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
        "title": course.title,
        "description": course.description,
        "cover": course.cover,
        "status": course.status,
        "owner_id": course.owner_id,
        "created_at": course.created_at.isoformat() if course.created_at else None,
        "updated_at": course.updated_at.isoformat() if course.updated_at else None,
    }


def chapter_payload(chapter: Chapter) -> dict:
    """章节的对外结构。"""
    return {
        "id": chapter.id,
        "chapter_uuid": chapter.chapter_uuid,
        "title": chapter.title,
        "description": chapter.description,
        "order_index": chapter.order_index,
        "created_at": chapter.created_at.isoformat() if chapter.created_at else None,
    }


def point_payload(point: KnowledgePoint) -> dict:
    """知识点的对外结构（含目标、关键词与难度）。"""
    return {
        "id": point.id,
        "course_uuid": point.course_uuid,
        "chapter_id": point.chapter_id,
        "chapter": point.chapter,
        "code": point.code,
        "parent_code": point.parent_code,
        "title": point.title,
        "objectives": point.objectives or [],
        "difficulty": point.difficulty,
        "keywords": point.keywords or [],
        "content": point.content,
        "order_index": point.order_index,
        "created_at": point.created_at.isoformat() if point.created_at else None,
        "updated_at": point.updated_at.isoformat() if point.updated_at else None,
    }


def block_payload(block: ContentBlock) -> dict:
    """内容块的对外结构（payload 原样返回）。"""
    return {
        "id": block.id,
        "course_uuid": block.course_uuid,
        "chapter_id": block.chapter_id,
        "block_type": block.block_type,
        "title": block.title,
        "payload": block.payload or {},
        "order_index": block.order_index,
        "origin": block.origin,
        "visible": block.visible,
        "created_at": block.created_at.isoformat() if block.created_at else None,
    }


# ---------------------------------------------------------------------------
# 课程
# ---------------------------------------------------------------------------


@router.get("/courses", summary="课程列表")
def list_courses(
    status: Optional[str] = Query(default=None),
    mine: bool = Query(default=False, description="只看我创建的课程"),
    session: Session = Depends(get_session),
    user: Optional[User] = Depends(get_optional_user),
) -> dict:
    """学生看到已发布课程；教师/管理员额外看到草稿。"""
    statement = select(Course)
    if status:
        statement = statement.where(Course.status == status)
    if mine:
        if user is None:
            raise HTTPException(status_code=401, detail="请先登录")
        statement = statement.where(Course.owner_id == user.id)
    rows = list(session.exec(statement.order_by(Course.id.desc())).all())  # type: ignore[attr-defined]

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
    """新建课程，作者即当前用户。"""
    ensure_can_teach(user)
    course = Course(
        title=payload.title,
        description=payload.description,
        cover=payload.cover,
        status=payload.status,
        owner_id=user.id,
    )
    session.add(course)
    session.commit()
    session.refresh(course)
    return course_payload(course)


@router.get("/courses/{course_uuid}", summary="课程详情（含章节与知识点）")
def get_course(
    course_uuid: str,
    session: Session = Depends(get_session),
    user: Optional[User] = Depends(get_optional_user),
) -> dict:
    """一次性返回课程、章节、知识点与内容块，前端少发几个请求。"""
    course = get_course_or_404(session, course_uuid)
    if user is None:
        if course.status != CourseStatus.PUBLISHED:
            raise HTTPException(status_code=404, detail="课程不存在")
    else:
        ensure_can_view(user, course)

    chapters = list(
        session.exec(
            select(Chapter)
            .where(Chapter.course_id == course.id)
            .order_by(Chapter.order_index.asc(), Chapter.id.asc())
        ).all()
    )
    points = list(
        session.exec(
            select(KnowledgePoint)
            .where(KnowledgePoint.course_uuid == course_uuid)
            .order_by(KnowledgePoint.order_index.asc(), KnowledgePoint.code.asc())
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
    return {
        "course": course_payload(course),
        "chapters": [chapter_payload(row) for row in chapters],
        "knowledge_points": [point_payload(row) for row in points],
        "content_blocks": [block_payload(row) for row in blocks],
    }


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
    data = _update_fields(payload, ("title", "description", "cover", "status"))
    for field, value in data.items():
        setattr(course, field, value)
    course.updated_at = utcnow()
    session.add(course)
    session.commit()
    session.refresh(course)
    return course_payload(course)


@router.delete("/courses/{course_uuid}", summary="删除课程")
def delete_course(
    course_uuid: str,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """删除课程及其全部关联数据。

    早期版本只删 ``mm_course``，注释说"由外键级联清理"，但
    ``KnowledgePoint`` / ``ContentBlock`` / ``KnowledgeDocument`` /
    ``KnowledgeChunk`` / ``LearningResource`` / ``LearningPath`` /
    ``QuizAttempt`` / ``Asset3D`` 的 ``course_uuid`` 都是普通字符串列，
    没有外键，结果删除后留下大量孤儿数据（实测库中曾有 52 份孤儿文档、
    2116 个孤儿分块）。

    现在按依赖顺序显式删除，并在**同一个事务**内提交：
    作答 → 路径步骤 → 路径 → 题目 → 资源 → 分块 → 文档 → 3D 资产 →
    内容块 → 知识点 → 章节 → 课程。
    媒体文件不随课程删除：``MediaFile`` 没有课程外键，可能被其他课程/资产共享，
    由媒体管理接口按引用检查后清理。
    """
    from app.models import (
        Asset3D,
        ContentBlock,
        KnowledgeChunk,
        KnowledgeDocument,
        KnowledgePoint,
        LearningPath,
        LearningPathStep,
        LearningResource,
        QuizAttempt,
        QuizItem,
    )

    course = get_course_or_404(session, course_uuid)
    ensure_can_edit(user, course)
    uuid = course.course_uuid

    # 先收集需要删的 id 集合，避免逐个 ORM 删除带来的 N+1
    path_ids = [
        row.id
        for row in session.exec(
            select(LearningPath).where(LearningPath.course_uuid == uuid)
        ).all()
        if row.id is not None
    ]
    resource_ids = [
        row.id
        for row in session.exec(
            select(LearningResource).where(LearningResource.course_uuid == uuid)
        ).all()
        if row.id is not None
    ]

    if path_ids:
        for step in session.exec(
            select(LearningPathStep).where(LearningPathStep.path_id.in_(path_ids))  # type: ignore[attr-defined]
        ).all():
            session.delete(step)
    for row in session.exec(select(QuizAttempt).where(QuizAttempt.course_uuid == uuid)).all():
        session.delete(row)
    if resource_ids:
        for item in session.exec(
            select(QuizItem).where(QuizItem.resource_id.in_(resource_ids))  # type: ignore[attr-defined]
        ).all():
            session.delete(item)
    for row in session.exec(select(LearningPath).where(LearningPath.course_uuid == uuid)).all():
        session.delete(row)
    for row in session.exec(
        select(LearningResource).where(LearningResource.course_uuid == uuid)
    ).all():
        session.delete(row)
    for row in session.exec(
        select(KnowledgeChunk).where(KnowledgeChunk.course_uuid == uuid)
    ).all():
        session.delete(row)
    for row in session.exec(
        select(KnowledgeDocument).where(KnowledgeDocument.course_uuid == uuid)
    ).all():
        session.delete(row)
    for row in session.exec(select(Asset3D).where(Asset3D.course_uuid == uuid)).all():
        session.delete(row)
    for row in session.exec(select(ContentBlock).where(ContentBlock.course_uuid == uuid)).all():
        session.delete(row)
    for row in session.exec(
        select(KnowledgePoint).where(KnowledgePoint.course_uuid == uuid)
    ).all():
        session.delete(row)

    session.delete(course)
    session.commit()
    # 分块是批量删的，绕过了 indexing.delete_document 的缓存失效入口：
    # 不在这里清，删除后同一进程仍能检索到已删课程的内容。
    retrieval.invalidate_cache()
    vector_index.invalidate_cache()
    return {"deleted": uuid}


# ---------------------------------------------------------------------------
# 章节
# ---------------------------------------------------------------------------


@router.post("/courses/{course_uuid}/chapters", summary="创建章节")
def create_chapter(
    course_uuid: str,
    payload: ChapterCreate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """在课程下追加一章。``order_index`` 缺省时排到最后。"""
    course = get_course_or_404(session, course_uuid)
    ensure_can_edit(user, course)
    order = payload.order_index
    if order is None:
        existing = list(
            session.exec(select(Chapter).where(Chapter.course_id == course.id)).all()
        )
        order = max((row.order_index for row in existing), default=0) + 1
    chapter = Chapter(
        course_id=int(course.id),
        title=payload.title,
        description=payload.description,
        order_index=order,
    )
    session.add(chapter)
    session.commit()
    session.refresh(chapter)
    return chapter_payload(chapter)


@router.patch("/chapters/{chapter_id}", summary="更新章节")
def update_chapter(
    chapter_id: int,
    payload: ChapterUpdate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """更新章节标题/描述/顺序。"""
    chapter = session.get(Chapter, chapter_id)
    if chapter is None:
        raise HTTPException(status_code=404, detail="章节不存在")
    course = session.get(Course, chapter.course_id)
    if course is None:
        raise HTTPException(status_code=404, detail="课程不存在")
    ensure_can_edit(user, course)
    for field, value in _update_fields(payload, ("title", "description", "order_index")).items():
        setattr(chapter, field, value)
    if "title" in payload.model_fields_set:
        # KnowledgePoint.chapter 是章节标题的冗余副本（检索提示词直接用它），
        # 章节改名不同步就会长期返回旧章节名。
        for point in session.exec(
            select(KnowledgePoint).where(KnowledgePoint.chapter_id == chapter.id)
        ).all():
            point.chapter = chapter.title
    chapter.updated_at = utcnow()
    session.add(chapter)
    session.commit()
    session.refresh(chapter)
    return chapter_payload(chapter)


@router.delete("/chapters/{chapter_id}", summary="删除章节")
def delete_chapter(
    chapter_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """删除章节；章节下的知识点 chapter_id 置空（不删知识点）。"""
    chapter = session.get(Chapter, chapter_id)
    if chapter is None:
        raise HTTPException(status_code=404, detail="章节不存在")
    course = session.get(Course, chapter.course_id)
    if course is None:
        raise HTTPException(status_code=404, detail="课程不存在")
    ensure_can_edit(user, course)
    for point in session.exec(
        select(KnowledgePoint).where(KnowledgePoint.chapter_id == chapter.id)
    ).all():
        # 不依赖数据库 ON DELETE SET NULL：显式解除归属，同时清掉冗余的章节标题。
        point.chapter_id = None
        point.chapter = ""
    session.delete(chapter)
    session.commit()
    return {"deleted": chapter_id}


# ---------------------------------------------------------------------------
# 知识点
# ---------------------------------------------------------------------------


@router.get("/courses/{course_uuid}/knowledge-points", summary="知识点列表（含树）")
def list_points(
    course_uuid: str,
    session: Session = Depends(get_session),
    user: Optional[User] = Depends(get_optional_user),
) -> dict:
    """返回扁平列表与按 ``parent_code`` 组装的树。"""
    course = get_course_or_404(session, course_uuid)
    if user is None:
        if course.status != CourseStatus.PUBLISHED:
            raise HTTPException(status_code=404, detail="课程不存在")
    else:
        ensure_can_view(user, course)

    points = list(
        session.exec(
            select(KnowledgePoint)
            .where(KnowledgePoint.course_uuid == course_uuid)
            .order_by(KnowledgePoint.order_index.asc(), KnowledgePoint.code.asc())
        ).all()
    )
    nodes = {point.code: {**point_payload(point), "children": []} for point in points if point.code}
    tree: list[dict] = []
    for point in points:
        node = nodes.get(point.code)
        if node is None:
            continue
        parent = nodes.get(point.parent_code or "")
        if parent is not None and point.parent_code != point.code:
            parent["children"].append(node)
        else:
            tree.append(node)
    return {"count": len(points), "points": [point_payload(row) for row in points], "tree": tree}


@router.post("/courses/{course_uuid}/knowledge-points", summary="创建知识点")
def create_point(
    course_uuid: str,
    payload: KnowledgePointCreate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """创建知识点；同一课程内 ``code`` 唯一，父节点必须已存在。"""
    course = get_course_or_404(session, course_uuid)
    ensure_can_edit(user, course)

    duplicate = session.exec(
        select(KnowledgePoint).where(
            KnowledgePoint.course_uuid == course_uuid, KnowledgePoint.code == payload.code
        )
    ).first()
    if duplicate is not None:
        raise HTTPException(status_code=409, detail=f"知识点编码 {payload.code} 已存在")

    chapter_title = ""
    if payload.chapter_id is not None:
        chapter = session.get(Chapter, payload.chapter_id)
        if chapter is None or chapter.course_id != course.id:
            raise HTTPException(status_code=422, detail="章节不存在或不属于该课程")
        chapter_title = chapter.title

    if payload.parent_code:
        parent = session.exec(
            select(KnowledgePoint).where(
                KnowledgePoint.course_uuid == course_uuid,
                KnowledgePoint.code == payload.parent_code,
            )
        ).first()
        if parent is None:
            raise HTTPException(status_code=422, detail="父知识点不存在")

    point = KnowledgePoint(
        course_uuid=course_uuid,
        chapter_id=payload.chapter_id,
        chapter=chapter_title,
        code=payload.code,
        parent_code=payload.parent_code,
        title=payload.title,
        objectives=payload.objectives,
        difficulty=payload.difficulty,
        keywords=payload.keywords,
        content=payload.content,
        order_index=payload.order_index,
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
    point = session.get(KnowledgePoint, point_id)
    if point is None:
        raise HTTPException(status_code=404, detail="知识点不存在")
    course = get_course_or_404(session, point.course_uuid)
    ensure_can_edit(user, course)

    data = _update_fields(
        payload,
        ("code", "title", "objectives", "difficulty", "keywords", "content", "order_index"),
    )
    if "chapter_id" in data:
        if data["chapter_id"] is None:
            # 知识点移出章节时同步清空冗余标题；否则检索/资源提示词会读到旧章节名。
            data["chapter"] = ""
        else:
            chapter = session.get(Chapter, data["chapter_id"])
            if chapter is None or chapter.course_id != course.id:
                raise HTTPException(status_code=422, detail="章节不存在或不属于该课程")
            data["chapter"] = chapter.title
    if "parent_code" in data and data["parent_code"]:
        parent_code = str(data["parent_code"]).strip()
        if parent_code == (data.get("code") or point.code):
            raise HTTPException(status_code=422, detail="知识点不能把自己设为父节点")
        parent = session.exec(
            select(KnowledgePoint).where(
                KnowledgePoint.course_uuid == point.course_uuid,
                KnowledgePoint.code == parent_code,
            )
        ).first()
        if parent is None:
            raise HTTPException(status_code=422, detail="父知识点不存在")
        # 沿父链向上走：如果走回当前知识点，说明这次修改会形成环。
        seen = {parent_code}
        cursor = parent
        while cursor.parent_code:
            if cursor.parent_code == (data.get("code") or point.code):
                raise HTTPException(status_code=422, detail="知识点父子关系不能形成环")
            if cursor.parent_code in seen:
                raise HTTPException(status_code=422, detail="现有父链已经存在环")
            seen.add(cursor.parent_code)
            cursor = session.exec(
                select(KnowledgePoint).where(
                    KnowledgePoint.course_uuid == point.course_uuid,
                    KnowledgePoint.code == cursor.parent_code,
                )
            ).first()
            if cursor is None:
                break
        data["parent_code"] = parent_code
    elif "parent_code" in data:
        data["parent_code"] = None

    if "code" in data and data["code"] != point.code:
        duplicate = session.exec(
            select(KnowledgePoint).where(
                KnowledgePoint.course_uuid == point.course_uuid,
                KnowledgePoint.code == data["code"],
            )
        ).first()
        if duplicate is not None:
            raise HTTPException(status_code=409, detail="知识点编码已存在")
        old_code = point.code
        for child in session.exec(
            select(KnowledgePoint).where(
                KnowledgePoint.course_uuid == point.course_uuid,
                KnowledgePoint.parent_code == old_code,
            )
        ).all():
            child.parent_code = data["code"]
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
    return point_payload(point)


@router.delete("/knowledge-points/{point_id}", summary="删除知识点")
def delete_point(
    point_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """删除知识点；掌握度级联删除，其它引用置空。"""
    point = session.get(KnowledgePoint, point_id)
    if point is None:
        raise HTTPException(status_code=404, detail="知识点不存在")
    course = get_course_or_404(session, point.course_uuid)
    ensure_can_edit(user, course)
    session.delete(point)
    session.commit()
    return {"deleted": point_id}


# ---------------------------------------------------------------------------
# 内容块
# ---------------------------------------------------------------------------


@router.get("/courses/{course_uuid}/blocks", summary="内容块列表")
def list_blocks(
    course_uuid: str,
    chapter_id: Optional[int] = Query(default=None),
    session: Session = Depends(get_session),
    user: Optional[User] = Depends(get_optional_user),
) -> dict:
    """按课程（可选章节）列出内容块。"""
    course = get_course_or_404(session, course_uuid)
    if user is None:
        if course.status != CourseStatus.PUBLISHED:
            raise HTTPException(status_code=404, detail="课程不存在")
    else:
        ensure_can_view(user, course)
    statement = select(ContentBlock).where(ContentBlock.course_uuid == course_uuid)
    if chapter_id is not None:
        statement = statement.where(ContentBlock.chapter_id == chapter_id)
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
    """在课程下创建内容块（章节可选）。"""
    course = get_course_or_404(session, course_uuid)
    ensure_can_edit(user, course)
    # 章节必须属于本课程：否则 A 课程的内容块会挂到 B 课程的章节上，
    # 详情页只能显示"未归章"，删除 B 课程时该块还会被级联删掉。
    if payload.chapter_id is not None:
        chapter = session.get(Chapter, payload.chapter_id)
        if chapter is None or chapter.course_id != course.id:
            raise HTTPException(status_code=422, detail="章节不存在或不属于该课程")
    order = payload.order_index
    if order is None:
        existing = list(
            session.exec(
                select(ContentBlock).where(ContentBlock.course_uuid == course_uuid)
            ).all()
        )
        order = max((row.order_index for row in existing), default=0) + 1
    block = ContentBlock(
        course_uuid=course_uuid,
        chapter_id=payload.chapter_id,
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

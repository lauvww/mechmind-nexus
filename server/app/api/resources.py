"""机理智枢：学习资源接口（生成 / 流式生成 / 列表 / 教师审核）。

- ``POST /resources/generate``：同步生成一份资源；
- ``POST /resources/generate/stream``：SSE 推送执行轨迹与最终结果；
- ``GET /resources``：按课程/类型/状态筛选；
- ``POST /resources/{id}/review``：教师审核 approve/reject。

生成接口不接收任何密钥字段；LLM 凭据只在服务端解析。
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.core.deps import (
    ensure_can_edit,
    ensure_can_view,
    get_course_or_404,
    get_kp_or_404,
)
from app.core.security import get_current_user, get_optional_user
from app.core.sse import SSE_HEADERS, sse_stream
from app.db import get_session
from app.models import LearningPathStep, LearningResource, User, UserRole
from app.models.resources import RESOURCE_TYPES
from app.models.user import utcnow
from app.services.agents import resource as resource_agent

logger = logging.getLogger(__name__)

router = APIRouter()


class ResourceGenerateRequest(BaseModel):
    """资源生成请求。"""

    course_uuid: str = Field(min_length=1)
    kp_id: int
    resource_type: str = Field(description="doc|mindmap|quiz|reading|animation")
    profile_hint: str = Field(default="", max_length=2000)


class ResourceReviewRequest(BaseModel):
    """教师审核请求。"""

    decision: str = Field(pattern="^(approve|reject)$")
    note: str = Field(default="", max_length=2000)


def _strip_answers(content: Optional[dict]) -> Optional[dict]:
    """把测验内容里的参考答案与解析抹掉（学生视角）。

    ``/resources/{id}/quiz-items`` 早就对学生置空了 answer/explanation，
    但资源详情与列表直接返回 ``content``，把标准答案一起下发了——
    学生打开详情页就能看到答案，测验与掌握度数据全部失效。
    """
    if not isinstance(content, dict):
        return content
    questions = content.get("questions")
    if not isinstance(questions, list):
        return content
    cleaned = []
    for item in questions:
        if isinstance(item, dict):
            copy = dict(item)
            copy["answer"] = None
            copy["explanation"] = None
            cleaned.append(copy)
        else:
            cleaned.append(item)
    return {**content, "questions": cleaned}


def payload(resource: LearningResource, *, viewer: Optional[User] = None) -> dict:
    """资源的对外结构。

    ``viewer`` 为学生时剥离测验答案；教师/管理员保留（审核需要）。
    """
    content = resource.content
    if viewer is not None and viewer.role == UserRole.STUDENT:
        content = _strip_answers(content)
    return {
        "id": resource.id,
        "course_uuid": resource.course_uuid,
        "kp_id": resource.kp_id,
        "owner_user_id": resource.owner_user_id,
        "resource_type": resource.resource_type,
        "title": resource.title,
        "content": content,
        "citations": resource.citations,
        "status": resource.status,
        "degraded": resource.degraded,
        "validation_error": resource.validation_error,
        "reviewed_by": resource.reviewed_by,
        "review_note": resource.review_note,
        "reviewed_at": resource.reviewed_at.isoformat() if resource.reviewed_at else None,
        "agent_run_id": resource.agent_run_id,
        "created_at": resource.created_at.isoformat() if resource.created_at else None,
    }


def _check_type(resource_type: str) -> None:
    """校验 resource_type 属于五类之一，否则 422。"""
    if resource_type not in RESOURCE_TYPES:
        raise HTTPException(
            status_code=422,
            detail=f"resource_type 必须是 {', '.join(RESOURCE_TYPES)} 之一",
        )


@router.post("/resources/generate", summary="生成学习资源（同步）")
def generate_resource(
    body: ResourceGenerateRequest,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """生成一份资源。

    无 LLM 时返回 ``degraded=true``，内容由知识库原文汇编；
    知识库无依据时返回 ``refused=true``，不落库、不编造。
    """
    _check_type(body.resource_type)
    course = get_course_or_404(session, body.course_uuid)
    ensure_can_edit(user, course)
    # 早期版本不校验 kp 归属：传别的课程的 kp_id 会在 agent 里抛 ValueError，
    # 最终以 500 + traceback 返回。这里提前拦成 422。
    get_kp_or_404(session, body.kp_id, body.course_uuid)
    return resource_agent.run_resource_generation(
        session,
        user_id=int(user.id),
        course_uuid=course.course_uuid,
        kp_id=body.kp_id,
        resource_type=body.resource_type,
        profile_hint=body.profile_hint,
    )


@router.post("/resources/generate/stream", summary="生成学习资源（SSE 轨迹）")
def generate_resource_stream(
    body: ResourceGenerateRequest,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> StreamingResponse:
    """SSE 版本：``trace`` 事件实时推送，最后给 ``result`` 与 ``done``。"""
    _check_type(body.resource_type)
    course = get_course_or_404(session, body.course_uuid)
    ensure_can_edit(user, course)
    get_kp_or_404(session, body.kp_id, body.course_uuid)

    from app.api.sse_jobs import resource_events, run_sync_agent_stream

    events = run_sync_agent_stream(
        resource_agent.run_resource_generation,
        session,
        user_id=int(user.id),
        course_uuid=course.course_uuid,
        kp_id=body.kp_id,
        resource_type=body.resource_type,
        profile_hint=body.profile_hint,
        finalize=resource_events,
    )
    return StreamingResponse(
        sse_stream(events), media_type="text/event-stream", headers=SSE_HEADERS
    )


@router.get("/resources", summary="列出学习资源")
def list_resources(
    course_uuid: str = Query(...),
    resource_type: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    kp_id: Optional[int] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    session: Session = Depends(get_session),
    user: Optional[User] = Depends(get_optional_user),
) -> dict:
    """按课程筛选资源，支持类型、状态与知识点过滤。"""
    course = get_course_or_404(session, course_uuid)
    if user is None:
        raise HTTPException(status_code=401, detail="请先登录")
    ensure_can_view(user, course)

    statement = select(LearningResource).where(
        LearningResource.course_uuid == course.course_uuid
    )
    if resource_type:
        statement = statement.where(LearningResource.resource_type == resource_type)
    if status:
        statement = statement.where(LearningResource.status == status)
    if kp_id is not None:
        statement = statement.where(LearningResource.kp_id == kp_id)

    # 学生只能看到审核通过的资源；过滤必须下推到 SQL——
    # 先 LIMIT 再过滤会让大量草稿把已审核资源挤出结果（实测 60 条草稿把 1 条 approved 挤成 0）。
    if user.role == UserRole.STUDENT:
        statement = statement.where(LearningResource.status == "approved")
    rows = list(
        session.exec(statement.order_by(LearningResource.id.desc()).limit(limit)).all()  # type: ignore[attr-defined]
    )
    return {"count": len(rows), "resources": [payload(row, viewer=user) for row in rows]}


@router.get("/resources/{resource_id}", summary="资源详情")
def get_resource(
    resource_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """读取单份资源（含完整内容与引用）。"""
    row = session.get(LearningResource, resource_id)
    if row is None:
        raise HTTPException(status_code=404, detail="资源不存在")
    course = get_course_or_404(session, row.course_uuid)
    ensure_can_view(user, course)
    if user.role == UserRole.STUDENT and row.status != "approved":
        raise HTTPException(status_code=403, detail="该资源尚未通过审核")
    return payload(row, viewer=user)


@router.get("/resources/{resource_id}/quiz-items", summary="测验题目（含题库 id）")
def list_quiz_items(
    resource_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """返回该测验的题目与题库 id。

    前端渲染用 ``content.questions`` 即可，但**提交作答必须带题库 id**，
    否则无法把答案对到具体题目上；这个接口就是那个 id 的唯一来源。
    学生只能看到已审核通过的测验。
    """
    from app.models import QuizItem

    row = session.get(LearningResource, resource_id)
    if row is None:
        raise HTTPException(status_code=404, detail="资源不存在")
    if row.resource_type != "quiz":
        raise HTTPException(status_code=422, detail="该资源不是测验")
    course = get_course_or_404(session, row.course_uuid)
    ensure_can_view(user, course)
    if user.role == UserRole.STUDENT and row.status != "approved":
        raise HTTPException(status_code=403, detail="该测验尚未通过审核")

    items = list(
        session.exec(
            select(QuizItem)
            .where(QuizItem.resource_id == resource_id)
            .order_by(QuizItem.id.asc())  # type: ignore[attr-defined]
        ).all()
    )
    return {
        "resource_id": resource_id,
        "count": len(items),
        "items": [
            {
                "id": item.id,
                "kp_id": item.kp_id,
                "question_type": item.question_type,
                "stem": item.stem,
                "options": item.options or [],
                "difficulty": item.difficulty,
                # 答案与解析不下发给学生（防止作弊），教师/管理员可以看到
                "answer": item.answer if user.role != UserRole.STUDENT else None,
                "explanation": item.explanation if user.role != UserRole.STUDENT else None,
            }
            for item in items
        ],
    }


@router.post("/resources/{resource_id}/review", summary="教师审核资源")
def review_resource(
    resource_id: int,
    body: ResourceReviewRequest,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """审核资源：approve 后可用于路径与发布，reject 保留记录与原因。"""
    row = session.get(LearningResource, resource_id)
    if row is None:
        raise HTTPException(status_code=404, detail="资源不存在")
    course = get_course_or_404(session, row.course_uuid)
    ensure_can_edit(user, course)

    if body.decision == "approve":
        if row.validation_error:
            raise HTTPException(
                status_code=409,
                detail=f"该资源未通过结构校验，不能直接通过审核：{row.validation_error}",
            )
        if not row.citations:
            raise HTTPException(status_code=409, detail="该资源缺少引用，不能通过审核")
        row.status = "approved"
    else:
        if not body.note.strip():
            raise HTTPException(status_code=422, detail="驳回时必须填写审核意见")
        row.status = "rejected"
    row.reviewed_by = user.id
    row.review_note = body.note
    row.reviewed_at = utcnow()
    row.updated_at = utcnow()
    session.add(row)
    session.commit()
    session.refresh(row)

    # 审核通过后，把同知识点的路径步骤绑定到该资源（便于前端跳转）
    if row.status == "approved" and row.kp_id is not None:
        steps = list(
            session.exec(
                select(LearningPathStep).where(
                    LearningPathStep.kp_id == row.kp_id,
                    LearningPathStep.resource_id.is_(None),  # type: ignore[attr-defined]
                )
            ).all()
        )
        for step in steps:
            step.resource_id = row.id
            session.add(step)
        if steps:
            session.commit()

    return payload(row, viewer=user)


@router.delete("/resources/{resource_id}", summary="删除资源")
def delete_resource(
    resource_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """删除资源（题目与作答由外键级联/置空处理）。"""
    row = session.get(LearningResource, resource_id)
    if row is None:
        raise HTTPException(status_code=404, detail="资源不存在")
    course = get_course_or_404(session, row.course_uuid)
    ensure_can_edit(user, course)
    session.delete(row)
    session.commit()
    return {"deleted": resource_id}


__all__ = ["router"]

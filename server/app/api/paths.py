"""机理智枢：学习路径接口。

- ``POST /paths/generate``：按画像 + 掌握度生成路径
- ``GET /paths/current``：当前用户的 active 路径
- ``POST /paths/steps/{id}/complete``：完成某一步
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.core.deps import ensure_can_view, get_course_or_404
from app.core.security import get_current_user
from app.core.time import iso_utc
from app.db import get_session
from app.models import Course, KnowledgePoint, LearningPath, LearningPathStep, User
from app.models.course import PointStatus
from app.models.user import utcnow
from app.services.agents import path as path_agent
from app.services.agents.progress import mark_completed_by_path_step

router = APIRouter()


class PathGenerateRequest(BaseModel):
    """路径生成请求。"""

    course_uuid: str = Field(min_length=1)
    goal: str = Field(default="", max_length=500)


@router.post("/paths/generate", summary="生成个性化学习路径")
def generate_path(
    body: PathGenerateRequest,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """生成路径并归档同课程的旧路径。

    学生会为自己的画像生成路径；教师/管理员也可以为自己的账号生成（用于预览）。
    LLM 不可用时返回规则规划的路径（``degraded=true``），同样落库可用。
    """
    course = get_course_or_404(session, body.course_uuid)
    ensure_can_view(user, course)
    try:
        return path_agent.run_path_generation(
            session,
            user_id=int(user.id),
            course_uuid=course.course_uuid,
            goal=body.goal,
        )
    except path_agent.PathGenerationConflict:
        # 并发请求正在为同一用户/课程生成路径；重试一次仍冲突就明确让客户端稍后重试。
        raise HTTPException(status_code=409, detail="路径正在生成，请稍后重试") from None


@router.get("/paths/current", summary="当前学习路径")
def current_path(
    course_uuid: Optional[str] = Query(default=None),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """返回最新一条路径（含已完成的）。

    早期只查 ``status="active"``：学生点完最后一步，路径变 completed，
    页面立刻变成"还没有学习路径"，看不到 100% 完成的状态。
    """
    statement = select(LearningPath).where(LearningPath.user_id == user.id)
    if course_uuid:
        statement = statement.where(LearningPath.course_uuid == course_uuid)
    path = session.exec(statement.order_by(LearningPath.id.desc()).limit(1)).first()  # type: ignore[attr-defined]
    if path is None:
        return {"exists": False, "path": None}
    return {"exists": True, "path": path_agent.load_path_payload(session, path)}


@router.get("/paths", summary="历史路径列表")
def list_paths(
    course_uuid: Optional[str] = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """返回当前用户的历史路径（含已归档）。"""
    statement = select(LearningPath).where(LearningPath.user_id == user.id)
    if course_uuid:
        statement = statement.where(LearningPath.course_uuid == course_uuid)
    rows = list(
        session.exec(statement.order_by(LearningPath.id.desc()).limit(limit)).all()  # type: ignore[attr-defined]
    )
    return {
        "count": len(rows),
        "paths": [path_agent.load_path_payload(session, row) for row in rows],
    }


@router.post("/paths/steps/{step_id}/complete", summary="完成路径步骤")
def complete_step(
    step_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """把某一步标记为完成；仅允许路径所属用户操作，且路径必须是 active。"""
    step = session.get(LearningPathStep, step_id)
    if step is None:
        raise HTTPException(status_code=404, detail="路径步骤不存在")
    path = session.get(LearningPath, step.path_id)
    if path is None or path.user_id != user.id:
        raise HTTPException(status_code=403, detail="只能操作自己的学习路径")
    # 归档/已完成的路径是历史记录：不能再被“完成”复活，也不能借此写章节完成态。
    if path.status != "active":
        raise HTTPException(status_code=409, detail="该学习路径已结束，不能继续完成步骤")

    # 章节进度是学习态写的唯一入口：路径步骤完成前先校验课程可见性与章节发布态，
    # 课程转草稿或章节下架后不能继续借路径步骤写章节完成态。
    point = session.get(KnowledgePoint, step.kp_id)
    course = session.get(Course, point.course_id) if point is not None else None
    if point is None or course is None:
        raise HTTPException(status_code=404, detail="路径步骤对应的章节不存在")
    if point.status != PointStatus.PUBLISHED:
        raise HTTPException(status_code=404, detail="路径步骤对应的章节已下架")
    ensure_can_view(user, course)

    # 重复完成是幂等的：不覆盖首次完成时间，也不重复写章节进度。
    if step.status == "completed":
        pending_count = len(
            [
                row
                for row in session.exec(
                    select(LearningPathStep).where(LearningPathStep.path_id == path.id)
                ).all()
                if row.status != "completed"
            ]
        )
        return {
            "step_id": step.id,
            "status": step.status,
            "completed_at": iso_utc(step.completed_at),
            "path_status": path.status,
            "pending_steps": pending_count,
        }

    step.status = "completed"
    step.completed_at = utcnow()
    session.add(step)

    # 所有步骤完成 → 路径标记完成
    pending = [
        row
        for row in session.exec(
            select(LearningPathStep).where(LearningPathStep.path_id == path.id)
        ).all()
        if row.status != "completed" and row.id != step.id
    ]
    if not pending:
        path.status = "completed"
        path.updated_at = utcnow()
        session.add(path)

    # 章节进度与路径步骤同一个事务提交，避免“步骤完成、章节没标记”。
    mark_completed_by_path_step(
        session, user_id=path.user_id, point_id=step.kp_id, commit=False
    )
    session.commit()
    session.refresh(step)
    return {
        "step_id": step.id,
        "status": step.status,
        "completed_at": iso_utc(step.completed_at),
        "path_status": path.status,
        "pending_steps": len(pending),
    }


__all__ = ["router"]

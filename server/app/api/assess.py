"""机理智枢：作业批改与掌握度接口。

- ``POST /assess/attempts``：提交作答 → 批改 → 更新掌握度 → 返回薄弱点
- ``GET /assess/mastery``：查询掌握度总览
- ``GET /assess/attempts``：历史作答

校验要点：所有提交的题必须属于指定资源（或至少存在），防止跨课程提交
套取批改结果；资源必须属于该课程。
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.core.deps import can_edit, ensure_can_view, get_course_or_404
from app.core.security import get_current_user
from app.core.time import iso_utc
from app.db import get_session
from app.models import CourseOffering, LearningResource, QuizAttempt, QuizItem, User, UserRole
from app.services.agents import assess as assess_agent

logger = logging.getLogger(__name__)

router = APIRouter()


class AnswerItem(BaseModel):
    """单题作答。"""

    quiz_item_id: int
    answer: str = Field(default="", max_length=4000)


class AttemptRequest(BaseModel):
    """提交一次作答；``task_id`` 可选，用于关联教学班的测验任务。"""

    course_uuid: str = Field(min_length=1)
    resource_id: Optional[int] = None
    task_id: Optional[int] = None
    answers: list[AnswerItem] = Field(min_length=1)


@router.post("/assess/attempts", summary="提交作答并批改")
def submit_attempt(
    body: AttemptRequest,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """批改作答，更新掌握度（EMA），返回逐题结果与薄弱知识点。"""
    course = get_course_or_404(session, body.course_uuid)
    ensure_can_view(user, course)

    if body.task_id is not None:
        # 教学班测验任务：复用同一批改流程，但由任务服务校验成员/时间/次数，
        # 并将实际 QuizAttempt 通过提交记录关联到教学任务。
        from app.services.teaching.task import get_task_or_404, submit_quiz_task

        task = get_task_or_404(session, body.task_id)
        offering = session.get(CourseOffering, task.offering_id)
        if offering is None or offering.course_id != course.id:
            raise HTTPException(status_code=422, detail="教学任务不属于该课程")
        return submit_quiz_task(
            session,
            user,
            task,
            answers=[answer.model_dump() for answer in body.answers],
        )

    if body.resource_id is not None:
        resource = session.get(LearningResource, body.resource_id)
        if resource is None:
            raise HTTPException(status_code=404, detail="资源不存在")
        if resource.course_uuid != course.course_uuid:
            raise HTTPException(status_code=422, detail="资源不属于该课程")
        if resource.resource_type != "quiz":
            raise HTTPException(status_code=422, detail="只有测验资源可以提交作答")
        # 与资源详情/取题接口一致：学生不能提交尚未审核的测验
        if user.role == UserRole.STUDENT and resource.status != "approved":
            raise HTTPException(status_code=403, detail="该测验尚未通过审核")

    # 题目归属校验：所有提交的题都必须属于本资源（若指定）且存在
    item_ids = [answer.quiz_item_id for answer in body.answers]
    if len(item_ids) != len(set(item_ids)):
        # 同一题重复提交会被重复计分：1 道题重复 3 次就能把 1/3 刷成 3/3
        raise HTTPException(status_code=422, detail="同一题不能在一次提交里重复作答")
    statement = select(QuizItem).where(QuizItem.id.in_(item_ids))  # type: ignore[attr-defined]
    if body.resource_id is not None:
        statement = statement.where(QuizItem.resource_id == body.resource_id)
    else:
        # 未指定资源时，也只允许本课程内可用的测验资源下的题目：
        # 学生只能作答已审核测验，不能借课程级提交读取其它课程/草稿题库的标准答案。
        quiz_stmt = select(LearningResource.id).where(
            LearningResource.course_uuid == course.course_uuid,
            LearningResource.resource_type == "quiz",
        )
        if user.role == UserRole.STUDENT:
            quiz_stmt = quiz_stmt.where(LearningResource.status == "approved")
        allowed_quiz_ids = [int(row) for row in session.exec(quiz_stmt).all() if row is not None]
        if allowed_quiz_ids:
            statement = statement.where(QuizItem.resource_id.in_(allowed_quiz_ids))  # type: ignore[attr-defined]
        else:
            statement = statement.where(QuizItem.id == -1)
    found = list(session.exec(statement).all())
    found_ids = {int(item.id) for item in found if item.id is not None}
    missing = sorted(set(item_ids) - found_ids)
    if missing:
        raise HTTPException(status_code=422, detail=f"以下题目不存在或不属于本资源：{missing}")

    return assess_agent.run_assessment(
        session,
        user_id=int(user.id),
        course_uuid=course.course_uuid,
        resource_id=body.resource_id,
        answers=[answer.model_dump() for answer in body.answers],
        # 学生只能批改已审核测验；教师/管理员预览草稿时保留原有能力。
        allow_unapproved=user.role != UserRole.STUDENT,
    )


@router.get("/assess/mastery", summary="掌握度总览")
def get_mastery(
    course_uuid: Optional[str] = Query(default=None),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """返回当前用户知识点的掌握度与薄弱点列表（可按课程过滤）。"""
    records = assess_agent.list_mastery(
        session, user_id=int(user.id), course_uuid=course_uuid
    )
    return {
        "count": len(records),
        "mastery": records,
        "weak_knowledge_points": [row for row in records if row["weak"]],
    }


@router.get("/assess/attempts", summary="历史作答记录")
def list_attempts(
    course_uuid: Optional[str] = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """返回当前用户的历史作答（按时间倒序）。"""
    statement = select(QuizAttempt).where(QuizAttempt.user_id == user.id)
    if course_uuid:
        statement = statement.where(QuizAttempt.course_uuid == course_uuid)
    rows = list(
        session.exec(statement.order_by(QuizAttempt.id.desc()).limit(limit)).all()  # type: ignore[attr-defined]
    )
    return {
        "count": len(rows),
        "attempts": [
            {
                "id": row.id,
                "resource_id": row.resource_id,
                "course_uuid": row.course_uuid,
                "score": row.score,
                "total": row.total,
                "correct": row.correct,
                "weak_kp_ids": row.weak_kp_ids,
                "degraded": row.degraded,
                "created_at": iso_utc(row.created_at),
            }
            for row in rows
        ],
    }


@router.get("/assess/attempts/{attempt_id}", summary="作答详情（逐题结果）")
def get_attempt(
    attempt_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """返回一次作答的逐题批改结果；学生只能看自己的。"""
    row = session.get(QuizAttempt, attempt_id)
    if row is None:
        raise HTTPException(status_code=404, detail="作答记录不存在")
    if row.user_id != user.id:
        # 本人 / 管理员 / 该课程负责人可读；普通教师不能凭 attempt id 读别人的课程。
        if user.role != UserRole.ADMIN:
            course = get_course_or_404(session, row.course_uuid)
            if not can_edit(user, course):
                raise HTTPException(status_code=403, detail="无权查看他人的作答")
    details = list(row.details or [])
    item_ids = [int(item.get("quiz_item_id")) for item in details if item.get("quiz_item_id") is not None]
    if item_ids:
        items = session.exec(select(QuizItem).where(QuizItem.id.in_(item_ids))).all()
        stem_map = {int(item.id): item.stem for item in items if item.id is not None}
        details = [
            {**item, "stem": stem_map.get(int(item.get("quiz_item_id") or 0), "")}
            for item in details
        ]
    return {
        "id": row.id,
        "resource_id": row.resource_id,
        "course_uuid": row.course_uuid,
        "score": row.score,
        "total": row.total,
        "correct": row.correct,
        "details": details,
        "weak_kp_ids": row.weak_kp_ids,
        "degraded": row.degraded,
        "created_at": iso_utc(row.created_at),
    }


__all__ = ["router"]

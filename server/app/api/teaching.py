"""教学任务、作业提交批改、学生任务中心与班级学习分析接口。"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlmodel import Session

from app.core.security import get_current_user
from app.db import get_session
from app.models import User, UserRole
from app.services.teaching import analytics as analytics_service
from app.services.teaching import offering as offering_service
from app.services.teaching import submission as submission_service
from app.services.teaching import task as task_service
from app.services.teaching.offering import (
    get_offering_or_404,
    require_offering_teacher,
)
from app.services.teaching.task import get_task_or_404

router = APIRouter()


def _authorized_task(session: Session, user: User, task_id: int):
    task = get_task_or_404(session, task_id)
    offering = get_offering_or_404(session, task.offering_id)
    require_offering_teacher(session, user, offering)
    return task, offering


def _authorized_submission(session: Session, user: User, submission_id: int):
    submission = submission_service.get_submission_or_404(session, submission_id)
    task = get_task_or_404(session, submission.task_id)
    offering = get_offering_or_404(session, task.offering_id)
    require_offering_teacher(session, user, offering)
    return submission, task, offering


# ---------------------------------------------------------------------------
# 请求体
# ---------------------------------------------------------------------------


class TaskQuestionInput(BaseModel):
    quiz_item_id: int = Field(ge=1)
    points: float = Field(default=1.0, gt=0)
    order_index: Optional[int] = Field(default=None, ge=1)


class TaskCreate(BaseModel):
    task_type: str = Field(pattern="^(chapter|quiz|assignment|experiment)$")
    title: str = Field(min_length=1, max_length=300)
    description: str = Field(default="", max_length=20000)
    knowledge_point_id: Optional[int] = Field(default=None, ge=1)
    experiment_id: Optional[int] = Field(default=None, ge=1)
    start_at: Optional[datetime] = None
    due_at: Optional[datetime] = None
    max_attempts: int = Field(default=1, ge=0, le=1000)
    total_points: Optional[float] = Field(default=None, gt=0)
    rubric_json: Optional[list] = None
    allow_resubmission: bool = False
    questions: Optional[list[TaskQuestionInput]] = None


class TaskUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    knowledge_point_id: Optional[int] = None
    experiment_id: Optional[int] = None
    start_at: Optional[datetime] = None
    due_at: Optional[datetime] = None
    max_attempts: Optional[int] = Field(default=None, ge=0, le=1000)
    total_points: Optional[float] = Field(default=None, gt=0)
    rubric_json: Optional[list] = None
    allow_resubmission: Optional[bool] = None
    questions: Optional[list[TaskQuestionInput]] = None


class AssignmentSubmissionCreate(BaseModel):
    answer_text: str = Field(default="", max_length=20000)
    attachment_refs: list[str] = Field(default_factory=list)


class GradeRequest(BaseModel):
    teacher_score_ratio: float = Field(ge=0.0, le=1.0)
    teacher_feedback: str = Field(default="", max_length=5000)
    rubric_results: Optional[list[dict]] = None


# ---------------------------------------------------------------------------
# 教师端：教学任务
# ---------------------------------------------------------------------------


@router.post("/offerings/{offering_id}/tasks", summary="创建教学任务（草稿）")
def create_task_api(
    offering_id: int,
    payload: TaskCreate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    offering = get_offering_or_404(session, offering_id)
    require_offering_teacher(session, user, offering)
    questions = (
        [row.model_dump() for row in payload.questions]
        if payload.questions is not None
        else None
    )
    task = task_service.create_task(
        session,
        offering,
        user,
        task_type=payload.task_type,
        title=payload.title,
        description=payload.description,
        knowledge_point_id=payload.knowledge_point_id,
        experiment_id=payload.experiment_id,
        start_at=payload.start_at,
        due_at=payload.due_at,
        max_attempts=payload.max_attempts,
        total_points=payload.total_points,
        rubric_json=payload.rubric_json,
        allow_resubmission=payload.allow_resubmission,
        questions=questions,
    )
    return task_service.task_payload(
        session, task, include_questions=True, include_answer=True
    )


@router.get("/offerings/{offering_id}/tasks", summary="教学班任务列表（教师）")
def list_offering_tasks_api(
    offering_id: int,
    task_type: Optional[str] = Query(default=None, pattern="^(chapter|quiz|assignment|experiment)$"),
    status: Optional[str] = Query(default=None, pattern="^(draft|published|closed|archived)$"),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    offering = get_offering_or_404(session, offering_id)
    require_offering_teacher(session, user, offering)
    rows = task_service.list_offering_tasks(
        session, offering_id, task_type=task_type, status=status
    )
    return {"count": len(rows), "tasks": rows}


@router.get("/teaching/tasks/{task_id}", summary="教学任务详情（教师）")
def get_task_api(
    task_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    task, _offering = _authorized_task(session, user, task_id)
    return task_service.task_payload(
        session, task, include_questions=True, include_answer=True, include_stats=True
    )


@router.patch("/teaching/tasks/{task_id}", summary="编辑教学任务")
def update_task_api(
    task_id: int,
    payload: TaskUpdate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    task, _offering = _authorized_task(session, user, task_id)
    data = payload.model_dump(exclude_unset=True)
    if "questions" in data and data["questions"] is not None:
        data["questions"] = [row for row in data["questions"]]
    if "title" in data and data["title"] is None:
        raise HTTPException(status_code=422, detail="title 不能为空")
    task = task_service.update_task(session, task, data)
    return task_service.task_payload(
        session, task, include_questions=True, include_answer=True
    )


@router.post("/teaching/tasks/{task_id}/publish", summary="发布教学任务")
def publish_task_api(
    task_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    task, _offering = _authorized_task(session, user, task_id)
    task = task_service.publish_task(session, task)
    return task_service.task_payload(
        session, task, include_questions=True, include_answer=True
    )


@router.post("/teaching/tasks/{task_id}/close", summary="关闭教学任务")
def close_task_api(
    task_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    task, _offering = _authorized_task(session, user, task_id)
    task = task_service.close_task(session, task)
    return task_service.task_payload(
        session, task, include_questions=True, include_answer=True
    )


@router.post("/teaching/tasks/{task_id}/archive", summary="归档教学任务")
def archive_task_api(
    task_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    task, _offering = _authorized_task(session, user, task_id)
    task = task_service.archive_task(session, task)
    return task_service.task_payload(
        session, task, include_questions=True, include_answer=True
    )


@router.get("/teaching/tasks/{task_id}/stats", summary="任务完成情况统计（教师）")
def task_stats_api(
    task_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    task, _offering = _authorized_task(session, user, task_id)
    stats = task_service.task_stats(session, task)
    return {
        "task_id": task.id,
        "title": task.title,
        "task_type": task.task_type,
        "status": task.status,
        "due_at": task_service.iso_utc(task.due_at),
        "total_points": task.total_points,
        **stats,
    }


# ---------------------------------------------------------------------------
# 教师端：提交记录与批改
# ---------------------------------------------------------------------------


@router.get("/teaching/tasks/{task_id}/submissions", summary="任务提交记录（教师）")
def task_submissions_api(
    task_id: int,
    student_id: Optional[int] = Query(default=None),
    grading_status: Optional[str] = Query(default=None, pattern="^(pending|graded|ai_suggested)$"),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    task, _offering = _authorized_task(session, user, task_id)
    rows = submission_service.list_task_submissions(
        session, task, student_id=student_id, grading_status=grading_status
    )
    return {"count": len(rows), "submissions": rows}


@router.get("/offerings/{offering_id}/submissions", summary="教学班提交/待批改列表（教师）")
def offering_submissions_api(
    offering_id: int,
    task_id: Optional[int] = Query(default=None),
    student_id: Optional[int] = Query(default=None),
    grading_status: Optional[str] = Query(default=None, pattern="^(pending|graded|ai_suggested)$"),
    task_type: Optional[str] = Query(
        default=None,
        pattern="^(chapter|quiz|assignment|experiment)(,(chapter|quiz|assignment|experiment))*$",
    ),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    offering = get_offering_or_404(session, offering_id)
    require_offering_teacher(session, user, offering)
    rows = submission_service.list_offering_submissions(
        session,
        offering_id,
        task_id=task_id,
        student_id=student_id,
        grading_status=grading_status,
        task_type=task_type,
    )
    return {"count": len(rows), "submissions": rows}


@router.get("/teaching/submissions/{submission_id}", summary="提交详情（教师）")
def submission_detail_api(
    submission_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    submission, _task, _offering = _authorized_submission(session, user, submission_id)
    return submission_service.submission_payload(session, submission)


@router.post(
    "/teaching/submissions/{submission_id}/ai-suggest",
    summary="生成 AI 评分建议（仅建议，不等于最终成绩）",
)
def submission_ai_suggest_api(
    submission_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    submission, _task, _offering = _authorized_submission(session, user, submission_id)
    return submission_service.ai_suggest_submission(session, submission, int(user.id or 0))


@router.post(
    "/teaching/submissions/{submission_id}/grade",
    summary="教师确认最终成绩与反馈",
)
def submission_grade_api(
    submission_id: int,
    payload: GradeRequest,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    submission, _task, _offering = _authorized_submission(session, user, submission_id)
    return submission_service.grade_submission(
        session,
        submission,
        user,
        teacher_score_ratio=payload.teacher_score_ratio,
        teacher_feedback=payload.teacher_feedback,
        rubric_results=payload.rubric_results,
    )


# ---------------------------------------------------------------------------
# 学生端：我的任务
# ---------------------------------------------------------------------------


@router.get("/my/tasks", summary="学生我的任务列表")
def my_tasks_api(
    status: Optional[str] = Query(
        default=None, pattern="^(all|pending|in_progress|submitted|completed)$"
    ),
    task_type: Optional[str] = Query(default=None, pattern="^(chapter|quiz|assignment|experiment)$"),
    offering_id: Optional[int] = Query(default=None),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    if user.role != UserRole.STUDENT:
        raise HTTPException(status_code=403, detail="只有学生可以查看我的任务")
    rows = task_service.list_student_tasks(
        session, user, status=status, task_type=task_type, offering_id=offering_id
    )
    return {"count": len(rows), "tasks": rows}


@router.get("/my/tasks/{task_id}", summary="学生任务详情")
def my_task_detail_api(
    task_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    if user.role != UserRole.STUDENT:
        raise HTTPException(status_code=403, detail="只有学生可以查看任务详情")
    task = get_task_or_404(session, task_id)
    return task_service.student_task_detail(session, user, task)


@router.post("/my/tasks/{task_id}/start", summary="学生开始教学任务")
def my_task_start_api(
    task_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    if user.role != UserRole.STUDENT:
        raise HTTPException(status_code=403, detail="只有学生可以开始教学任务")
    task = get_task_or_404(session, task_id)
    return task_service.start_task(session, user, task)


@router.post("/my/tasks/{task_id}/complete", summary="学生提交章节学习任务")
def my_task_complete_api(
    task_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    if user.role != UserRole.STUDENT:
        raise HTTPException(status_code=403, detail="只有学生可以提交教学任务")
    task = get_task_or_404(session, task_id)
    return task_service.complete_chapter_task(session, user, task)


@router.get("/my/tasks/{task_id}/submissions", summary="学生查看自己的提交记录")
def my_task_submissions_api(
    task_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    if user.role != UserRole.STUDENT:
        raise HTTPException(status_code=403, detail="只有学生可以查看自己的提交记录")
    task = get_task_or_404(session, task_id)
    offering = get_offering_or_404(session, task.offering_id)
    if offering_service.active_membership(
        session, int(offering.id or 0), int(user.id or 0)
    ) is None:
        raise HTTPException(status_code=403, detail="你未加入该教学班")
    rows = submission_service.list_student_submissions(
        session, int(task.id or 0), int(user.id or 0)
    )
    return {"count": len(rows), "submissions": rows}


@router.post("/my/tasks/{task_id}/submissions", summary="学生提交工程作业")
def my_task_submit_api(
    task_id: int,
    payload: AssignmentSubmissionCreate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    if user.role != UserRole.STUDENT:
        raise HTTPException(status_code=403, detail="只有学生可以提交工程作业")
    task = get_task_or_404(session, task_id)
    submission = submission_service.create_assignment_submission(
        session,
        user,
        task,
        answer_text=payload.answer_text,
        attachment_refs=payload.attachment_refs,
    )
    return submission_service.submission_payload(session, submission)


# ---------------------------------------------------------------------------
# 班级学习分析
# ---------------------------------------------------------------------------


@router.get("/offerings/{offering_id}/analytics/overview", summary="班级分析概览")
def offering_analytics_overview_api(
    offering_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    offering = get_offering_or_404(session, offering_id)
    require_offering_teacher(session, user, offering)
    return analytics_service.offering_analytics_overview(session, offering)


@router.get("/offerings/{offering_id}/analytics/tasks", summary="教学任务完成统计")
def offering_task_analytics_api(
    offering_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    offering = get_offering_or_404(session, offering_id)
    require_offering_teacher(session, user, offering)
    return analytics_service.offering_task_analytics(session, offering)


@router.get("/offerings/{offering_id}/analytics/quizzes", summary="测验分析")
def offering_quiz_analytics_api(
    offering_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    offering = get_offering_or_404(session, offering_id)
    require_offering_teacher(session, user, offering)
    return analytics_service.offering_quiz_analytics(session, offering)


@router.get("/offerings/{offering_id}/analytics/knowledge", summary="知识点掌握分析")
def offering_knowledge_analytics_api(
    offering_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    offering = get_offering_or_404(session, offering_id)
    require_offering_teacher(session, user, offering)
    return analytics_service.offering_knowledge_analytics(session, offering)


@router.get(
    "/offerings/{offering_id}/analytics/students/{student_id}",
    summary="学生个人在当前教学班的学习表现",
)
def offering_student_analytics_api(
    offering_id: int,
    student_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    offering = get_offering_or_404(session, offering_id)
    require_offering_teacher(session, user, offering)
    return analytics_service.offering_student_performance(session, offering, student_id)


__all__ = ["router"]

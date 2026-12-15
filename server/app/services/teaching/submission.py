"""教学任务提交与批改服务（工程作业）。

设计要点：
- 学生提交文字 + 现有媒体库附件（``attachment_refs`` 存 ``MediaFile.media_uuid``），
  允许多次提交时每次提交独立记录，不覆盖历史；
- AI 评分建议只写入 ``ai_score_ratio`` / ``ai_feedback`` / ``rubric_result_json.ai``，
  **不修改** ``teacher_score_ratio`` / ``final_score`` / ``grading_status``；
- 教师最终确认成绩才写入 ``teacher_score_ratio``、``final_score``（按满分折算）、
  ``grading_status='graded'``、``graded_by`` / ``graded_at``，并更新参与状态为 completed；
- 优先复用现有 ``GRADING_SYSTEM_PROMPT``、``validate_grading`` 与 LLM Gateway。
"""

from __future__ import annotations

import json
import re
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.core.time import iso_utc
from app.models import (
    Course,
    CourseOffering,
    CourseOfferingMember,
    LearningResource,
    MediaFile,
    QuizAttempt,
    QuizItem,
    TeachingTask,
    TeachingTaskParticipation,
    TeachingTaskQuestion,
    TeachingTaskSubmission,
    User,
    utcnow,
)
from app.services.agents.assess import GRADING_SYSTEM_PROMPT
from app.services.agents.validators import (
    ValidationFailure,
    extract_json,
    validate_grading,
)
from app.services.llm import gateway
from app.services.llm.async_bridge import run_async

MAX_ATTACHMENTS = 10


# ---------------------------------------------------------------------------
# 附件（复用现有媒体库）
# ---------------------------------------------------------------------------


def validate_attachment_refs(session: Session, refs: Optional[list]) -> list[str]:
    if refs is None:
        return []
    if not isinstance(refs, list):
        raise HTTPException(status_code=422, detail="附件列表格式不正确")
    if len(refs) > MAX_ATTACHMENTS:
        raise HTTPException(status_code=422, detail=f"附件数量不能超过 {MAX_ATTACHMENTS} 个")
    cleaned: list[str] = []
    for ref in refs:
        if not isinstance(ref, str) or not ref.strip():
            raise HTTPException(status_code=422, detail="附件标识无效")
        media_uuid = ref.strip()
        media = session.exec(
            select(MediaFile).where(MediaFile.media_uuid == media_uuid)
        ).first()
        if media is None:
            raise HTTPException(status_code=422, detail=f"附件不存在：{media_uuid}")
        if media_uuid not in cleaned:
            cleaned.append(media_uuid)
    return cleaned


def resolve_attachments(session: Session, refs: list) -> list[dict]:
    if not refs:
        return []
    uuids = [str(ref) for ref in refs if ref]
    rows = session.exec(
        select(MediaFile).where(MediaFile.media_uuid.in_(uuids))  # type: ignore[attr-defined]
    ).all()
    media_map = {row.media_uuid: row for row in rows}
    result = []
    for ref in uuids:
        media = media_map.get(ref)
        if media is None:
            result.append({"media_uuid": ref, "filename": ref, "url": f"/api/media/{ref}"})
        else:
            result.append(
                {
                    "media_uuid": media.media_uuid,
                    "filename": media.filename,
                    "mime": media.mime,
                    "size": media.size,
                    "url": f"/api/media/{media.media_uuid}",
                }
            )
    return result


# ---------------------------------------------------------------------------
# 序列化
# ---------------------------------------------------------------------------


def submission_payload(
    session: Session,
    row: TeachingTaskSubmission,
    *,
    include_attempt: bool = True,
) -> dict:
    task = session.get(TeachingTask, row.task_id)
    offering = session.get(CourseOffering, task.offering_id) if task else None
    course = session.get(Course, offering.course_id) if offering else None
    student = session.get(User, row.student_id)
    grader = session.get(User, row.graded_by) if row.graded_by else None
    payload = {
        "id": row.id,
        "task_id": row.task_id,
        "offering_id": task.offering_id if task else None,
        "student_id": row.student_id,
        "student": {
            "id": student.id if student else None,
            "username": student.username if student else "",
            "email": student.email if student else "",
        },
        "submission_no": row.submission_no,
        "answer_text": row.answer_text,
        "attachment_refs": row.attachment_refs or [],
        "attachments": resolve_attachments(session, row.attachment_refs or []),
        "submitted_at": iso_utc(row.submitted_at),
        "grading_status": row.grading_status,
        "ai_score_ratio": row.ai_score_ratio,
        "ai_feedback": row.ai_feedback,
        "ai_suggestion": (row.rubric_result_json or {}).get("ai"),
        "teacher_score_ratio": row.teacher_score_ratio,
        "teacher_feedback": row.teacher_feedback,
        "teacher_grade": (row.rubric_result_json or {}).get("teacher"),
        "final_score": row.final_score,
        "rubric_result_json": row.rubric_result_json or {},
        "graded_by": row.graded_by,
        "graded_by_name": (grader.username or grader.email) if grader else "",
        "graded_at": iso_utc(row.graded_at),
        "quiz_attempt_id": row.quiz_attempt_id,
        "created_at": iso_utc(row.created_at),
        "task": {
            "id": task.id if task else None,
            "title": task.title if task else "",
            "task_type": task.task_type if task else "",
            "total_points": task.total_points if task else 0,
            "rubric_json": task.rubric_json if task else [],
            "description": task.description if task else "",
            "offering_id": task.offering_id if task else None,
            "offering_name": offering.name if offering else "",
            "course_uuid": course.course_uuid if course else "",
            "course_name": course.name if course else "",
            "allow_resubmission": bool(task.allow_resubmission) if task else False,
            "max_attempts": task.max_attempts if task else 0,
        },
    }
    if include_attempt:
        exp_attempt_id = (row.rubric_result_json or {}).get("experiment_attempt_id")
        if exp_attempt_id:
            from app.models import ExperimentAttempt
            from app.services.experiments.attempts import attempt_payload as experiment_attempt_payload

            exp_attempt = session.get(ExperimentAttempt, int(exp_attempt_id))
            if exp_attempt is not None:
                payload["experiment_attempt"] = experiment_attempt_payload(session, exp_attempt)
    if include_attempt and row.quiz_attempt_id is not None:
        attempt = session.get(QuizAttempt, row.quiz_attempt_id)
        if attempt is not None:
            details = list(attempt.details or [])
            item_ids = [
                int(item.get("quiz_item_id"))
                for item in details
                if item.get("quiz_item_id") is not None
            ]
            stems = {}
            if item_ids:
                stems = {
                    int(item.id): item.stem
                    for item in session.exec(
                        select(QuizItem).where(QuizItem.id.in_(item_ids))  # type: ignore[attr-defined]
                    ).all()
                    if item.id is not None
                }
            payload["attempt"] = {
                "id": attempt.id,
                "score": attempt.score,
                "total": attempt.total,
                "correct": attempt.correct,
                "degraded": attempt.degraded,
                "created_at": iso_utc(attempt.created_at),
                "details": [
                    {**detail, "stem": stems.get(int(detail.get("quiz_item_id") or 0), "")}
                    for detail in details
                ],
            }
    return payload


# ---------------------------------------------------------------------------
# 学生提交工程作业
# ---------------------------------------------------------------------------


def count_submissions(session: Session, task_id: int, student_id: int) -> int:
    return int(
        session.exec(
            select(func.count())
            .select_from(TeachingTaskSubmission)
            .where(
                TeachingTaskSubmission.task_id == task_id,
                TeachingTaskSubmission.student_id == student_id,
            )
        ).one()
    )


def create_assignment_submission(
    session: Session,
    student: User,
    task: TeachingTask,
    *,
    answer_text: str,
    attachment_refs: Optional[list] = None,
) -> TeachingTaskSubmission:
    if task.task_type != "assignment":
        raise HTTPException(status_code=422, detail="该任务不是工程作业")
    if task.status != "published":
        raise HTTPException(status_code=409, detail="教学任务未发布或已关闭")
    offering = session.get(CourseOffering, task.offering_id)
    if offering is None:
        raise HTTPException(status_code=404, detail="教学班不存在")
    membership = session.exec(
        select(CourseOfferingMember).where(
            CourseOfferingMember.offering_id == offering.id,
            CourseOfferingMember.student_id == student.id,
            CourseOfferingMember.status == "active",
        )
    ).first()
    if membership is None:
        raise HTTPException(status_code=403, detail="你未加入该教学班")
    now = utcnow()
    if task.start_at is not None and now < task.start_at:
        raise HTTPException(status_code=422, detail="教学任务尚未开始")
    if task.due_at is not None and now > task.due_at:
        raise HTTPException(status_code=409, detail="教学任务已截止")
    existing_count = count_submissions(session, int(task.id or 0), int(student.id or 0))
    if existing_count > 0 and not task.allow_resubmission:
        raise HTTPException(status_code=409, detail="该作业不允许重复提交")
    if task.max_attempts and existing_count >= task.max_attempts:
        raise HTTPException(status_code=409, detail="已达到该任务允许的最大提交次数")
    refs = validate_attachment_refs(session, attachment_refs)
    text = (answer_text or "").strip()
    if not text and not refs:
        raise HTTPException(status_code=422, detail="请填写文字答案或上传附件")
    last_no = session.exec(
        select(func.max(TeachingTaskSubmission.submission_no)).where(
            TeachingTaskSubmission.task_id == task.id,
            TeachingTaskSubmission.student_id == student.id,
        )
    ).one()
    submission = TeachingTaskSubmission(
        task_id=int(task.id or 0),
        student_id=int(student.id or 0),
        submission_no=int(last_no or 0) + 1,
        answer_text=text,
        attachment_refs=refs,
        submitted_at=now,
        grading_status="pending",
    )
    session.add(submission)
    part = session.exec(
        select(TeachingTaskParticipation).where(
            TeachingTaskParticipation.task_id == task.id,
            TeachingTaskParticipation.student_id == student.id,
        )
    ).first()
    if part is None:
        part = TeachingTaskParticipation(
            task_id=int(task.id or 0), student_id=int(student.id or 0)
        )
    part.status = "submitted"
    part.started_at = part.started_at or now
    part.submitted_at = now
    part.completed_at = None
    part.updated_at = now
    session.add(part)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="提交冲突，请重试") from None
    session.refresh(submission)
    return submission


def list_student_submissions(
    session: Session, task_id: int, student_id: int
) -> list[dict]:
    rows = list(
        session.exec(
            select(TeachingTaskSubmission)
            .where(
                TeachingTaskSubmission.task_id == task_id,
                TeachingTaskSubmission.student_id == student_id,
            )
            .order_by(TeachingTaskSubmission.submission_no.desc())  # type: ignore[attr-defined]
        ).all()
    )
    return [submission_payload(session, row) for row in rows]


# ---------------------------------------------------------------------------
# 教师查询 / 批改
# ---------------------------------------------------------------------------


def get_submission_or_404(session: Session, submission_id: int) -> TeachingTaskSubmission:
    row = session.get(TeachingTaskSubmission, submission_id)
    if row is None:
        raise HTTPException(status_code=404, detail="提交记录不存在")
    return row


def list_task_submissions(
    session: Session,
    task: TeachingTask,
    *,
    student_id: Optional[int] = None,
    grading_status: Optional[str] = None,
) -> list[dict]:
    statement = select(TeachingTaskSubmission).where(
        TeachingTaskSubmission.task_id == task.id
    )
    if student_id is not None:
        statement = statement.where(TeachingTaskSubmission.student_id == student_id)
    if grading_status == "pending":
        statement = statement.where(TeachingTaskSubmission.grading_status != "graded")
    elif grading_status:
        statement = statement.where(TeachingTaskSubmission.grading_status == grading_status)
    rows = list(
        session.exec(
            statement.order_by(
                TeachingTaskSubmission.submitted_at.desc(),  # type: ignore[attr-defined]
                TeachingTaskSubmission.id.desc(),  # type: ignore[attr-defined]
            )
        ).all()
    )
    return [submission_payload(session, row) for row in rows]


def list_offering_submissions(
    session: Session,
    offering_id: int,
    *,
    task_id: Optional[int] = None,
    student_id: Optional[int] = None,
    grading_status: Optional[str] = None,
    task_type: Optional[str] = None,
) -> list[dict]:
    task_statement = select(TeachingTask).where(TeachingTask.offering_id == offering_id)
    if task_id is not None:
        task_statement = task_statement.where(TeachingTask.id == task_id)
    if task_type:
        task_types = [item.strip() for item in task_type.split(",") if item.strip()]
        if len(task_types) == 1:
            task_statement = task_statement.where(TeachingTask.task_type == task_types[0])
        elif task_types:
            task_statement = task_statement.where(TeachingTask.task_type.in_(task_types))  # type: ignore[attr-defined]
    tasks = {
        int(t.id): t
        for t in session.exec(task_statement).all()
        if t.id is not None
    }
    if not tasks:
        return []
    statement = select(TeachingTaskSubmission).where(
        TeachingTaskSubmission.task_id.in_(list(tasks.keys()))  # type: ignore[attr-defined]
    )
    if student_id is not None:
        statement = statement.where(TeachingTaskSubmission.student_id == student_id)
    if grading_status == "pending":
        statement = statement.where(TeachingTaskSubmission.grading_status != "graded")
    elif grading_status:
        statement = statement.where(TeachingTaskSubmission.grading_status == grading_status)
    rows = list(
        session.exec(
            statement.order_by(
                TeachingTaskSubmission.submitted_at.desc(),  # type: ignore[attr-defined]
                TeachingTaskSubmission.id.desc(),  # type: ignore[attr-defined]
            )
        ).all()
    )
    return [submission_payload(session, row) for row in rows]


# ---------------------------------------------------------------------------
# AI 评分建议（只作为建议保存，不等于最终成绩）
# ---------------------------------------------------------------------------


def _rubric_keywords(rubric_item: dict) -> list[str]:
    text = " ".join(
        [
            str(rubric_item.get("name") or ""),
            str(rubric_item.get("description") or ""),
            str(rubric_item.get("key_condition") or ""),
        ]
    )
    tokens = [
        token
        for token in re.split(r"[\s,，。；;、:：()（）\[\]【】/\\]+", text)
        if len(token) >= 2
    ]
    # 去重并保持顺序
    return list(dict.fromkeys(tokens))[:12]


def _heuristic_suggestion(task: TeachingTask, answer: str) -> dict:
    rubric = task.rubric_json or []
    answer_norm = (answer or "").lower()
    criteria: list[dict] = []
    matched: list[str] = []
    missing: list[str] = []
    weighted = 0.0
    total = 0.0
    for item in rubric:
        name = str(item.get("name") or "")
        points = float(item.get("points") or 0)
        tokens = _rubric_keywords(item)
        if tokens:
            hits = sum(1 for token in tokens if token.lower() in answer_norm)
            ratio = min(1.0, hits / len(tokens))
        else:
            ratio = 0.0
        met = ratio >= 0.6
        (matched if met else missing).append(name)
        criteria.append(
            {
                "name": name,
                "max_points": points,
                "score_ratio": round(ratio, 4),
                "met": met,
                "comment": "命中关键词（规则估算）" if met else "未覆盖关键要点（规则估算）",
            }
        )
        weighted += ratio * points
        total += points
    overall = round(weighted / total, 4) if total > 0 else 0.0
    return {
        "score_ratio": overall,
        "matched_points": matched,
        "missing_points": missing,
        "feedback": "当前未配置可用的大模型，AI 建议为评分要点关键词覆盖估算，仅供参考，需教师确认最终成绩。",
        "criteria": criteria,
        "degraded": True,
        "generated_at": iso_utc(utcnow()),
    }


def _ai_request(task: TeachingTask, answer: str) -> list[dict]:
    rubric_text = json.dumps(
        [
            {
                "name": item.get("name"),
                "points": item.get("points"),
                "description": item.get("description", ""),
                "key_condition": item.get("key_condition", ""),
            }
            for item in (task.rubric_json or [])
        ],
        ensure_ascii=False,
    )
    return [
        {"role": "system", "content": GRADING_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"【工程作业题目】{task.title}\n"
                f"【作业说明】{task.description}\n"
                f"【评分标准（满分 {task.total_points}）】{rubric_text}\n"
                f"【学生提交】{answer}"
            ),
        },
    ]


def _model_suggestion(
    session: Session,
    *,
    task: TeachingTask,
    answer: str,
    reviewer_id: int,
) -> Optional[dict]:
    """调用现有 Gateway 生成结构化建议；失败返回 None 由规则降级。"""
    messages = _ai_request(task, answer)
    for attempt_index in range(2):
        request_messages = messages
        if attempt_index == 1:
            request_messages = messages + [
                {
                    "role": "user",
                    "content": "请只输出约定的 JSON 对象，score_ratio 取 0~1，并包含 criteria 数组。",
                }
            ]
        result = run_async(
            gateway.generate(
                session,
                user_id=reviewer_id,
                messages=request_messages,
                model_tier="standard",
                json_schema={"type": "object"},
                temperature=0.0,
            )
        )
        if getattr(result, "degraded", False):
            return None
        try:
            payload = extract_json(result.text)
            graded = validate_grading(payload)
        except ValidationFailure:
            if attempt_index == 0:
                continue
            return None
        raw_criteria = payload.get("criteria")
        criteria_by_name: dict[str, dict] = {}
        if isinstance(raw_criteria, list):
            for entry in raw_criteria:
                if not isinstance(entry, dict):
                    continue
                name = str(entry.get("name") or "").strip()
                if not name:
                    continue
                try:
                    ratio = float(entry.get("score_ratio", entry.get("score", 0)) or 0)
                except (TypeError, ValueError):
                    ratio = 0.0
                if ratio > 10.0:
                    ratio = ratio / 100.0
                ratio = max(0.0, min(1.0, ratio))
                criteria_by_name[name] = {
                    "name": name,
                    "score_ratio": round(ratio, 4),
                    "met": bool(entry.get("met", ratio >= 0.6)),
                    "comment": str(entry.get("comment") or entry.get("feedback") or "").strip(),
                }
        criteria: list[dict] = []
        for rubric_item in task.rubric_json or []:
            name = str(rubric_item.get("name") or "")
            entry = criteria_by_name.get(name)
            ratio = entry["score_ratio"] if entry else graded.score_ratio
            criteria.append(
                {
                    "name": name,
                    "max_points": float(rubric_item.get("points") or 0),
                    "score_ratio": ratio,
                    "met": entry["met"] if entry else ratio >= 0.6,
                    "comment": entry["comment"] if entry else "",
                }
            )
        return {
            "score_ratio": graded.score_ratio,
            "matched_points": graded.matched_points,
            "missing_points": graded.missing_points,
            "feedback": graded.feedback,
            "criteria": criteria,
            "degraded": False,
            "generated_at": iso_utc(utcnow()),
        }
    return None


def ai_suggest_submission(
    session: Session, submission: TeachingTaskSubmission, reviewer_id: int
) -> dict:
    """生成 AI 评分建议并单独保存；绝不写教师最终成绩字段。"""
    task = session.get(TeachingTask, submission.task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="教学任务不存在")
    if task.task_type != "assignment":
        raise HTTPException(status_code=422, detail="只有工程作业可以生成 AI 评分建议")
    answer_text = submission.answer_text or ""
    if not answer_text and submission.attachment_refs:
        answer_text = "（学生仅提交了附件，请结合附件内容人工复核）"
    suggestion = _model_suggestion(
        session, task=task, answer=answer_text, reviewer_id=reviewer_id
    )
    if suggestion is None:
        suggestion = _heuristic_suggestion(task, answer_text)
    total_points = float(task.total_points or 0)
    suggestion["suggested_score"] = round(
        float(suggestion["score_ratio"]) * total_points, 2
    )
    submission.ai_score_ratio = float(suggestion["score_ratio"])
    submission.ai_feedback = str(suggestion.get("feedback") or "")
    result_json = dict(submission.rubric_result_json or {})
    result_json["ai"] = suggestion
    submission.rubric_result_json = result_json
    session.add(submission)
    session.commit()
    session.refresh(submission)
    return submission_payload(session, submission)


def grade_submission(
    session: Session,
    submission: TeachingTaskSubmission,
    grader: User,
    *,
    teacher_score_ratio: float,
    teacher_feedback: str = "",
    rubric_results: Optional[list] = None,
) -> dict:
    """教师最终确认成绩（未确认的 AI 建议不会自动写到这里）。"""
    task = session.get(TeachingTask, submission.task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="教学任务不存在")
    if task.task_type not in ("assignment", "experiment"):
        raise HTTPException(status_code=422, detail="该任务由系统自动批改，无需教师确认")
    try:
        ratio = float(teacher_score_ratio)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="教师评分比例无效") from None
    if ratio < 0 or ratio > 1:
        raise HTTPException(status_code=422, detail="教师评分比例必须在 0~1 之间")
    ratio = round(ratio, 4)
    now = utcnow()
    criteria_out: list[dict] = []
    if rubric_results:
        if not isinstance(rubric_results, list):
            raise HTTPException(status_code=422, detail="评分要点结果格式不正确")
        for entry in rubric_results:
            if not isinstance(entry, dict):
                raise HTTPException(status_code=422, detail="评分要点结果格式不正确")
            name = str(entry.get("name") or "").strip()
            if not name:
                continue
            try:
                item_ratio = float(entry.get("score_ratio", entry.get("score", 0)) or 0)
            except (TypeError, ValueError):
                item_ratio = 0.0
            if item_ratio > 1.0 and item_ratio <= 100.0:
                item_ratio = item_ratio / 100.0
            item_ratio = max(0.0, min(1.0, item_ratio))
            criteria_out.append(
                {
                    "name": name,
                    "score_ratio": round(item_ratio, 4),
                    "comment": str(entry.get("comment") or "").strip(),
                }
            )
    submission.teacher_score_ratio = ratio
    submission.final_score = round(ratio * float(task.total_points or 0), 2)
    submission.teacher_feedback = teacher_feedback or ""
    submission.grading_status = "graded"
    submission.graded_by = int(grader.id or 0)
    submission.graded_at = now
    result_json = dict(submission.rubric_result_json or {})
    result_json["teacher"] = {
        "score_ratio": ratio,
        "final_score": submission.final_score,
        "feedback": teacher_feedback or "",
        "criteria": criteria_out,
        "graded_by": grader.id,
        "graded_by_name": grader.username or grader.email,
        "graded_at": iso_utc(now),
    }
    submission.rubric_result_json = result_json
    session.add(submission)
    # 只有批改的是该学生最新一次提交时，才把任务参与状态置为 completed
    latest_no = session.exec(
        select(func.max(TeachingTaskSubmission.submission_no)).where(
            TeachingTaskSubmission.task_id == task.id,
            TeachingTaskSubmission.student_id == submission.student_id,
        )
    ).one()
    if int(latest_no or 0) == int(submission.submission_no or 0):
        part = session.exec(
            select(TeachingTaskParticipation).where(
                TeachingTaskParticipation.task_id == task.id,
                TeachingTaskParticipation.student_id == submission.student_id,
            )
        ).first()
        if part is None:
            part = TeachingTaskParticipation(
                task_id=int(task.id or 0), student_id=submission.student_id
            )
        part.status = "completed"
        part.started_at = part.started_at or submission.submitted_at or now
        part.submitted_at = part.submitted_at or submission.submitted_at
        part.completed_at = now
        part.updated_at = now
        session.add(part)
    # 实验任务：把教师最终确认成绩同步回实验记录（auto score 保留在 attempt.score）
    if task.task_type == "experiment":
        attempt_id = (submission.rubric_result_json or {}).get("experiment_attempt_id")
        if attempt_id:
            from app.services.experiments import attempts as experiment_attempts

            experiment_attempts.update_attempt_teacher_grade(
                session,
                int(attempt_id),
                teacher_score=float(submission.final_score or 0.0),
                feedback=teacher_feedback or "",
            )
    session.commit()
    session.refresh(submission)
    return submission_payload(session, submission)


__all__ = [
    "ai_suggest_submission",
    "count_submissions",
    "create_assignment_submission",
    "get_submission_or_404",
    "grade_submission",
    "list_offering_submissions",
    "list_student_submissions",
    "list_task_submissions",
    "resolve_attachments",
    "submission_payload",
    "validate_attachment_refs",
]

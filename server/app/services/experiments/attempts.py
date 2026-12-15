"""学生实验记录服务：创建、阶段保存、观察记录、提交、自动评分与权限。"""

from __future__ import annotations

import json
import math
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.core.time import iso_utc
from app.models import (
    CourseOffering,
    CourseOfferingTeacher,
    Experiment,
    ExperimentAttempt,
    PointStatus,
    KnowledgePoint,
    TeachingTask,
    TeachingTaskParticipation,
    TeachingTaskSubmission,
    User,
    UserRole,
    utcnow,
)
from app.services.experiments.catalog import (
    attempt_brief,
    can_manage_experiment,
    experiment_knowledge_points,
    get_experiment_or_404,
)

MAX_RESULT_BYTES = 400_000
MAX_FIELD_BYTES = 80_000
MAX_OBSERVATION_BYTES = 120_000
MAX_OBSERVATIONS = 50
MAX_SAMPLE_POINTS = 800


# ---------------------------------------------------------------------------
# 数据校验与限制
# ---------------------------------------------------------------------------


def _json_bytes(value: Any) -> int:
    try:
        return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="记录内容必须是可序列化的 JSON") from None


def _require_dict(value: Any, label: str) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise HTTPException(status_code=422, detail=f"{label} 必须是 JSON 对象")
    return value


def _check_result_limits(result: dict) -> None:
    if _json_bytes(result) > MAX_RESULT_BYTES:
        raise HTTPException(status_code=422, detail="实验结果数据过大（单条记录上限约 400 KB）")
    for key in ("curve", "curves", "samples", "sampling"):
        block = result.get(key)
        if isinstance(block, dict):
            points = block.get("points") or block.get("data")
            if isinstance(points, list) and len(points) > MAX_SAMPLE_POINTS:
                raise HTTPException(status_code=422, detail=f"采样点数量不能超过 {MAX_SAMPLE_POINTS}")
        elif isinstance(block, list) and len(block) > MAX_SAMPLE_POINTS:
            raise HTTPException(status_code=422, detail=f"采样点数量不能超过 {MAX_SAMPLE_POINTS}")
    if result.get("frames") or result.get("video"):
        raise HTTPException(status_code=422, detail="不保存逐帧画面/视频，只保存参数快照与采样结果")


def _check_geometry_params(config: dict, parameter_values: dict) -> None:
    binding = config.get("model_binding") or {}
    if binding.get("geometry_adapter") != "crank_slider":
        return
    params = {p.get("key"): p for p in config.get("parameters") or [] if isinstance(p, dict)}
    crank = rod = None
    for key, item in params.items():
        if item.get("binding") == "geometry.crank_length":
            crank = parameter_values.get(key, item.get("default"))
        elif item.get("binding") == "geometry.rod_length":
            rod = parameter_values.get(key, item.get("default"))
    try:
        crank_v = float(crank)
        rod_v = float(rod)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="曲柄/连杆长度参数无效") from None
    if rod_v <= crank_v + 1e-6:
        raise HTTPException(
            status_code=422,
            detail="当前连杆长度和曲柄长度组合无法形成有效的完整运动周期（需连杆长度 > 曲柄长度）",
        )


def auto_grade(config: dict, prediction: dict, analysis: dict) -> dict:
    questions = config.get("questions") or {}
    earned = 0.0
    total = 0.0
    items: list[dict] = []
    manual_points = 0.0
    for group_name, answers in (("prediction", prediction or {}), ("analysis", analysis or {})):
        group = questions.get(group_name) or []
        if not isinstance(group, list):
            continue
        for q in group:
            if not isinstance(q, dict):
                continue
            key = str(q.get("key") or "")
            qtype = q.get("type")
            points = float(q.get("points", 10) or 0)
            given = answers.get(key) if isinstance(answers, dict) else None
            correct: Optional[bool] = None
            feedback = ""
            if qtype == "number":
                total += points
                expected = q.get("expected")
                tolerance = float(q.get("tolerance", 0) or 0)
                try:
                    value = float(given)
                    correct = math.isfinite(value) and abs(value - float(expected)) <= tolerance + 1e-9
                except (TypeError, ValueError):
                    correct = False
                if correct:
                    earned += points
                    feedback = f"数值在容差 ±{tolerance:g} 内"
                else:
                    feedback = f"与参考答案偏差超过容差 ±{tolerance:g}"
            elif qtype == "choice":
                total += points
                correct = isinstance(given, str) and given.strip() == str(q.get("expected") or "").strip()
                if correct:
                    earned += points
                    feedback = "选项正确"
                else:
                    feedback = "选项不正确"
            else:
                manual_points += points
                feedback = "文字题由教师评阅"
            items.append(
                {
                    "group": group_name,
                    "key": key,
                    "type": qtype,
                    "points": points,
                    "given": given,
                    "expected": q.get("expected") if qtype in ("number", "choice") else None,
                    "correct": correct,
                    "feedback": feedback,
                }
            )
    score: Optional[float] = None
    if total > 0:
        score = round(max(0.0, min(100.0, earned / total * 100.0)), 2)
    return {
        "score": score,
        "earned_points": round(earned, 2),
        "auto_total_points": round(total, 2),
        "manual_points": round(manual_points, 2),
        "items": items,
    }


def _attach_task_submission(
    session: Session,
    attempt: ExperimentAttempt,
    task: TeachingTask,
    config: dict,
) -> Optional[TeachingTaskSubmission]:
    """实验提交后自动写入现有教学任务提交流程（参与状态 + 提交记录）。"""
    now = utcnow()
    part = session.exec(
        select(TeachingTaskParticipation).where(
            TeachingTaskParticipation.task_id == task.id,
            TeachingTaskParticipation.student_id == attempt.user_id,
        )
    ).first()
    if part is None:
        part = TeachingTaskParticipation(task_id=int(task.id or 0), student_id=attempt.user_id)
    part.status = "submitted"
    part.started_at = part.started_at or attempt.started_at or now
    part.submitted_at = now
    part.completed_at = None
    part.updated_at = now
    session.add(part)

    latest_no = session.exec(
        select(func.max(TeachingTaskSubmission.submission_no)).where(
            TeachingTaskSubmission.task_id == task.id,
            TeachingTaskSubmission.student_id == attempt.user_id,
        )
    ).one()
    submission_no = int(latest_no or 0) + 1
    score = attempt.score
    ratio = None if score is None else round(max(0.0, min(1.0, score / 100.0)), 4)
    title = config.get("guide", {}).get("goal") or config.get("experiment_type") or ""
    answer_text = (
        f"【虚拟实验提交】{attempt.experiment_id} / v{attempt.experiment_version}\n"
        f"实验目标：{title}\n"
        f"自动评分：{'—' if score is None else f'{score} 分（百分制，客观题自动比对）'}\n"
        f"参数快照与采样结果见实验记录。"
    )
    submission = TeachingTaskSubmission(
        task_id=int(task.id or 0),
        student_id=attempt.user_id,
        submission_no=submission_no,
        answer_text=answer_text,
        attachment_refs=[],
        submitted_at=now,
        grading_status="pending",
        rubric_result_json={
            "experiment_attempt_id": int(attempt.id or 0),
            "experiment_id": int(attempt.experiment_id),
            "experiment_version": int(attempt.experiment_version),
            "auto_score": score,
            "auto_grade": (attempt.result_json or {}).get("auto_grade"),
        },
    )
    session.add(submission)
    session.flush()
    # 将提交记录 id 回写到 attempt，便于追溯
    result = dict(attempt.result_json or {})
    result["task_submission_id"] = submission.id
    result["task_submission_no"] = submission_no
    attempt.result_json = result
    return submission


# ---------------------------------------------------------------------------
# 序列化与权限
# ---------------------------------------------------------------------------


def attempt_payload(
    session: Session,
    attempt: ExperimentAttempt,
    *,
    include_config: bool = True,
    detail: bool = True,
) -> dict:
    exp = session.get(Experiment, attempt.experiment_id)
    user = session.get(User, attempt.user_id)
    task = session.get(TeachingTask, attempt.teaching_task_id) if attempt.teaching_task_id else None
    payload = {
        "id": attempt.id,
        "experiment_id": attempt.experiment_id,
        "experiment_title": exp.title if exp else "",
        "experiment_type": exp.experiment_type if exp else "",
        "experiment_version": attempt.experiment_version,
        "user_id": attempt.user_id,
        "username": (user.username or user.email) if user else "",
        "teaching_task_id": attempt.teaching_task_id,
        "teaching_task_title": task.title if task else "",
        "status": attempt.status,
        "score": attempt.score,
        "teacher_score": attempt.teacher_score,
        "teacher_feedback": attempt.teacher_feedback,
        "started_at": iso_utc(attempt.started_at),
        "submitted_at": iso_utc(attempt.submitted_at),
        "created_at": iso_utc(attempt.created_at),
        "updated_at": iso_utc(attempt.updated_at),
        "knowledge_points": experiment_knowledge_points(session, attempt.experiment_id) if detail else [],
    }
    if detail:
        payload.update(
            {
                "parameter_values": attempt.parameter_values or {},
                "prediction_answers": attempt.prediction_answers or {},
                "observation_data": attempt.observation_data or {},
                "analysis_answers": attempt.analysis_answers or {},
                "result_json": attempt.result_json or {},
                "score_detail": (attempt.result_json or {}).get("auto_grade"),
            }
        )
    if include_config:
        payload["config_snapshot"] = attempt.config_snapshot or {}
        payload["experiment_config"] = attempt.config_snapshot or {}
    return payload


def _is_offering_teacher(session: Session, offering_id: int, user_id: int) -> bool:
    row = session.exec(
        select(CourseOfferingTeacher).where(
            CourseOfferingTeacher.offering_id == offering_id,
            CourseOfferingTeacher.teacher_id == user_id,
            CourseOfferingTeacher.is_active == True,  # noqa: E712
        )
    ).first()
    return row is not None


def can_view_attempt(session: Session, attempt: ExperimentAttempt, user: User) -> bool:
    if user.role == UserRole.ADMIN:
        return True
    if attempt.user_id == user.id:
        return True
    exp = session.get(Experiment, attempt.experiment_id)
    if exp and can_manage_experiment(exp, user):
        return True
    if attempt.teaching_task_id and user.role == UserRole.TEACHER:
        task = session.get(TeachingTask, attempt.teaching_task_id)
        if task:
            offering = session.get(CourseOffering, task.offering_id)
            if offering and _is_offering_teacher(session, int(offering.id or 0), int(user.id or 0)):
                return True
    return False


def get_attempt_or_404(session: Session, attempt_id: int) -> ExperimentAttempt:
    row = session.get(ExperimentAttempt, attempt_id)
    if row is None:
        raise HTTPException(status_code=404, detail="实验记录不存在")
    return row


def require_attempt_viewer(session: Session, attempt: ExperimentAttempt, user: User) -> None:
    if not can_view_attempt(session, attempt, user):
        raise HTTPException(status_code=403, detail="无权查看该实验记录")


def require_attempt_owner(attempt: ExperimentAttempt, user: User) -> None:
    if attempt.user_id != user.id and user.role != UserRole.ADMIN:
        raise HTTPException(status_code=403, detail="只能操作自己的实验记录")


# ---------------------------------------------------------------------------
# 创建 / 保存 / 提交
# ---------------------------------------------------------------------------


def _validate_task_link(
    session: Session, user: User, experiment: Experiment, teaching_task_id: Optional[int]
) -> Optional[TeachingTask]:
    if teaching_task_id is None:
        return None
    task = session.get(TeachingTask, teaching_task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="教学任务不存在")
    if task.task_type != "experiment":
        raise HTTPException(status_code=422, detail="该教学任务不是虚拟实验任务")
    if task.experiment_id != experiment.id:
        raise HTTPException(status_code=422, detail="教学任务关联的实验与当前实验不一致")
    if task.status != "published":
        raise HTTPException(status_code=409, detail="教学任务未发布或已关闭")
    # 复用现有教学任务开始逻辑（校验成员、时间窗口并登记 in_progress）
    from app.services.teaching import task as task_service

    task_service.start_task(session, user, task, commit=False)
    if task.max_attempts and task.max_attempts > 0:
        # 计数包含进行中记录：防止截止前批量创建 in_progress、截止后逐个提交绕过次数上限。
        count = int(
            session.exec(
                select(func.count())
                .select_from(ExperimentAttempt)
                .where(
                    ExperimentAttempt.user_id == user.id,
                    ExperimentAttempt.teaching_task_id == task.id,
                )
            ).one()
        )
        if count >= task.max_attempts:
            raise HTTPException(status_code=409, detail=f"已达到该任务允许的实验提交次数（{task.max_attempts} 次）")
    return task


def create_attempt(
    session: Session,
    user: User,
    experiment_id: int,
    *,
    teaching_task_id: Optional[int] = None,
) -> ExperimentAttempt:
    exp = get_experiment_or_404(session, experiment_id)
    if exp.status != "published":
        if not can_manage_experiment(exp, user):
            raise HTTPException(status_code=404, detail="实验不存在或未发布")
    if not can_manage_experiment(exp, user):
        from app.services.experiments.catalog import experiment_consumable

        if not experiment_consumable(session, exp, user):
            raise HTTPException(status_code=404, detail="实验不存在或未发布")
    config = exp.config_json or {}
    _check_geometry_params(config, {})
    task = _validate_task_link(session, user, exp, teaching_task_id)
    attempt = ExperimentAttempt(
        experiment_id=int(exp.id or 0),
        user_id=int(user.id or 0),
        teaching_task_id=int(task.id or 0) if task else None,
        experiment_version=int(exp.config_version or 1),
        config_snapshot=config,
        status="in_progress",
    )
    session.add(attempt)
    session.commit()
    session.refresh(attempt)
    return attempt


def _apply_progress(
    attempt: ExperimentAttempt,
    *,
    parameter_values: Optional[dict],
    prediction_answers: Optional[dict],
    observation_data: Optional[dict],
    analysis_answers: Optional[dict],
    result_json: Optional[dict],
) -> None:
    if attempt.status != "in_progress":
        raise HTTPException(status_code=409, detail="实验记录已提交，不能继续修改")
    config = attempt.config_snapshot or {}
    if parameter_values is not None:
        values = _require_dict(parameter_values, "parameter_values")
        if _json_bytes(values) > MAX_FIELD_BYTES:
            raise HTTPException(status_code=422, detail="参数快照过大")
        attempts_params = config.get("parameters") or []
        allowed_keys = {p.get("key") for p in attempts_params if isinstance(p, dict)}
        if allowed_keys:
            unknown = set(values.keys()) - allowed_keys
            if unknown:
                raise HTTPException(status_code=422, detail=f"参数快照包含未定义参数：{', '.join(sorted(unknown))}")
            for item in attempts_params:
                key = item.get("key")
                if key in values and values[key] is not None:
                    try:
                        number = float(values[key])
                    except (TypeError, ValueError):
                        raise HTTPException(status_code=422, detail=f"参数 {key} 必须是数字") from None
                    if not math.isfinite(number):
                        raise HTTPException(status_code=422, detail=f"参数 {key} 必须是有限数字")
                    if number < float(item.get("min")) - 1e-9 or number > float(item.get("max")) + 1e-9:
                        raise HTTPException(status_code=422, detail=f"参数 {item.get('label') or key} 超出允许范围")
        _check_geometry_params(config, values)
        attempt.parameter_values = values
    if prediction_answers is not None:
        answers = _require_dict(prediction_answers, "prediction_answers")
        if _json_bytes(answers) > MAX_FIELD_BYTES:
            raise HTTPException(status_code=422, detail="预测答案过大")
        attempt.prediction_answers = answers
    if observation_data is not None:
        obs = _require_dict(observation_data, "observation_data")
        if _json_bytes(obs) > MAX_OBSERVATION_BYTES:
            raise HTTPException(status_code=422, detail="观察记录过大")
        entries = obs.get("entries")
        if isinstance(entries, list) and len(entries) > MAX_OBSERVATIONS:
            raise HTTPException(status_code=422, detail=f"观察记录不能超过 {MAX_OBSERVATIONS} 条")
        attempt.observation_data = obs
    if analysis_answers is not None:
        answers = _require_dict(analysis_answers, "analysis_answers")
        if _json_bytes(answers) > MAX_FIELD_BYTES:
            raise HTTPException(status_code=422, detail="分析答案过大")
        attempt.analysis_answers = answers
    if result_json is not None:
        result = _require_dict(result_json, "result_json")
        _check_result_limits(result)
        attempt.result_json = result
    attempt.updated_at = utcnow()


def save_attempt_progress(
    session: Session, user: User, attempt_id: int, data: dict
) -> ExperimentAttempt:
    attempt = get_attempt_or_404(session, attempt_id)
    require_attempt_owner(attempt, user)
    _apply_progress(
        attempt,
        parameter_values=data.get("parameter_values"),
        prediction_answers=data.get("prediction_answers"),
        observation_data=data.get("observation_data"),
        analysis_answers=data.get("analysis_answers"),
        result_json=data.get("result_json"),
    )
    session.add(attempt)
    session.commit()
    session.refresh(attempt)
    return attempt


def append_observation(
    session: Session, user: User, attempt_id: int, payload: dict
) -> ExperimentAttempt:
    attempt = get_attempt_or_404(session, attempt_id)
    require_attempt_owner(attempt, user)
    if attempt.status != "in_progress":
        raise HTTPException(status_code=409, detail="实验记录已提交，不能继续添加观察")
    obs = dict(attempt.observation_data or {})
    entries = list(obs.get("entries") or [])
    if len(entries) >= MAX_OBSERVATIONS:
        raise HTTPException(status_code=422, detail=f"观察记录不能超过 {MAX_OBSERVATIONS} 条")
    entry = {
        "index": len(entries) + 1,
        "label": str(payload.get("label") or "").strip()[:120],
        "note": str(payload.get("note") or "").strip()[:1000],
        "parameter_values": _require_dict(payload.get("parameter_values"), "parameter_values"),
        "outputs": _require_dict(payload.get("outputs"), "outputs"),
        "angle": payload.get("angle"),
        "sim_time": payload.get("sim_time"),
        "created_at": iso_utc(utcnow()),
    }
    entries.append(entry)
    obs["entries"] = entries
    if _json_bytes(obs) > MAX_OBSERVATION_BYTES:
        raise HTTPException(status_code=422, detail="观察记录过大")
    attempt.observation_data = obs
    attempt.updated_at = utcnow()
    session.add(attempt)
    session.commit()
    session.refresh(attempt)
    return attempt


def submit_attempt(
    session: Session, user: User, attempt_id: int, data: Optional[dict] = None
) -> ExperimentAttempt:
    attempt = get_attempt_or_404(session, attempt_id)
    require_attempt_owner(attempt, user)
    if attempt.status == "submitted":
        raise HTTPException(status_code=409, detail="实验记录已提交，请新建一次实验记录")
    # 提交时重新校验任务状态/截止/成员关系/次数，不能只在创建 attempt 时校验一次。
    task = None
    if attempt.teaching_task_id:
        task = session.get(TeachingTask, attempt.teaching_task_id)
        if task is None or task.task_type != "experiment":
            raise HTTPException(status_code=422, detail="关联的教学任务不存在或不是实验任务")
        offering = session.get(CourseOffering, task.offering_id)
        if offering is None:
            raise HTTPException(status_code=404, detail="教学班不存在")
        from app.services.teaching.offering import active_membership

        if active_membership(session, int(offering.id or 0), int(user.id or 0)) is None:
            raise HTTPException(status_code=403, detail="你未加入该教学班")
        if task.experiment_id != attempt.experiment_id:
            raise HTTPException(status_code=422, detail="关联的教学任务与本次实验不一致")
        if task.status != "published":
            raise HTTPException(status_code=409, detail="教学任务未发布或已关闭")
        now_check = utcnow()
        if task.start_at is not None and now_check < task.start_at:
            raise HTTPException(status_code=422, detail="教学任务尚未开始")
        if task.due_at is not None and now_check > task.due_at:
            raise HTTPException(status_code=409, detail="教学任务已截止")
        if task.max_attempts and task.max_attempts > 0:
            submitted_count = int(
                session.exec(
                    select(func.count())
                    .select_from(ExperimentAttempt)
                    .where(
                        ExperimentAttempt.user_id == user.id,
                        ExperimentAttempt.teaching_task_id == task.id,
                        ExperimentAttempt.status == "submitted",
                        ExperimentAttempt.id != attempt.id,
                    )
                ).one()
            )
            if submitted_count >= task.max_attempts:
                raise HTTPException(
                    status_code=409,
                    detail=f"已达到该任务允许的实验提交次数（{task.max_attempts} 次）",
                )
    payload = data or {}
    _apply_progress(
        attempt,
        parameter_values=payload.get("parameter_values"),
        prediction_answers=payload.get("prediction_answers"),
        observation_data=payload.get("observation_data"),
        analysis_answers=payload.get("analysis_answers"),
        result_json=payload.get("result_json"),
    )
    config = attempt.config_snapshot or {}
    _check_geometry_params(config, attempt.parameter_values or {})
    grade = auto_grade(config, attempt.prediction_answers or {}, attempt.analysis_answers or {})
    result = dict(attempt.result_json or {})
    result["auto_grade"] = grade
    # 自动评分只取客观题；若存在文字题，最终成绩仍由教师确认
    attempt.score = grade["score"]
    attempt.result_json = result
    attempt.status = "submitted"
    attempt.submitted_at = utcnow()
    attempt.updated_at = attempt.submitted_at
    session.add(attempt)
    session.flush()
    if task is not None:
        _attach_task_submission(session, attempt, task, config)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="提交冲突或已达到最大提交次数，请刷新后重试") from None
    session.refresh(attempt)
    return attempt


# ---------------------------------------------------------------------------
# 查询
# ---------------------------------------------------------------------------


def list_my_attempts(
    session: Session,
    user: User,
    *,
    status: Optional[str] = None,
    experiment_id: Optional[int] = None,
) -> list[dict]:
    statement = select(ExperimentAttempt).where(ExperimentAttempt.user_id == user.id)
    if status:
        statement = statement.where(ExperimentAttempt.status == status)
    if experiment_id:
        statement = statement.where(ExperimentAttempt.experiment_id == experiment_id)
    rows = list(
        session.exec(
            statement.order_by(ExperimentAttempt.id.desc())  # type: ignore[attr-defined]
        ).all()
    )
    result = []
    for row in rows:
        brief = attempt_payload(session, row, include_config=False, detail=False)
        brief["parameter_values"] = row.parameter_values or {}
        brief["result_summary"] = {
            "auto_score": (row.result_json or {}).get("auto_grade", {}).get("score"),
            "has_curve": bool((row.result_json or {}).get("curve")),
            "task_submission_id": (row.result_json or {}).get("task_submission_id"),
        }
        result.append(brief)
    return result


def list_experiment_attempts(session: Session, user: User, experiment_id: int) -> list[dict]:
    exp = get_experiment_or_404(session, experiment_id)
    if not can_manage_experiment(exp, user):
        raise HTTPException(status_code=403, detail="只有实验创建者或管理员可以查看全部记录")
    rows = list(
        session.exec(
            select(ExperimentAttempt)
            .where(ExperimentAttempt.experiment_id == experiment_id)
            .order_by(ExperimentAttempt.id.desc())  # type: ignore[attr-defined]
        ).all()
    )
    return [attempt_payload(session, row, include_config=False, detail=False) for row in rows]


def update_attempt_teacher_grade(
    session: Session, attempt_id: int, *, teacher_score: float, feedback: str
) -> None:
    attempt = session.get(ExperimentAttempt, attempt_id)
    if attempt is None:
        return
    attempt.teacher_score = round(float(teacher_score), 2)
    attempt.teacher_feedback = feedback or ""
    attempt.updated_at = utcnow()
    session.add(attempt)


__all__ = [
    "append_observation",
    "attempt_brief",
    "attempt_payload",
    "auto_grade",
    "can_view_attempt",
    "create_attempt",
    "get_attempt_or_404",
    "list_experiment_attempts",
    "list_my_attempts",
    "require_attempt_viewer",
    "save_attempt_progress",
    "submit_attempt",
    "update_attempt_teacher_grade",
]

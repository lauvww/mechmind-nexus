"""教学任务服务：创建/发布/关闭、学生任务中心、章节完成与测验任务作答。

任务类型：
- chapter：绑定一个课程知识点，学生明确提交后写 participation 完成并同步
  ``mm_knowledge_point_progress``（章节进度是个人长期记录，任务完成独立记录）；
- quiz：题目只关联现有 ``mm_quiz_item``，作答复用现有 ``assess.run_assessment``
  生成 ``mm_quiz_attempt``，提交记录通过 ``quiz_attempt_id`` 关联，不复制答案；
- assignment：工程作业，提交/批改在 :mod:`app.services.teaching.submission`。
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.core.time import iso_utc
from app.models import (
    GRADING_STATUSES,
    Asset3D,
    PARTICIPATION_STATUSES,
    TASK_STATUSES,
    TASK_TYPES,
    Course,
    Experiment,
    ExperimentAttempt,
    ExperimentKnowledgePoint,
    CourseOffering,
    CourseOfferingMember,
    CourseOfferingTeacher,
    KnowledgePoint,
    LearningResource,
    PointStatus,
    QuizAttempt,
    QuizItem,
    TeachingTask,
    TeachingTaskParticipation,
    TeachingTaskQuestion,
    TeachingTaskSubmission,
    User,
    utcnow,
)
from app.services.agents import progress as progress_service
from app.services.teaching.common import clean_datetime
from app.services.teaching.offering import (
    active_member_ids,
    active_membership,
    offering_payload,
)

# 有效任务状态（学生端可见：非 draft）
STUDENT_VISIBLE_TASK_STATUSES: tuple[str, ...] = ("published", "closed", "archived")


# ---------------------------------------------------------------------------
# 基础查询与序列化
# ---------------------------------------------------------------------------


def get_task_or_404(session: Session, task_id: int) -> TeachingTask:
    task = session.get(TeachingTask, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="教学任务不存在")
    return task


def _task_offering(session: Session, task: TeachingTask) -> CourseOffering:
    offering = session.get(CourseOffering, task.offering_id)
    if offering is None:
        raise HTTPException(status_code=404, detail="教学班不存在")
    return offering


def question_payload(row: TeachingTaskQuestion, item: Optional[QuizItem] = None, *, include_answer: bool = False) -> dict:
    payload = {
        "id": row.id,
        "task_id": row.task_id,
        "quiz_item_id": row.quiz_item_id,
        "points": row.points,
        "order_index": row.order_index,
    }
    if item is not None:
        payload.update(
            {
                "question_type": item.question_type,
                "stem": item.stem,
                "options": item.options or [],
                "difficulty": item.difficulty,
                "kp_id": item.kp_id,
            }
        )
        if include_answer:
            payload["answer"] = item.answer
            payload["explanation"] = item.explanation
            payload["rubric"] = item.rubric or []
    return payload


def task_questions(session: Session, task_id: int) -> list[TeachingTaskQuestion]:
    return list(
        session.exec(
            select(TeachingTaskQuestion)
            .where(TeachingTaskQuestion.task_id == task_id)
            .order_by(
                TeachingTaskQuestion.order_index.asc(),  # type: ignore[attr-defined]
                TeachingTaskQuestion.id.asc(),  # type: ignore[attr-defined]
            )
        ).all()
    )


def task_payload(
    session: Session,
    task: TeachingTask,
    *,
    include_questions: bool = True,
    include_answer: bool = False,
    include_stats: bool = False,
) -> dict:
    offering = session.get(CourseOffering, task.offering_id)
    course = session.get(Course, offering.course_id) if offering else None
    kp = session.get(KnowledgePoint, task.knowledge_point_id) if task.knowledge_point_id else None
    exp = session.get(Experiment, task.experiment_id) if task.experiment_id else None
    payload = {
        "id": task.id,
        "offering_id": task.offering_id,
        "offering_name": offering.name if offering else "",
        "course_uuid": course.course_uuid if course else "",
        "course_name": course.name if course else "",
        "task_type": task.task_type,
        "experiment_id": task.experiment_id,
        "experiment_title": exp.title if exp else "",
        "experiment_type": exp.experiment_type if exp else "",
        "title": task.title,
        "description": task.description,
        "knowledge_point_id": task.knowledge_point_id,
        "knowledge_point_title": kp.title if kp else "",
        "knowledge_point_code": kp.code if kp else "",
        "chapter_no": kp.chapter_no if kp else None,
        "start_at": iso_utc(task.start_at),
        "due_at": iso_utc(task.due_at),
        "status": task.status,
        "max_attempts": task.max_attempts,
        "total_points": task.total_points,
        "rubric_json": task.rubric_json or [],
        "allow_resubmission": bool(task.allow_resubmission),
        "created_by": task.created_by,
        "created_at": iso_utc(task.created_at),
        "updated_at": iso_utc(task.updated_at),
        "published_at": iso_utc(task.published_at),
    }
    rows = task_questions(session, int(task.id or 0))
    payload["question_count"] = len(rows)
    if include_questions and task.task_type == "quiz":
        item_ids = [row.quiz_item_id for row in rows]
        items = {
            int(item.id): item
            for item in session.exec(
                select(QuizItem).where(QuizItem.id.in_(item_ids))  # type: ignore[attr-defined]
            ).all()
            if item.id is not None
        } if item_ids else {}
        payload["questions"] = [
            question_payload(row, items.get(row.quiz_item_id), include_answer=include_answer)
            for row in rows
        ]
    if include_stats:
        payload["stats"] = task_stats(session, task)
    return payload


# ---------------------------------------------------------------------------
# 创建 / 更新 / 发布 / 关闭
# ---------------------------------------------------------------------------


def normalize_rubric(raw: Optional[list]) -> list[dict]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise HTTPException(status_code=422, detail="评分标准必须是数组")
    cleaned: list[dict] = []
    for index, row in enumerate(raw, start=1):
        if not isinstance(row, dict):
            raise HTTPException(status_code=422, detail="评分标准项目格式不正确")
        name = str(row.get("name") or row.get("item") or "").strip()
        if not name:
            raise HTTPException(status_code=422, detail=f"第 {index} 个评分项缺少名称")
        try:
            points = float(row.get("points", row.get("max_score", 0)) or 0)
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail=f"第 {index} 个评分项分值无效") from None
        if points <= 0:
            raise HTTPException(status_code=422, detail=f"第 {index} 个评分项分值必须大于 0")
        cleaned.append(
            {
                "name": name,
                "points": round(points, 4),
                "description": str(row.get("description") or "").strip(),
                "key_condition": str(
                    row.get("key_condition") or row.get("criteria") or ""
                ).strip(),
            }
        )
    return cleaned


def _normalize_questions(session: Session, course: Course, raw: Optional[list]) -> list[dict]:
    if not raw:
        return []
    if not isinstance(raw, list):
        raise HTTPException(status_code=422, detail="题目列表格式不正确")
    seen: set[int] = set()
    cleaned: list[dict] = []
    for index, row in enumerate(raw, start=1):
        if not isinstance(row, dict):
            raise HTTPException(status_code=422, detail="题目条目格式不正确")
        try:
            item_id = int(row.get("quiz_item_id"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail=f"第 {index} 题缺少有效 quiz_item_id") from None
        if item_id in seen:
            raise HTTPException(status_code=422, detail=f"题目 {item_id} 重复")
        seen.add(item_id)
        try:
            points = float(row.get("points", 1) or 0)
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail=f"第 {index} 题分值无效") from None
        if points <= 0:
            raise HTTPException(status_code=422, detail=f"第 {index} 题分值必须大于 0")
        item = session.get(QuizItem, item_id)
        if item is None:
            raise HTTPException(status_code=422, detail=f"题目 {item_id} 不存在")
        _assert_item_in_course(session, item, course)
        cleaned.append(
            {
                "quiz_item_id": item_id,
                "points": round(points, 4),
                "order_index": int(row.get("order_index") or index),
            }
        )
    cleaned.sort(key=lambda row: row["order_index"])
    return cleaned


def _assert_item_in_course(session: Session, item: QuizItem, course: Course) -> None:
    """题目必须属于本教学班课程（通过所属测验资源或知识点判断）。"""
    if item.resource_id is not None:
        resource = session.get(LearningResource, item.resource_id)
        if resource is not None:
            if resource.course_uuid != course.course_uuid:
                raise HTTPException(status_code=422, detail="题目不属于当前教学班课程")
            return
    if item.kp_id is not None:
        point = session.get(KnowledgePoint, item.kp_id)
        if point is not None and int(point.course_id) == int(course.id or 0):
            return
    raise HTTPException(status_code=422, detail="题目不属于当前教学班课程")


def _replace_questions(
    session: Session, task: TeachingTask, questions: list[dict]
) -> None:
    existing = task_questions(session, int(task.id or 0))
    for row in existing:
        session.delete(row)
    session.flush()
    for row in questions:
        session.add(
            TeachingTaskQuestion(
                task_id=int(task.id or 0),
                quiz_item_id=row["quiz_item_id"],
                points=row["points"],
                order_index=row["order_index"],
            )
        )


def create_task(
    session: Session,
    offering: CourseOffering,
    actor: User,
    *,
    task_type: str,
    title: str,
    description: str = "",
    knowledge_point_id: Optional[int] = None,
    experiment_id: Optional[int] = None,
    start_at=None,
    due_at=None,
    max_attempts: int = 1,
    total_points: Optional[float] = None,
    rubric_json: Optional[list] = None,
    allow_resubmission: bool = False,
    questions: Optional[list] = None,
) -> TeachingTask:
    if offering.status in ("completed", "archived"):
        raise HTTPException(status_code=409, detail="教学班已完成或归档，不能创建新任务")
    if task_type not in TASK_TYPES:
        raise HTTPException(status_code=422, detail=f"任务类型必须是 {'/'.join(TASK_TYPES)}")
    title = (title or "").strip()
    if not title:
        raise HTTPException(status_code=422, detail="任务标题不能为空")
    course = session.get(Course, offering.course_id)
    if course is None:
        raise HTTPException(status_code=404, detail="课程不存在")
    try:
        start = clean_datetime(start_at)
        due = clean_datetime(due_at)
    except ValueError:
        raise HTTPException(status_code=422, detail="时间格式无效") from None
    if start and due and due < start:
        raise HTTPException(status_code=422, detail="截止时间不能早于开始时间")
    if max_attempts is None or max_attempts < 0:
        raise HTTPException(status_code=422, detail="允许作答次数必须为非负整数")

    kp_id = knowledge_point_id
    cleaned_questions: list[dict] = []
    cleaned_rubric = normalize_rubric(rubric_json) if rubric_json is not None else []
    exp_id: Optional[int] = None
    if task_type == "experiment":
        if experiment_id is None:
            raise HTTPException(status_code=422, detail="实验任务必须选择已发布的虚拟实验")
        exp = session.get(Experiment, int(experiment_id))
        if exp is None or exp.status != "published":
            raise HTTPException(status_code=422, detail="虚拟实验不存在或未发布，不能布置为教学任务")
        asset = session.get(Asset3D, exp.asset_id)
        if asset is not None and asset.course_uuid and asset.course_uuid != course.course_uuid:
            raise HTTPException(status_code=422, detail="虚拟实验不属于当前教学班课程")
        if kp_id is None:
            primary_kp = session.exec(
                select(ExperimentKnowledgePoint)
                .where(ExperimentKnowledgePoint.experiment_id == exp.id)
                .order_by(ExperimentKnowledgePoint.is_primary.desc(), ExperimentKnowledgePoint.id.asc())  # type: ignore[attr-defined]
                .limit(1)
            ).first()
            if primary_kp is not None:
                point = session.get(KnowledgePoint, primary_kp.knowledge_point_id)
                if point is not None and int(point.course_id) == int(course.id or 0):
                    kp_id = point.id
        if kp_id is not None:
            point = session.get(KnowledgePoint, kp_id)
            if point is None or int(point.course_id) != int(course.id or 0):
                raise HTTPException(status_code=422, detail="知识点不属于当前课程")
        cleaned_questions = []
        if not cleaned_rubric:
            criteria = (exp.config_json or {}).get("evaluation", {}).get("criteria") or []
            weight_total = sum(float(c.get("weight", 0) or 0) for c in criteria if isinstance(c, dict))
            if weight_total > 0:
                cleaned_rubric = normalize_rubric([
                    {
                        "name": str(c.get("label") or c.get("key") or "评价项"),
                        "points": round(100.0 * float(c.get("weight", 0) or 0) / weight_total, 2),
                        "description": str(c.get("description") or ""),
                    }
                    for c in criteria
                    if isinstance(c, dict) and float(c.get("weight", 0) or 0) > 0
                ])
        if not cleaned_rubric:
            cleaned_rubric = normalize_rubric([
                {"name": "实验过程与参数操作", "points": 30, "description": "按步骤完成参数调节与机构观察"},
                {"name": "实验预测与数据分析", "points": 40, "description": "预测、数据读取与曲线分析正确"},
                {"name": "实验结论与报告", "points": 30, "description": "结论完整、表达清晰"},
            ])
        exp_id = int(exp.id or 0)
    elif experiment_id is not None:
        raise HTTPException(status_code=422, detail="只有实验任务可以关联 virtual experiment")
    if task_type == "chapter":
        if kp_id is None:
            raise HTTPException(status_code=422, detail="章节学习任务必须选择知识点")
        point = session.get(KnowledgePoint, kp_id)
        if point is None or int(point.course_id) != int(course.id or 0):
            raise HTTPException(status_code=422, detail="知识点不属于当前课程")
        if point.status != PointStatus.PUBLISHED:
            raise HTTPException(status_code=422, detail="只能选择已发布的知识点")
        cleaned_questions = []
        cleaned_rubric = []
    elif task_type == "quiz":
        kp_id = None
        cleaned_questions = _normalize_questions(session, course, questions)
        cleaned_rubric = []
    else:
        if kp_id is not None:
            point = session.get(KnowledgePoint, kp_id)
            if point is None or int(point.course_id) != int(course.id or 0):
                raise HTTPException(status_code=422, detail="知识点不属于当前课程")
        cleaned_questions = []
        if rubric_json is not None and not cleaned_rubric:
            raise HTTPException(status_code=422, detail="评分标准至少包含一个评分项")

    if total_points is None:
        if task_type == "quiz" and cleaned_questions:
            computed_total = sum(row["points"] for row in cleaned_questions)
        elif task_type in ("assignment", "experiment") and cleaned_rubric:
            computed_total = sum(row["points"] for row in cleaned_rubric)
        else:
            computed_total = 100.0
    else:
        computed_total = float(total_points)
    if computed_total <= 0:
        raise HTTPException(status_code=422, detail="任务满分必须大于 0")

    task = TeachingTask(
        offering_id=int(offering.id or 0),
        task_type=task_type,
        title=title,
        description=description or "",
        knowledge_point_id=kp_id,
        experiment_id=exp_id,
        start_at=start,
        due_at=due,
        status="draft",
        max_attempts=int(max_attempts),
        total_points=round(computed_total, 2),
        rubric_json=cleaned_rubric,
        allow_resubmission=bool(allow_resubmission),
        created_by=int(actor.id or 0),
    )
    session.add(task)
    session.flush()
    if task_type == "quiz":
        _replace_questions(session, task, cleaned_questions)
    session.commit()
    session.refresh(task)
    return task


def update_task(session: Session, task: TeachingTask, data: dict) -> TeachingTask:
    if task.status == "archived":
        raise HTTPException(status_code=409, detail="已归档任务不能编辑")
    offering = _task_offering(session, task)
    course = session.get(Course, offering.course_id)
    if course is None:
        raise HTTPException(status_code=404, detail="课程不存在")
    if "title" in data:
        title = (data.get("title") or "").strip()
        if not title:
            raise HTTPException(status_code=422, detail="任务标题不能为空")
        task.title = title
    if "description" in data and data["description"] is not None:
        task.description = str(data["description"])
    if "start_at" in data:
        try:
            task.start_at = clean_datetime(data["start_at"])
        except ValueError:
            raise HTTPException(status_code=422, detail="开始时间格式无效") from None
    if "due_at" in data:
        try:
            task.due_at = clean_datetime(data["due_at"])
        except ValueError:
            raise HTTPException(status_code=422, detail="截止时间格式无效") from None
    if task.start_at and task.due_at and task.due_at < task.start_at:
        raise HTTPException(status_code=422, detail="截止时间不能早于开始时间")
    if "max_attempts" in data and data["max_attempts"] is not None:
        if int(data["max_attempts"]) < 0:
            raise HTTPException(status_code=422, detail="允许作答次数必须为非负整数")
        task.max_attempts = int(data["max_attempts"])
    if "allow_resubmission" in data and data["allow_resubmission"] is not None:
        task.allow_resubmission = bool(data["allow_resubmission"])
    if "knowledge_point_id" in data and task.task_type in ("chapter", "assignment", "experiment"):
        kp_id = data["knowledge_point_id"]
        if kp_id is not None:
            point = session.get(KnowledgePoint, int(kp_id))
            if point is None or int(point.course_id) != int(course.id or 0):
                raise HTTPException(status_code=422, detail="知识点不属于当前课程")
        if task.task_type == "chapter" and kp_id is None:
            raise HTTPException(status_code=422, detail="章节学习任务必须选择知识点")
        task.knowledge_point_id = int(kp_id) if kp_id is not None else None
    if "rubric_json" in data and data["rubric_json"] is not None:
        if task.task_type in ("assignment", "experiment"):
            task.rubric_json = normalize_rubric(data["rubric_json"])
            if not task.rubric_json:
                raise HTTPException(status_code=422, detail="评分标准至少包含一个评分项")
            if not data.get("total_points") and sum(item["points"] for item in task.rubric_json) > 0:
                # 未显式提供 total_points 时按评分项分值合计同步满分
                task.total_points = round(sum(item["points"] for item in task.rubric_json), 2)
    if "total_points" in data and data["total_points"] is not None:
        value = float(data["total_points"])
        if value <= 0:
            raise HTTPException(status_code=422, detail="任务满分必须大于 0")
        task.total_points = round(value, 2)
    if "questions" in data and data["questions"] is not None:
        if task.task_type != "quiz":
            raise HTTPException(status_code=422, detail="只有测验任务可以设置题目")
        cleaned = _normalize_questions(session, course, data["questions"])
        existing_count = int(
            session.exec(
                select(func.count())
                .select_from(TeachingTaskSubmission)
                .where(TeachingTaskSubmission.task_id == task.id)
            ).one()
        )
        if existing_count > 0:
            raise HTTPException(status_code=409, detail="任务已有学生作答，不能更换题目")
        _replace_questions(session, task, cleaned)
        if not data.get("total_points") and cleaned:
            task.total_points = round(sum(row["points"] for row in cleaned), 2)
    if "experiment_id" in data and data["experiment_id"] is not None:
        if task.task_type != "experiment":
            raise HTTPException(status_code=422, detail="只有实验任务可以关联虚拟实验")
        exp = session.get(Experiment, int(data["experiment_id"]))
        if exp is None or exp.status != "published":
            raise HTTPException(status_code=422, detail="虚拟实验不存在或未发布")
        task.experiment_id = int(exp.id or 0)
    task.updated_at = utcnow()
    session.add(task)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="任务题目或数据冲突") from None
    session.refresh(task)
    return task


def publish_task(session: Session, task: TeachingTask) -> TeachingTask:
    if task.status != "draft":
        raise HTTPException(status_code=409, detail="只有草稿任务可以发布")
    offering = _task_offering(session, task)
    if offering.status in ("completed", "archived"):
        raise HTTPException(status_code=409, detail="教学班已完成或归档，不能发布新任务")
    course = session.get(Course, offering.course_id)
    if course is None:
        raise HTTPException(status_code=404, detail="课程不存在")
    if task.task_type == "chapter":
        if task.knowledge_point_id is None:
            raise HTTPException(status_code=422, detail="章节学习任务必须选择知识点")
        point = session.get(KnowledgePoint, task.knowledge_point_id)
        if point is None or int(point.course_id) != int(course.id or 0):
            raise HTTPException(status_code=422, detail="知识点不属于当前课程")
    elif task.task_type == "quiz":
        rows = task_questions(session, int(task.id or 0))
        if not rows:
            raise HTTPException(status_code=422, detail="测验任务至少需要一道题目")
        for row in rows:
            item = session.get(QuizItem, row.quiz_item_id)
            if item is None:
                raise HTTPException(status_code=422, detail="任务包含不存在的题目")
            _assert_item_in_course(session, item, course)
    elif task.task_type == "experiment":
        if task.experiment_id is None:
            raise HTTPException(status_code=422, detail="实验任务必须关联已发布的虚拟实验")
        exp = session.get(Experiment, task.experiment_id)
        if exp is None or exp.status != "published":
            raise HTTPException(status_code=422, detail="关联的虚拟实验不存在或已下架")
        from app.services.experiments.catalog import validate_for_asset

        report = validate_for_asset(session, exp.asset_id, exp.config_json or {}, require_ready=True)
        if not report["valid"]:
            raise HTTPException(status_code=422, detail="关联实验配置未通过校验：" + "；".join(report["errors"]))
        if task.total_points <= 0:
            raise HTTPException(status_code=422, detail="任务满分必须大于 0")
    else:
        if task.total_points <= 0:
            raise HTTPException(status_code=422, detail="任务满分必须大于 0")
    task.status = "published"
    task.published_at = utcnow()
    task.updated_at = utcnow()
    session.add(task)
    session.commit()
    session.refresh(task)
    return task


def close_task(session: Session, task: TeachingTask) -> TeachingTask:
    if task.status == "closed":
        return task
    if task.status not in ("published",):
        raise HTTPException(status_code=409, detail="只有已发布任务可以关闭")
    task.status = "closed"
    task.updated_at = utcnow()
    session.add(task)
    session.commit()
    session.refresh(task)
    return task


def archive_task(session: Session, task: TeachingTask) -> TeachingTask:
    task.status = "archived"
    task.updated_at = utcnow()
    session.add(task)
    session.commit()
    session.refresh(task)
    return task


def list_offering_tasks(
    session: Session,
    offering_id: int,
    *,
    task_type: Optional[str] = None,
    status: Optional[str] = None,
) -> list[dict]:
    statement = select(TeachingTask).where(TeachingTask.offering_id == offering_id)
    if task_type:
        statement = statement.where(TeachingTask.task_type == task_type)
    if status:
        statement = statement.where(TeachingTask.status == status)
    rows = list(
        session.exec(
            statement.order_by(TeachingTask.id.desc())  # type: ignore[attr-defined]
        ).all()
    )
    return [task_payload(session, row, include_stats=True) for row in rows]


# ---------------------------------------------------------------------------
# 学生任务中心
# ---------------------------------------------------------------------------


def _participation_map(
    session: Session, student_id: int, task_ids: list[int]
) -> dict[int, TeachingTaskParticipation]:
    if not task_ids:
        return {}
    rows = session.exec(
        select(TeachingTaskParticipation).where(
            TeachingTaskParticipation.student_id == student_id,
            TeachingTaskParticipation.task_id.in_(task_ids),  # type: ignore[attr-defined]
        )
    ).all()
    return {int(row.task_id): row for row in rows}


def _student_task_status(task: TeachingTask, participation: Optional[TeachingTaskParticipation]) -> str:
    if participation is not None:
        if participation.status == "completed":
            return "completed"
        if participation.status == "submitted":
            return "submitted"
        if participation.status == "in_progress":
            return "in_progress"
    due = task.due_at
    if due is not None and utcnow() > due and task.status == "published":
        return "pending"  # overdue is shown via overdue flag, still belongs to 待完成
    return "pending"


def _is_overdue(task: TeachingTask, participation: Optional[TeachingTaskParticipation]) -> bool:
    if task.due_at is None or task.status != "published":
        return False
    if participation is not None and participation.status in ("completed", "submitted"):
        return False
    return utcnow() > task.due_at


def _teacher_names(session: Session, offering_id: int) -> list[str]:
    rows = session.exec(
        select(CourseOfferingTeacher).where(
            CourseOfferingTeacher.offering_id == offering_id,
            CourseOfferingTeacher.is_active == True,  # noqa: E712
        )
    ).all()
    ids = [row.teacher_id for row in rows]
    if not ids:
        return []
    users = {
        int(u.id): u
        for u in session.exec(select(User).where(User.id.in_(ids))).all()  # type: ignore[attr-defined]
        if u.id is not None
    }
    return [users[i].username or users[i].email for i in ids if i in users]


def _student_task_payload(
    session: Session,
    task: TeachingTask,
    participation: Optional[TeachingTaskParticipation],
    *,
    student_id: int,
) -> dict:
    offering = session.get(CourseOffering, task.offering_id)
    course = session.get(Course, offering.course_id) if offering else None
    kp = session.get(KnowledgePoint, task.knowledge_point_id) if task.knowledge_point_id else None
    status = _student_task_status(task, participation)
    submission_count = int(
        session.exec(
            select(func.count())
            .select_from(TeachingTaskSubmission)
            .where(
                TeachingTaskSubmission.task_id == task.id,
                TeachingTaskSubmission.student_id == student_id,
            )
        ).one()
    )
    latest = session.exec(
        select(TeachingTaskSubmission)
        .where(
            TeachingTaskSubmission.task_id == task.id,
            TeachingTaskSubmission.student_id == student_id,
        )
        .order_by(TeachingTaskSubmission.submission_no.desc())  # type: ignore[attr-defined]
        .limit(1)
    ).first()
    exp = session.get(Experiment, task.experiment_id) if task.experiment_id else None
    return {
        "id": task.id,
        "offering_id": task.offering_id,
        "course_uuid": course.course_uuid if course else "",
        "course_name": course.name if course else "",
        "offering_name": offering.name if offering else "",
        "teacher_names": _teacher_names(session, task.offering_id),
        "task_type": task.task_type,
        "experiment_id": task.experiment_id,
        "experiment_title": exp.title if exp else "",
        "title": task.title,
        "description": task.description,
        "knowledge_point_id": task.knowledge_point_id,
        "knowledge_point_title": kp.title if kp else "",
        "chapter_no": kp.chapter_no if kp else None,
        "start_at": iso_utc(task.start_at),
        "due_at": iso_utc(task.due_at),
        "status": task.status,
        "total_points": task.total_points,
        "max_attempts": task.max_attempts,
        "allow_resubmission": bool(task.allow_resubmission),
        "question_count": int(
            session.exec(
                select(func.count())
                .select_from(TeachingTaskQuestion)
                .where(TeachingTaskQuestion.task_id == task.id)
            ).one()
        ) if task.task_type == "quiz" else 0,
        "student_status": status,
        "participation_status": participation.status if participation else "not_started",
        "started_at": iso_utc(participation.started_at) if participation else None,
        "submitted_at": iso_utc(participation.submitted_at) if participation else None,
        "completed_at": iso_utc(participation.completed_at) if participation else None,
        "overdue": _is_overdue(task, participation),
        "submission_count": submission_count,
        "latest_submission_id": latest.id if latest else None,
        "latest_grading_status": latest.grading_status if latest else None,
        "final_score": latest.final_score if latest and latest.grading_status == "graded" else None,
    }


def list_student_tasks(
    session: Session,
    student: User,
    *,
    status: Optional[str] = None,
    task_type: Optional[str] = None,
    offering_id: Optional[int] = None,
) -> list[dict]:
    memberships = session.exec(
        select(CourseOfferingMember).where(
            CourseOfferingMember.student_id == student.id,
            CourseOfferingMember.status == "active",
        )
    ).all()
    offering_ids = {row.offering_id for row in memberships}
    if offering_id is not None:
        if offering_id not in offering_ids:
            return []
        offering_ids = {offering_id}
    if not offering_ids:
        return []
    statement = select(TeachingTask).where(
        TeachingTask.offering_id.in_(list(offering_ids)),  # type: ignore[attr-defined]
        TeachingTask.status != "draft",
    )
    if task_type:
        statement = statement.where(TeachingTask.task_type == task_type)
    tasks = list(session.exec(statement).all())
    participation_map = _participation_map(
        session, int(student.id or 0), [int(t.id or 0) for t in tasks]
    )
    result = []
    for task in tasks:
        part = participation_map.get(int(task.id or 0))
        payload = _student_task_payload(session, task, part, student_id=int(student.id or 0))
        if status and status != "all":
            if status == "pending":
                if payload["student_status"] != "pending":
                    continue
            elif payload["student_status"] != status:
                continue
        result.append(payload)
    # 截止时间优先排序：有截止时间的在前，逾期/临近优先
    result.sort(
        key=lambda item: (
            item["student_status"] == "completed",
            item["due_at"] is None,
            item["due_at"] or "9999-12-31",
            -(int(item["id"] or 0)),
        )
    )
    return result


def student_task_detail(session: Session, student: User, task: TeachingTask) -> dict:
    offering = _task_offering(session, task)
    if active_membership(session, int(offering.id or 0), int(student.id or 0)) is None:
        raise HTTPException(status_code=403, detail="你未加入该教学班")
    if task.status == "draft":
        raise HTTPException(status_code=404, detail="教学任务不存在")
    part = session.exec(
        select(TeachingTaskParticipation).where(
            TeachingTaskParticipation.task_id == task.id,
            TeachingTaskParticipation.student_id == student.id,
        )
    ).first()
    payload = _student_task_payload(session, task, part, student_id=int(student.id or 0))
    payload["rubric_json"] = task.rubric_json or []
    if task.task_type == "quiz":
        rows = task_questions(session, int(task.id or 0))
        item_ids = [row.quiz_item_id for row in rows]
        items = {
            int(item.id): item
            for item in session.exec(
                select(QuizItem).where(QuizItem.id.in_(item_ids))  # type: ignore[attr-defined]
            ).all()
            if item.id is not None
        } if item_ids else {}
        payload["questions"] = [
            question_payload(row, items.get(row.quiz_item_id), include_answer=False)
            for row in rows
        ]
    submissions = list(
        session.exec(
            select(TeachingTaskSubmission)
            .where(
                TeachingTaskSubmission.task_id == task.id,
                TeachingTaskSubmission.student_id == student.id,
            )
            .order_by(TeachingTaskSubmission.submission_no.desc())  # type: ignore[attr-defined]
        ).all()
    )
    if task.task_type == "experiment":
        exp = session.get(Experiment, task.experiment_id) if task.experiment_id else None
        payload["experiment"] = {
            "id": exp.id if exp else None,
            "title": exp.title if exp else "",
            "experiment_type": exp.experiment_type if exp else "",
            "config_version": exp.config_version if exp else None,
            "status": exp.status if exp else "",
            "asset_id": exp.asset_id if exp else None,
            "goal": ((exp.config_json or {}).get("guide") or {}).get("goal", "") if exp else "",
        }
        attempts = list(
            session.exec(
                select(ExperimentAttempt)
                .where(
                    ExperimentAttempt.user_id == student.id,
                    ExperimentAttempt.teaching_task_id == task.id,
                )
                .order_by(ExperimentAttempt.id.desc())  # type: ignore[attr-defined]
            ).all()
        )
        payload["experiment_attempts"] = [
            {
                "id": row.id,
                "status": row.status,
                "score": row.score,
                "teacher_score": row.teacher_score,
                "experiment_version": row.experiment_version,
                "started_at": iso_utc(row.started_at),
                "submitted_at": iso_utc(row.submitted_at),
            }
            for row in attempts
        ]
    payload["submissions"] = [
        {
            "id": row.id,
            "submission_no": row.submission_no,
            "answer_text": row.answer_text,
            "attachment_refs": row.attachment_refs or [],
            "submitted_at": iso_utc(row.submitted_at),
            "grading_status": row.grading_status,
            "teacher_score_ratio": row.teacher_score_ratio,
            "final_score": row.final_score,
            "teacher_feedback": row.teacher_feedback,
            "rubric_result_json": row.rubric_result_json or {},
            "graded_at": iso_utc(row.graded_at),
            "quiz_attempt_id": row.quiz_attempt_id,
        }
        for row in submissions
    ]
    return payload


def _get_or_create_participation(
    session: Session, task_id: int, student_id: int
) -> TeachingTaskParticipation:
    row = session.exec(
        select(TeachingTaskParticipation).where(
            TeachingTaskParticipation.task_id == task_id,
            TeachingTaskParticipation.student_id == student_id,
        )
    ).first()
    if row is None:
        row = TeachingTaskParticipation(
            task_id=task_id, student_id=student_id, status="in_progress"
        )
        session.add(row)
    return row


def _check_task_open_for_student(task: TeachingTask) -> None:
    if task.status != "published":
        raise HTTPException(status_code=409, detail="教学任务未发布或已关闭")
    now = utcnow()
    if task.start_at is not None and now < task.start_at:
        raise HTTPException(status_code=422, detail="教学任务尚未开始")
    if task.due_at is not None and now > task.due_at:
        raise HTTPException(status_code=409, detail="教学任务已截止")


def start_task(session: Session, student: User, task: TeachingTask, *, commit: bool = True) -> dict:
    offering = _task_offering(session, task)
    if active_membership(session, int(offering.id or 0), int(student.id or 0)) is None:
        raise HTTPException(status_code=403, detail="你未加入该教学班")
    if task.status == "draft":
        raise HTTPException(status_code=404, detail="教学任务不存在")
    if task.status != "published":
        raise HTTPException(status_code=409, detail="教学任务已关闭")
    now = utcnow()
    if task.start_at is not None and now < task.start_at:
        raise HTTPException(status_code=422, detail="教学任务尚未开始")
    if task.due_at is not None and now > task.due_at:
        raise HTTPException(status_code=409, detail="教学任务已截止")
    row = _get_or_create_participation(session, int(task.id or 0), int(student.id or 0))
    if row.status in ("not_started", "in_progress"):
        row.status = "in_progress"
    if row.started_at is None:
        row.started_at = now
    row.updated_at = now
    session.add(row)
    if task.task_type == "chapter" and task.knowledge_point_id is not None:
        # 关联现有章节进度：进入任务时同样建立/刷新 in_progress
        progress_service.touch_progress(
            session, user_id=int(student.id or 0), point_id=int(task.knowledge_point_id), commit=False
        )
    if not commit:
        session.flush()
        return {"status": row.status}
    session.commit()
    session.refresh(row)
    return _student_task_payload(session, task, row, student_id=int(student.id or 0))


def complete_chapter_task(session: Session, student: User, task: TeachingTask) -> dict:
    if task.task_type != "chapter":
        raise HTTPException(status_code=422, detail="只有章节学习任务可以标记完成")
    offering = _task_offering(session, task)
    if active_membership(session, int(offering.id or 0), int(student.id or 0)) is None:
        raise HTTPException(status_code=403, detail="你未加入该教学班")
    if task.knowledge_point_id is None:
        raise HTTPException(status_code=422, detail="章节任务未关联知识点")
    _check_task_open_for_student(task)
    now = utcnow()
    row = _get_or_create_participation(session, int(task.id or 0), int(student.id or 0))
    if row.status != "completed":
        row.status = "completed"
        row.started_at = row.started_at or now
        row.submitted_at = now
        row.completed_at = now
        row.updated_at = now
        session.add(row)
        # 关联现有章节进度：明确提交章节任务时同步完成本章
        progress_service.complete_progress(
            session, user_id=int(student.id or 0), point_id=int(task.knowledge_point_id), commit=False
        )
        progress_service.sync_path_steps_completed(
            session, user_id=int(student.id or 0), point_id=int(task.knowledge_point_id), commit=False
        )
        session.commit()
        session.refresh(row)
    return _student_task_payload(session, task, row, student_id=int(student.id or 0))


def submit_quiz_task(
    session: Session,
    student: User,
    task: TeachingTask,
    *,
    answers: list[dict],
) -> dict:
    """学生完成测验任务：复用现有 Assess 流程并按任务题目统计。"""
    if task.task_type != "quiz":
        raise HTTPException(status_code=422, detail="该任务不是测验任务")
    offering = _task_offering(session, task)
    if active_membership(session, int(offering.id or 0), int(student.id or 0)) is None:
        raise HTTPException(status_code=403, detail="你未加入该教学班")
    if task.status != "published":
        raise HTTPException(status_code=409, detail="教学任务未发布或已关闭")
    now = utcnow()
    if task.start_at is not None and now < task.start_at:
        raise HTTPException(status_code=422, detail="教学任务尚未开始")
    if task.due_at is not None and now > task.due_at:
        raise HTTPException(status_code=409, detail="教学任务已截止")
    q_rows = task_questions(session, int(task.id or 0))
    if not q_rows:
        raise HTTPException(status_code=422, detail="测验任务没有题目")
    task_item_ids = {row.quiz_item_id for row in q_rows}
    existing_count = int(
        session.exec(
            select(func.count())
            .select_from(TeachingTaskSubmission)
            .where(
                TeachingTaskSubmission.task_id == task.id,
                TeachingTaskSubmission.student_id == student.id,
            )
        ).one()
    )
    if task.max_attempts and existing_count >= task.max_attempts:
        raise HTTPException(status_code=409, detail="已达到该任务允许的最大作答次数")
    given: dict[int, str] = {}
    for answer in answers:
        try:
            item_id = int(answer.get("quiz_item_id"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="题目 id 无效") from None
        if item_id not in task_item_ids:
            raise HTTPException(status_code=422, detail=f"题目 {item_id} 不属于该教学任务")
        if item_id in given:
            raise HTTPException(status_code=422, detail="同一题不能在一次提交里重复作答")
        given[item_id] = str(answer.get("answer") or "")
    # 未作答的题目按空答案提交，由现有评分流程记为错误
    normalized_answers = [
        {"quiz_item_id": row.quiz_item_id, "answer": given.get(row.quiz_item_id, "")}
        for row in q_rows
    ]
    offering = session.get(CourseOffering, task.offering_id)
    course = session.get(Course, offering.course_id) if offering else None
    if course is None:
        raise HTTPException(status_code=404, detail="课程不存在")
    # 先在事务内占用 (task_id, student_id, submission_no)，用唯一约束挡住并发重复提交；
    # 占位失败时不执行评分，避免产生没有任务提交记录的孤儿 QuizAttempt/错题/掌握度。
    placeholder = TeachingTaskSubmission(
        task_id=int(task.id or 0),
        student_id=int(student.id or 0),
        submission_no=existing_count + 1,
        answer_text="",
        attachment_refs=[],
        submitted_at=now,
        grading_status="graded",
        teacher_score_ratio=None,
        final_score=0.0,
        rubric_result_json={"source": "auto_quiz"},
        teacher_feedback="",
        graded_at=now,
        quiz_attempt_id=None,
    )
    session.add(placeholder)
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="提交冲突或已达到最大作答次数，请刷新后重试") from None
    from app.services.agents import assess as assess_agent

    result = assess_agent.run_assessment(
        session,
        user_id=int(student.id or 0),
        course_uuid=course.course_uuid,
        resource_id=None,
        answers=normalized_answers,
        allow_unapproved=True,
    )
    attempt_id = result.get("attempt_id")
    if not attempt_id:
        session.delete(placeholder)
        session.commit()
        return result
    attempt = session.get(QuizAttempt, int(attempt_id))
    if attempt is None:
        raise HTTPException(status_code=404, detail="作答记录不存在")
    total_points = float(task.total_points or 0) or sum(row.points for row in q_rows) or 100.0
    # 任务测验按每题分值加权计算任务得分比例（现有 Assess 流程按题目等权批改，
    # 逐题评分结果已保存在 attempt.details 中，这里只汇总加权，不复制答案）。
    point_map = {row.quiz_item_id: float(row.points) for row in q_rows}
    question_total = sum(point_map.values()) or 1.0
    earned = 0.0
    for detail in attempt.details or []:
        try:
            item_id = int(detail.get("quiz_item_id"))
        except (TypeError, ValueError):
            continue
        earned += float(detail.get("score") or 0.0) * point_map.get(item_id, 0.0)
    weighted_ratio = round(max(0.0, min(1.0, earned / question_total)), 4)
    attempt.score = weighted_ratio
    session.add(attempt)
    final_score = round(weighted_ratio * total_points, 2)
    result["score"] = weighted_ratio
    result["final_score"] = final_score
    submission = session.get(TeachingTaskSubmission, placeholder.id)
    if submission is None:
        raise HTTPException(status_code=409, detail="任务提交记录冲突，请重试")
    submission.final_score = final_score
    submission.rubric_result_json = {"source": "auto_quiz", "score_ratio": attempt.score}
    submission.quiz_attempt_id = attempt.id
    submission.graded_at = now
    session.add(submission)
    session.flush()
    part = _get_or_create_participation(session, int(task.id or 0), int(student.id or 0))
    part.status = "completed"
    part.started_at = part.started_at or now
    part.submitted_at = now
    part.completed_at = now
    part.updated_at = now
    session.add(part)
    session.commit()
    session.refresh(submission)
    refreshed = _student_task_payload(
        session, task, part, student_id=int(student.id or 0)
    )
    result["submission"] = {
        "id": submission.id,
        "submission_no": submission.submission_no,
        "final_score": submission.final_score,
        "quiz_attempt_id": submission.quiz_attempt_id,
        "grading_status": submission.grading_status,
    }
    result["task"] = refreshed
    return result


# ---------------------------------------------------------------------------
# 任务统计（只统计当前 effective 教学班成员）
# ---------------------------------------------------------------------------


def _latest_submissions_by_student(
    session: Session, task_id: int, student_ids: list[int]
) -> dict[int, TeachingTaskSubmission]:
    if not student_ids:
        return {}
    rows = list(
        session.exec(
            select(TeachingTaskSubmission)
            .where(
                TeachingTaskSubmission.task_id == task_id,
                TeachingTaskSubmission.student_id.in_(student_ids),  # type: ignore[attr-defined]
            )
            .order_by(
                TeachingTaskSubmission.submission_no.asc(),  # type: ignore[attr-defined]
                TeachingTaskSubmission.id.asc(),  # type: ignore[attr-defined]
            )
        ).all()
    )
    latest: dict[int, TeachingTaskSubmission] = {}
    for row in rows:
        latest[row.student_id] = row
    return latest


def task_stats(session: Session, task: TeachingTask) -> dict:
    member_ids = active_member_ids(session, task.offering_id)
    users = {
        int(u.id): u
        for u in session.exec(
            select(User).where(User.id.in_(member_ids))  # type: ignore[attr-defined]
        ).all()
        if u.id is not None
    } if member_ids else {}
    participations = {
        int(row.student_id): row
        for row in session.exec(
            select(TeachingTaskParticipation).where(
                TeachingTaskParticipation.task_id == task.id,
                TeachingTaskParticipation.student_id.in_(member_ids),  # type: ignore[attr-defined]
            )
        ).all()
    } if member_ids else {}
    latest_subs = _latest_submissions_by_student(session, int(task.id or 0), member_ids)
    now = utcnow()
    due_passed = task.due_at is not None and now > task.due_at
    students: list[dict] = []
    completed = submitted = not_submitted = overdue = in_progress = 0
    graded = 0
    pending_grading = 0
    scores: list[float] = []
    for student_id in member_ids:
        user = users.get(student_id)
        part = participations.get(student_id)
        sub = latest_subs.get(student_id)
        status = part.status if part else "not_started"
        has_submitted = bool(
            (part is not None and part.status in ("submitted", "completed"))
            or (part is not None and part.submitted_at is not None)
            or sub is not None
        )
        is_completed = part is not None and part.status == "completed"
        if task.task_type == "chapter" and is_completed:
            has_submitted = True
        is_overdue = bool(
            task.status == "published"
            and due_passed
            and not is_completed
            and (part is None or part.submitted_at is None)
            and sub is None
        )
        # 已提交待批改（assignment 且最新提交未批改）
        submission_grading = sub.grading_status if sub else None
        if task.task_type in ("assignment", "experiment") and sub is not None and sub.grading_status != "graded":
            pending_grading += 1
        if is_completed:
            completed += 1
        if has_submitted:
            submitted += 1
        else:
            not_submitted += 1
        if status == "in_progress":
            in_progress += 1
        if is_overdue:
            overdue += 1
        if task.task_type in ("assignment", "experiment") and is_completed:
            graded += 1
        elif task.task_type not in ("assignment", "experiment") and sub is not None and sub.grading_status == "graded":
            graded += 1
        if sub is not None and sub.final_score is not None and sub.grading_status == "graded":
            if task.total_points:
                scores.append(float(sub.final_score) / float(task.total_points))
        students.append(
            {
                "student_id": student_id,
                "username": user.username if user else "",
                "email": user.email if user else "",
                "participation_status": status,
                "started_at": iso_utc(part.started_at) if part else None,
                "submitted_at": iso_utc(part.submitted_at) if part else None,
                "completed_at": iso_utc(part.completed_at) if part else None,
                "submission_count": int(
                    session.exec(
                        select(func.count())
                        .select_from(TeachingTaskSubmission)
                        .where(
                            TeachingTaskSubmission.task_id == task.id,
                            TeachingTaskSubmission.student_id == student_id,
                        )
                    ).one()
                ),
                "latest_submission_id": sub.id if sub else None,
                "grading_status": submission_grading,
                "final_score": sub.final_score if sub and sub.grading_status == "graded" else None,
                "total_points": task.total_points,
                "overdue": is_overdue,
            }
        )
    expected = len(member_ids)
    return {
        "task_id": task.id,
        "task_type": task.task_type,
        "status": task.status,
        "expected": expected,
        "completed": completed,
        "submitted": submitted,
        "not_submitted": not_submitted,
        "in_progress": in_progress,
        "overdue": overdue,
        "graded": graded,
        "pending_grading": pending_grading,
        "completion_rate": round(completed / expected, 4) if expected else 0.0,
        "submission_rate": round(submitted / expected, 4) if expected else 0.0,
        "avg_score_ratio": round(sum(scores) / len(scores), 4) if scores else None,
        "students": students,
    }


__all__ = [
    "STUDENT_VISIBLE_TASK_STATUSES",
    "archive_task",
    "close_task",
    "complete_chapter_task",
    "create_task",
    "get_task_or_404",
    "list_offering_tasks",
    "list_student_tasks",
    "normalize_rubric",
    "publish_task",
    "start_task",
    "student_task_detail",
    "submit_quiz_task",
    "task_payload",
    "task_questions",
    "task_stats",
    "update_task",
]

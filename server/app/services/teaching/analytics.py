"""班级学习分析服务。

口径：
- **只统计当前教学班成员**（``mm_course_offering_member.status='active'``），
  不混入其他教学班或已移除学生的数据；
- **只使用当前教学班下的教学任务、作答记录与提交记录**（章节任务参与、
  测验任务最新 QuizAttempt、工程作业教师最终确认的评分）；
- **不使用** ``mm_mastery_record``（学生个人跨场景长期掌握度）计算班级成绩；
- 未提交任务不计入平均分分母，平均分只统计有效提交，无数据显示空/None。
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func
from sqlmodel import Session, select

from app.core.time import iso_utc
from app.models import (
    Course,
    CourseOffering,
    CourseOfferingMember,
    KnowledgePoint,
    QuizAttempt,
    QuizItem,
    TeachingTask,
    TeachingTaskParticipation,
    TeachingTaskQuestion,
    TeachingTaskSubmission,
    User,
    utcnow,
)
from app.services.teaching.offering import active_member_ids
from app.services.teaching.task import task_questions, task_stats


def _active_members(session: Session, offering_id: int) -> list[User]:
    ids = active_member_ids(session, offering_id)
    if not ids:
        return []
    rows = session.exec(select(User).where(User.id.in_(ids))).all()  # type: ignore[attr-defined]
    by_id = {int(row.id): row for row in rows if row.id is not None}
    return [by_id[i] for i in ids if i in by_id]


def _tasks(session: Session, offering_id: int, *, include_draft: bool = False) -> list[TeachingTask]:
    statement = select(TeachingTask).where(TeachingTask.offering_id == offering_id)
    if not include_draft:
        statement = statement.where(TeachingTask.status != "draft")
    return list(
        session.exec(statement.order_by(TeachingTask.id.asc())).all()  # type: ignore[attr-defined]
    )


def _latest_submissions(
    session: Session, task_ids: list[int], member_ids: list[int]
) -> dict[int, dict[int, TeachingTaskSubmission]]:
    result: dict[int, dict[int, TeachingTaskSubmission]] = {task_id: {} for task_id in task_ids}
    if not task_ids or not member_ids:
        return result
    rows = list(
        session.exec(
            select(TeachingTaskSubmission)
            .where(
                TeachingTaskSubmission.task_id.in_(task_ids),  # type: ignore[attr-defined]
                TeachingTaskSubmission.student_id.in_(member_ids),  # type: ignore[attr-defined]
            )
            .order_by(
                TeachingTaskSubmission.submission_no.asc(),  # type: ignore[attr-defined]
                TeachingTaskSubmission.id.asc(),  # type: ignore[attr-defined]
            )
        ).all()
    )
    for row in rows:
        result.setdefault(row.task_id, {})[row.student_id] = row
    return result


def _attempt_map(session: Session, submissions: list[TeachingTaskSubmission]) -> dict[int, QuizAttempt]:
    ids = [row.quiz_attempt_id for row in submissions if row.quiz_attempt_id is not None]
    if not ids:
        return {}
    rows = session.exec(
        select(QuizAttempt).where(QuizAttempt.id.in_(ids))  # type: ignore[attr-defined]
    ).all()
    return {int(row.id): row for row in rows if row.id is not None}


def _kp_info(session: Session, kp_ids: set[int]) -> dict[int, dict]:
    if not kp_ids:
        return {}
    points = session.exec(
        select(KnowledgePoint).where(KnowledgePoint.id.in_(list(kp_ids)))  # type: ignore[attr-defined]
    ).all()
    course_ids = {int(p.course_id) for p in points}
    courses = {
        int(c.id): c
        for c in session.exec(select(Course).where(Course.id.in_(list(course_ids)))).all()  # type: ignore[attr-defined]
        if c.id is not None
    } if course_ids else {}
    result: dict[int, dict] = {}
    for point in points:
        if point.id is None:
            continue
        course = courses.get(int(point.course_id))
        result[int(point.id)] = {
            "kp_id": point.id,
            "kp_code": point.code,
            "kp_title": point.title,
            "chapter_no": point.chapter_no,
            "course_uuid": course.course_uuid if course else "",
            "course_name": course.name if course else "",
        }
    return result


# ---------------------------------------------------------------------------
# 班级概览
# ---------------------------------------------------------------------------


def offering_analytics_overview(session: Session, offering: CourseOffering) -> dict:
    member_ids = active_member_ids(session, int(offering.id or 0))
    tasks = list(
        session.exec(
            select(TeachingTask).where(TeachingTask.offering_id == offering.id)
        ).all()
    )
    active_tasks = [t for t in tasks if t.status != "draft"]
    published_tasks = [t for t in tasks if t.status == "published"]
    assignment_task_ids = [
        int(t.id or 0) for t in tasks if t.task_type in ("assignment", "experiment")
    ]
    pending_grading = 0
    if assignment_task_ids and member_ids:
        latest = _latest_submissions(session, assignment_task_ids, member_ids)
        for task_id, by_student in latest.items():
            for sub in by_student.values():
                if sub.grading_status != "graded":
                    pending_grading += 1
    return {
        "offering_id": offering.id,
        "member_count": len(member_ids),
        "task_count": len(active_tasks),
        "published_task_count": len(published_tasks),
        "draft_task_count": sum(1 for t in tasks if t.status == "draft"),
        "pending_grading_count": pending_grading,
        "chapter_task_count": sum(1 for t in active_tasks if t.task_type == "chapter"),
        "quiz_task_count": sum(1 for t in active_tasks if t.task_type == "quiz"),
        "assignment_task_count": sum(1 for t in active_tasks if t.task_type == "assignment"),
        "experiment_task_count": sum(1 for t in active_tasks if t.task_type == "experiment"),
    }


# ---------------------------------------------------------------------------
# 教学任务统计
# ---------------------------------------------------------------------------


def offering_task_analytics(session: Session, offering: CourseOffering) -> dict:
    tasks = _tasks(session, int(offering.id or 0))
    rows = []
    expected_total = 0
    completed_total = 0
    submitted_total = 0
    for task in tasks:
        stats = task_stats(session, task)
        expected_total += stats["expected"]
        completed_total += stats["completed"]
        submitted_total += stats["submitted"]
        rows.append(
            {
                "task_id": task.id,
                "title": task.title,
                "task_type": task.task_type,
                "status": task.status,
                "start_at": iso_utc(task.start_at),
                "due_at": iso_utc(task.due_at),
                "total_points": task.total_points,
                "stats": stats,
            }
        )
    return {
        "offering_id": offering.id,
        "tasks": rows,
        "summary": {
            "task_count": len(tasks),
            "expected_total": expected_total,
            "completed_total": completed_total,
            "submitted_total": submitted_total,
            "completion_rate": round(completed_total / expected_total, 4)
            if expected_total
            else 0.0,
        },
    }


# ---------------------------------------------------------------------------
# 测验分析
# ---------------------------------------------------------------------------


def _question_analysis(
    session: Session,
    task: TeachingTask,
    submissions: list[TeachingTaskSubmission],
) -> dict:
    rows = task_questions(session, int(task.id or 0))
    item_ids = [row.quiz_item_id for row in rows]
    items = {
        int(item.id): item
        for item in session.exec(
            select(QuizItem).where(QuizItem.id.in_(item_ids))  # type: ignore[attr-defined]
        ).all()
        if item.id is not None
    } if item_ids else {}
    attempts = [a for a in _attempt_map(session, submissions).values()]
    questions: list[dict] = []
    high_error: list[dict] = []
    for row in rows:
        item = items.get(row.quiz_item_id)
        details: list[dict] = []
        for attempt in attempts:
            for detail in attempt.details or []:
                if int(detail.get("quiz_item_id") or 0) == row.quiz_item_id:
                    details.append(detail)
        answered = len(details)
        correct_count = sum(
            1
            for d in details
            if bool(d.get("correct")) and float(d.get("score") or 0) >= 0.999
        )
        correct_flag_count = sum(1 for d in details if bool(d.get("correct")))
        correct_rate = round(correct_count / answered, 4) if answered else None
        wrong_options: Counter[str] = Counter()
        option_distribution: Counter[str] = Counter()
        matched_counter: Counter[str] = Counter()
        missing_counter: Counter[str] = Counter()
        for detail in details:
            answer_text = str(detail.get("answer") or "").strip() or "（未作答）"
            option_distribution[answer_text] += 1
            full = bool(detail.get("correct")) and float(detail.get("score") or 0) >= 0.999
            if not full:
                wrong_options[answer_text] += 1
            for point in detail.get("matched_points") or []:
                matched_counter[str(point)] += 1
            for point in detail.get("missing_points") or []:
                missing_counter[str(point)] += 1
        rubric_matched = [
            {"point": point, "count": count}
            for point, count in matched_counter.most_common()
        ]
        rubric_missing = [
            {"point": point, "count": count}
            for point, count in missing_counter.most_common()
        ]
        question_payload = {
            "quiz_item_id": row.quiz_item_id,
            "order_index": row.order_index,
            "points": row.points,
            "stem": item.stem if item else "",
            "question_type": item.question_type if item else "",
            "options": item.options or [] if item else [],
            "kp_id": item.kp_id if item else None,
            "answered_count": answered,
            "correct_count": correct_count,
            "correct_flag_count": correct_flag_count,
            "correct_rate": correct_rate,
            "wrong_option_distribution": [
                {"answer": answer, "count": count}
                for answer, count in wrong_options.most_common()
            ],
            "option_distribution": [
                {"answer": answer, "count": count}
                for answer, count in option_distribution.most_common()
            ],
            "rubric_matched_points": rubric_matched,
            "rubric_missing_points": rubric_missing,
            "has_rubric_feedback": bool(rubric_matched or rubric_missing),
        }
        questions.append(question_payload)
        if correct_rate is not None and correct_rate < 0.6:
            high_error.append({**question_payload, "task_id": task.id, "task_title": task.title})
    return {
        "questions": questions,
        "high_error_questions": high_error,
    }


def offering_quiz_analytics(session: Session, offering: CourseOffering) -> dict:
    member_ids = active_member_ids(session, int(offering.id or 0))
    members = {int(m.id): m for m in _active_members(session, int(offering.id or 0))}
    tasks = [t for t in _tasks(session, int(offering.id or 0)) if t.task_type == "quiz"]
    if not tasks or not member_ids:
        return {"offering_id": offering.id, "quizzes": [], "high_error_questions": []}
    latest = _latest_submissions(
        session, [int(t.id or 0) for t in tasks], member_ids
    )
    quizzes: list[dict] = []
    all_high_error: list[dict] = []
    for task in tasks:
        task_id = int(task.id or 0)
        by_student = latest.get(task_id, {})
        submissions = [row for row in by_student.values() if row.quiz_attempt_id is not None]
        attempt_map = _attempt_map(session, submissions)
        scores: list[float] = []
        points_scores: list[float] = []
        buckets = [
            {"label": "0-59", "min": 0.0, "max": 0.6, "count": 0},
            {"label": "60-69", "min": 0.6, "max": 0.7, "count": 0},
            {"label": "70-79", "min": 0.7, "max": 0.8, "count": 0},
            {"label": "80-89", "min": 0.8, "max": 0.9, "count": 0},
            {"label": "90-100", "min": 0.9, "max": 1.0001, "count": 0},
        ]
        student_scores: list[dict] = []
        for student_id in member_ids:
            sub = by_student.get(student_id)
            attempt = attempt_map.get(int(sub.quiz_attempt_id)) if sub and sub.quiz_attempt_id else None
            user = members.get(student_id)
            entry = {
                "student_id": student_id,
                "username": user.username if user else "",
                "email": user.email if user else "",
                "attempt_id": attempt.id if attempt else None,
                "score_ratio": float(attempt.score) if attempt else None,
                "final_score": float(sub.final_score) if sub and sub.final_score is not None else None,
                "submitted_at": iso_utc(sub.submitted_at) if sub else None,
            }
            student_scores.append(entry)
            if attempt is not None:
                ratio = max(0.0, min(1.0, float(attempt.score)))
                scores.append(ratio)
                if sub and sub.final_score is not None:
                    points_scores.append(float(sub.final_score))
                for bucket in buckets:
                    if bucket["min"] <= ratio < bucket["max"]:
                        bucket["count"] += 1
                        break
        question_stats = _question_analysis(session, task, submissions)
        high_error = question_stats["high_error_questions"]
        for item in high_error:
            all_high_error.append({**item, "task_id": task.id, "task_title": task.title})
        quizzes.append(
            {
                "task_id": task.id,
                "title": task.title,
                "status": task.status,
                "total_points": task.total_points,
                "attempt_count": len(scores),
                "expected_count": len(member_ids),
                "avg_score_ratio": round(sum(scores) / len(scores), 4) if scores else None,
                "avg_final_score": round(sum(points_scores) / len(points_scores), 2)
                if points_scores
                else None,
                "max_score_ratio": round(max(scores), 4) if scores else None,
                "min_score_ratio": round(min(scores), 4) if scores else None,
                "score_distribution": buckets,
                "students": student_scores,
                "questions": question_stats["questions"],
                "high_error_questions": high_error,
            }
        )
    all_high_error.sort(key=lambda row: (row.get("correct_rate") if row.get("correct_rate") is not None else 1.0))
    return {
        "offering_id": offering.id,
        "quizzes": quizzes,
        "high_error_questions": all_high_error,
        "has_data": any(q["attempt_count"] > 0 for q in quizzes),
    }


# ---------------------------------------------------------------------------
# 知识点分析
# ---------------------------------------------------------------------------


def offering_knowledge_analytics(session: Session, offering: CourseOffering) -> dict:
    member_ids = active_member_ids(session, int(offering.id or 0))
    members = {int(m.id): m for m in _active_members(session, int(offering.id or 0))}
    tasks = _tasks(session, int(offering.id or 0))
    if not tasks or not member_ids:
        return {
            "offering_id": offering.id,
            "knowledge_points": [],
            "weak_points": [],
            "focus_chapters": [],
            "student_differences": [],
            "has_data": False,
        }
    stats: dict[int, dict] = {}

    def entry(kp_id: int) -> dict:
        return stats.setdefault(
            kp_id,
            {
                "chapter_task_count": 0,
                "chapter_expected": 0,
                "chapter_completed": 0,
                "assignment_count": 0,
                "assignment_ratio_sum": 0.0,
                "correct_count": 0,
                "full_correct_count": 0,
                "answered_count": 0,
                "score_sum": 0.0,
            },
        )

    task_ids = [int(t.id or 0) for t in tasks]
    latest = _latest_submissions(session, task_ids, member_ids)
    participation_rows = list(
        session.exec(
            select(TeachingTaskParticipation).where(
                TeachingTaskParticipation.task_id.in_(task_ids),  # type: ignore[attr-defined]
                TeachingTaskParticipation.student_id.in_(member_ids),  # type: ignore[attr-defined]
            )
        ).all()
    ) if task_ids and member_ids else []
    participation_map = {
        (row.task_id, row.student_id): row for row in participation_rows
    }

    # 学生个体差异辅助
    student_weak_kp: dict[int, set[int]] = {sid: set() for sid in member_ids}
    student_score_sum: dict[int, float] = {sid: 0.0 for sid in member_ids}
    student_score_count: dict[int, int] = {sid: 0 for sid in member_ids}
    student_completed: dict[int, int] = {sid: 0 for sid in member_ids}

    for task in tasks:
        task_id = int(task.id or 0)
        if task.task_type == "chapter" and task.knowledge_point_id is not None:
            kp_id = int(task.knowledge_point_id)
            item = entry(kp_id)
            item["chapter_task_count"] += 1
            item["chapter_expected"] += len(member_ids)
            for sid in member_ids:
                part = participation_map.get((task_id, sid))
                if part is not None and part.status == "completed":
                    item["chapter_completed"] += 1
                    student_completed[sid] += 1
        elif task.task_type == "assignment" and task.knowledge_point_id is not None:
            kp_id = int(task.knowledge_point_id)
            item = entry(kp_id)
            for sid in member_ids:
                part = participation_map.get((task_id, sid))
                if part is not None and part.status == "completed":
                    student_completed[sid] += 1
                sub = latest.get(task_id, {}).get(sid)
                if sub is None or sub.grading_status != "graded" or sub.final_score is None:
                    continue
                total = float(task.total_points or 0) or 1.0
                ratio = max(0.0, min(1.0, float(sub.final_score) / total))
                item["assignment_count"] += 1
                item["assignment_ratio_sum"] += ratio
                item["answered_count"] += 1
                item["score_sum"] += ratio
                if ratio >= 0.6:
                    item["correct_count"] += 1
                if ratio >= 0.999:
                    item["full_correct_count"] += 1
                else:
                    student_weak_kp[sid].add(kp_id)
                student_score_sum[sid] += ratio
                student_score_count[sid] += 1
        elif task.task_type == "quiz":
            by_student = latest.get(task_id, {})
            submissions = [row for row in by_student.values() if row.quiz_attempt_id is not None]
            attempt_map = _attempt_map(session, submissions)
            rows = task_questions(session, task_id)
            item_ids = [row.quiz_item_id for row in rows]
            items = {
                int(i.id): i
                for i in session.exec(
                    select(QuizItem).where(QuizItem.id.in_(item_ids))  # type: ignore[attr-defined]
                ).all()
                if i.id is not None
            } if item_ids else {}
            # 以题目 id 反查 kp
            for sid in member_ids:
                part = participation_map.get((task_id, sid))
                if part is not None and part.status == "completed":
                    student_completed[sid] += 1
                sub = by_student.get(sid)
                if sub is None or sub.quiz_attempt_id is None:
                    continue
                attempt = attempt_map.get(int(sub.quiz_attempt_id))
                if attempt is None:
                    continue
                if attempt.score is not None:
                    student_score_sum[sid] += max(0.0, min(1.0, float(attempt.score)))
                    student_score_count[sid] += 1
                for detail in attempt.details or []:
                    item_id = int(detail.get("quiz_item_id") or 0)
                    quiz_item = items.get(item_id)
                    if quiz_item is None:
                        quiz_item = session.get(QuizItem, item_id)
                    if quiz_item is None or quiz_item.kp_id is None:
                        continue
                    kp_id = int(quiz_item.kp_id)
                    item = entry(kp_id)
                    ratio = max(0.0, min(1.0, float(detail.get("score") or 0)))
                    correct = bool(detail.get("correct"))
                    full = correct and ratio >= 0.999
                    item["answered_count"] += 1
                    item["score_sum"] += ratio
                    if correct:
                        item["correct_count"] += 1
                    if full:
                        item["full_correct_count"] += 1
                    else:
                        student_weak_kp[sid].add(kp_id)

    kp_info = _kp_info(session, set(stats.keys()))
    knowledge_points: list[dict] = []
    for kp_id, item in stats.items():
        info = kp_info.get(kp_id, {})
        answered = item["answered_count"]
        accuracy = round(item["correct_count"] / answered, 4) if answered else None
        avg_ratio = round(item["score_sum"] / answered, 4) if answered else None
        chapter_rate = (
            round(item["chapter_completed"] / item["chapter_expected"], 4)
            if item["chapter_expected"]
            else None
        )
        assignment_avg = (
            round(item["assignment_ratio_sum"] / item["assignment_count"], 4)
            if item["assignment_count"]
            else None
        )
        weak = False
        if answered and ((accuracy is not None and accuracy < 0.6) or (avg_ratio is not None and avg_ratio < 0.6)):
            weak = True
        if chapter_rate is not None and chapter_rate < 0.6:
            weak = True
        knowledge_points.append(
            {
                **info,
                "kp_id": kp_id,
                "chapter_task_count": item["chapter_task_count"],
                "chapter_expected": item["chapter_expected"],
                "chapter_completed": item["chapter_completed"],
                "chapter_completion_rate": chapter_rate,
                "quiz_and_assignment_answered": answered,
                "correct_count": item["correct_count"],
                "full_correct_count": item["full_correct_count"],
                "accuracy": accuracy,
                "avg_score_ratio": avg_ratio,
                "assignment_count": item["assignment_count"],
                "assignment_avg_ratio": assignment_avg,
                "weak": weak,
            }
        )
    knowledge_points.sort(
        key=lambda row: (
            row["chapter_no"] if row.get("chapter_no") is not None else 10**6,
            row["kp_id"],
        )
    )
    weak_points = [row for row in knowledge_points if row["weak"]]
    weak_points.sort(
        key=lambda row: (
            row["avg_score_ratio"] if row["avg_score_ratio"] is not None else 1.0,
            row["chapter_completion_rate"] if row["chapter_completion_rate"] is not None else 1.0,
            row["accuracy"] if row["accuracy"] is not None else 1.0,
        )
    )
    focus_chapters: list[dict] = []
    for row in weak_points[:5]:
        reasons: list[str] = []
        if row["accuracy"] is not None and row["accuracy"] < 0.6:
            reasons.append(f"测验正确率 {row['accuracy'] * 100:.0f}%")
        if row["avg_score_ratio"] is not None and row["avg_score_ratio"] < 0.6:
            reasons.append(f"平均得分率 {row['avg_score_ratio'] * 100:.0f}%")
        if row["chapter_completion_rate"] is not None and row["chapter_completion_rate"] < 0.6:
            reasons.append(f"章节任务完成率 {row['chapter_completion_rate'] * 100:.0f}%")
        focus_chapters.append(
            {
                "kp_id": row["kp_id"],
                "kp_title": row.get("kp_title", ""),
                "kp_code": row.get("kp_code", ""),
                "chapter_no": row.get("chapter_no"),
                "course_uuid": row.get("course_uuid", ""),
                "reasons": reasons,
                "reason": "；".join(reasons),
            }
        )
    student_differences: list[dict] = []
    expected_tasks = len(tasks)
    for sid in member_ids:
        user = members.get(sid)
        count = student_score_count.get(sid, 0)
        weak_ids = sorted(student_weak_kp.get(sid, set()))
        student_differences.append(
            {
                "student_id": sid,
                "username": user.username if user else "",
                "email": user.email if user else "",
                "completed_tasks": student_completed.get(sid, 0),
                "expected_tasks": expected_tasks,
                "completion_rate": round(student_completed.get(sid, 0) / expected_tasks, 4)
                if expected_tasks
                else 0.0,
                "graded_work_count": count,
                "avg_score_ratio": round(student_score_sum[sid] / count, 4) if count else None,
                "weak_kp_ids": weak_ids,
                "weak_kp_titles": [
                    kp_info.get(kp_id, {}).get("kp_title", "") for kp_id in weak_ids
                ],
            }
        )
    has_data = any(row["quiz_and_assignment_answered"] > 0 or row["chapter_completed"] > 0 for row in knowledge_points)
    return {
        "offering_id": offering.id,
        "knowledge_points": knowledge_points,
        "weak_points": weak_points,
        "focus_chapters": focus_chapters,
        "student_differences": student_differences,
        "has_data": has_data,
    }


# ---------------------------------------------------------------------------
# 学生个人在本教学班的表现
# ---------------------------------------------------------------------------


def offering_student_performance(
    session: Session, offering: CourseOffering, student_id: int
) -> dict:
    membership = session.exec(
        select(CourseOfferingMember).where(
            CourseOfferingMember.offering_id == offering.id,
            CourseOfferingMember.student_id == student_id,
            CourseOfferingMember.status == "active",
        )
    ).first()
    if membership is None:
        raise HTTPException(status_code=404, detail="该学生不在当前教学班")
    student = session.get(User, student_id)
    if student is None:
        raise HTTPException(status_code=404, detail="学生不存在")
    tasks = _tasks(session, int(offering.id or 0))
    task_ids = [int(t.id or 0) for t in tasks]
    latest = _latest_submissions(session, task_ids, [student_id])
    participations = {
        row.task_id: row
        for row in session.exec(
            select(TeachingTaskParticipation).where(
                TeachingTaskParticipation.student_id == student_id,
                TeachingTaskParticipation.task_id.in_(task_ids),  # type: ignore[attr-defined]
            )
        ).all()
    } if task_ids else {}
    task_rows: list[dict] = []
    completed = 0
    scores: list[float] = []
    kp_stats: dict[int, dict] = {}

    def kp_entry(kp_id: int) -> dict:
        return kp_stats.setdefault(kp_id, {"answered": 0, "correct": 0, "score_sum": 0.0})

    for task in tasks:
        part = participations.get(int(task.id or 0))
        sub = latest.get(int(task.id or 0), {}).get(student_id)
        status = part.status if part else "not_started"
        if status == "completed":
            completed += 1
        score_ratio = None
        if task.task_type == "quiz" and sub is not None and sub.quiz_attempt_id is not None:
            attempt = session.get(QuizAttempt, sub.quiz_attempt_id)
            if attempt is not None:
                score_ratio = float(attempt.score)
                scores.append(score_ratio)
                for detail in attempt.details or []:
                    item = session.get(QuizItem, int(detail.get("quiz_item_id") or 0))
                    if item is None or item.kp_id is None:
                        continue
                    e = kp_entry(int(item.kp_id))
                    ratio = max(0.0, min(1.0, float(detail.get("score") or 0)))
                    e["answered"] += 1
                    e["score_sum"] += ratio
                    if bool(detail.get("correct")):
                        e["correct"] += 1
        elif task.task_type == "quiz" and sub is not None and sub.final_score is not None:
            ratio = float(sub.final_score) / (float(task.total_points or 0) or 1.0)
            score_ratio = round(ratio, 4)
            scores.append(score_ratio)
        elif (
            task.task_type == "assignment"
            and sub is not None
            and sub.grading_status == "graded"
            and sub.final_score is not None
        ):
            ratio = float(sub.final_score) / (float(task.total_points or 0) or 1.0)
            score_ratio = round(ratio, 4)
            scores.append(score_ratio)
            if task.knowledge_point_id is not None:
                e = kp_entry(int(task.knowledge_point_id))
                e["answered"] += 1
                e["score_sum"] += ratio
                if ratio >= 0.6:
                    e["correct"] += 1
        task_rows.append(
            {
                "task_id": task.id,
                "title": task.title,
                "task_type": task.task_type,
                "status": task.status,
                "total_points": task.total_points,
                "due_at": iso_utc(task.due_at),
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
                "grading_status": sub.grading_status if sub else None,
                "final_score": sub.final_score if sub and sub.grading_status == "graded" else None,
                "score_ratio": score_ratio,
            }
        )
    kp_info = _kp_info(session, set(kp_stats.keys()))
    knowledge_points = []
    for kp_id, item in kp_stats.items():
        answered = item["answered"]
        knowledge_points.append(
            {
                **kp_info.get(kp_id, {}),
                "kp_id": kp_id,
                "answered": answered,
                "correct": item["correct"],
                "accuracy": round(item["correct"] / answered, 4) if answered else None,
                "avg_score_ratio": round(item["score_sum"] / answered, 4) if answered else None,
            }
        )
    return {
        "offering_id": offering.id,
        "student": {
            "id": student.id,
            "username": student.username,
            "email": student.email,
        },
        "membership": {
            "enrollment_source": membership.enrollment_source,
            "enrolled_at": iso_utc(membership.enrolled_at),
        },
        "summary": {
            "expected_tasks": len(tasks),
            "completed_tasks": completed,
            "completion_rate": round(completed / len(tasks), 4) if tasks else 0.0,
            "avg_score_ratio": round(sum(scores) / len(scores), 4) if scores else None,
            "graded_work_count": len(scores),
        },
        "tasks": task_rows,
        "knowledge_points": knowledge_points,
    }


__all__ = [
    "offering_analytics_overview",
    "offering_knowledge_analytics",
    "offering_quiz_analytics",
    "offering_student_performance",
    "offering_task_analytics",
]

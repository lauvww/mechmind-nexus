"""学生错题本与复习中心服务。

错题来源严格限定为**有评分结果的真实作答**（``QuizAttempt`` 的逐题 details）：
- 客观题答错、主观题未达到完整得分（存在缺失要点）才收录；
- 同一学生同一道题只有一条 ``mm_wrong_question``，重复答错累加 wrong_count；
- 连续两次完整答对进入 ``mastered``；已掌握后再次答错回到 ``reviewing``；
- 历史作答不覆盖，详情/历史记录从原始 QuizAttempt 按 quiz_item_id 读取；
- 重新练习复用现有 Assess 评分流程（新建 QuizAttempt，不覆盖历史）。
"""

from __future__ import annotations

from datetime import datetime, time
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func
from sqlmodel import Session, select

from app.core.time import iso_utc
from app.models import (
    ChunkKnowledgePoint,
    Course,
    KnowledgeChunk,
    KnowledgePoint,
    LearningResource,
    QuizAttempt,
    QuizItem,
    User,
    UserRole,
    WrongQuestion,
    utcnow,
)

# 完整答对需要的得分比例阈值（与评分结果 ratio 对齐）
FULL_SCORE_RATIO = 0.999
# 连续完整答对达到该次数后标记为已掌握
MASTERED_STREAK = 2


# ---------------------------------------------------------------------------
# 自动归档（由 assess.run_assessment 在每次批改后调用）
# ---------------------------------------------------------------------------


def _is_fully_correct(detail: dict, item: QuizItem) -> bool:
    ratio = float(detail.get("score") or 0.0)
    # 完整答对以现有评分结果为准：correct 为真且得分为满分比例。
    # 主观题未达满分（包括存在遗漏要点）都不算完整答对。
    return bool(detail.get("correct")) and ratio >= FULL_SCORE_RATIO


def record_attempt(session: Session, attempt: QuizAttempt) -> list[int]:
    """根据一次作答的逐题评分结果更新错题记录，返回受影响错题 id 列表。"""
    if attempt.id is None:
        session.flush()
    affected: list[int] = []
    now = utcnow()
    seen_items: set[int] = set()
    for detail in attempt.details or []:
        try:
            item_id = int(detail.get("quiz_item_id"))
        except (TypeError, ValueError):
            continue
        if item_id in seen_items:
            continue
        seen_items.add(item_id)
        item = session.get(QuizItem, item_id)
        if item is None:
            continue
        # 只允许属于本次作答资源/课程有效测验的题目进入错题本，避免历史脏数据继续扩散。
        if item.resource_id is None:
            continue
        if attempt.resource_id is not None and int(item.resource_id) != int(attempt.resource_id):
            continue
        fully_correct = _is_fully_correct(detail, item)
        row = session.exec(
            select(WrongQuestion).where(
                WrongQuestion.user_id == attempt.user_id,
                WrongQuestion.quiz_item_id == item_id,
            )
        ).first()
        if not fully_correct:
            if row is None:
                row = WrongQuestion(
                    user_id=attempt.user_id,
                    quiz_item_id=item_id,
                    first_wrong_attempt_id=attempt.id,
                    latest_wrong_attempt_id=attempt.id,
                    wrong_count=1,
                    consecutive_correct_count=0,
                    review_status="new",
                    first_wrong_at=now,
                    last_wrong_at=now,
                    last_reviewed_at=now,
                    mastered_at=None,
                    updated_at=now,
                )
            else:
                row.wrong_count = int(row.wrong_count or 0) + 1
                row.consecutive_correct_count = 0
                row.review_status = "reviewing"
                row.latest_wrong_attempt_id = attempt.id
                row.last_wrong_at = now
                row.last_reviewed_at = now
                # 再次答错：清除已掌握时间（历史错误次数与首次错误记录保留）
                row.mastered_at = None
                row.updated_at = now
            session.add(row)
            session.flush()
            affected.append(int(row.id or 0))
        else:
            if row is None:
                # 正确作答不新建错题
                continue
            row.consecutive_correct_count = int(row.consecutive_correct_count or 0) + 1
            row.last_reviewed_at = now
            row.updated_at = now
            if row.consecutive_correct_count >= MASTERED_STREAK:
                row.review_status = "mastered"
                if row.mastered_at is None:
                    row.mastered_at = now
            else:
                row.review_status = "reviewing"
            session.add(row)
            session.flush()
            affected.append(int(row.id or 0))
    return affected


# ---------------------------------------------------------------------------
# 查询辅助
# ---------------------------------------------------------------------------


def get_wrong_question_or_404(session: Session, wrong_id: int) -> WrongQuestion:
    row = session.get(WrongQuestion, wrong_id)
    if row is None:
        raise HTTPException(status_code=404, detail="错题记录不存在")
    return row


def _require_owner(row: WrongQuestion, viewer_id: int) -> None:
    if int(row.user_id) != int(viewer_id):
        raise HTTPException(status_code=403, detail="无权访问其他学生的错题本")


def _attempt_details_for_items(
    session: Session, user_id: int, item_ids: Optional[set[int]] = None
) -> dict[int, list[tuple[QuizAttempt, dict]]]:
    """按 quiz_item_id 聚合本用户的历史作答（新的在前）。"""
    attempts = list(
        session.exec(
            select(QuizAttempt)
            .where(QuizAttempt.user_id == user_id)
            .order_by(QuizAttempt.id.desc())  # type: ignore[attr-defined]
        ).all()
    )
    result: dict[int, list[tuple[QuizAttempt, dict]]] = {}
    for attempt in attempts:
        for detail in attempt.details or []:
            try:
                item_id = int(detail.get("quiz_item_id"))
            except (TypeError, ValueError):
                continue
            if item_ids is not None and item_id not in item_ids:
                continue
            result.setdefault(item_id, []).append((attempt, detail))
    return result


def _item_context(
    session: Session, items: dict[int, QuizItem]
) -> tuple[dict[int, KnowledgePoint], dict[int, Course], dict[int, LearningResource]]:
    kp_ids = {int(item.kp_id) for item in items.values() if item.kp_id is not None}
    points = {
        int(kp.id): kp
        for kp in session.exec(
            select(KnowledgePoint).where(KnowledgePoint.id.in_(kp_ids))  # type: ignore[attr-defined]
        ).all()
        if kp.id is not None
    } if kp_ids else {}
    course_ids = {int(kp.course_id) for kp in points.values()}
    courses_by_id = {
        int(c.id): c
        for c in session.exec(
            select(Course).where(Course.id.in_(course_ids))  # type: ignore[attr-defined]
        ).all()
        if c.id is not None
    } if course_ids else {}
    resource_ids = {int(item.resource_id) for item in items.values() if item.resource_id is not None}
    resources = {
        int(r.id): r
        for r in session.exec(
            select(LearningResource).where(LearningResource.id.in_(resource_ids))  # type: ignore[attr-defined]
        ).all()
        if r.id is not None
    } if resource_ids else {}
    return points, courses_by_id, resources


def _resolve_course_and_kp(
    item: QuizItem,
    points: dict[int, KnowledgePoint],
    courses_by_id: dict[int, Course],
    resources: dict[int, LearningResource],
    courses_by_uuid: dict[str, Course],
) -> tuple[Optional[Course], Optional[KnowledgePoint]]:
    point = points.get(int(item.kp_id)) if item.kp_id is not None else None
    course: Optional[Course] = None
    if item.resource_id is not None:
        resource = resources.get(int(item.resource_id))
        if resource is not None and resource.course_uuid:
            course = courses_by_uuid.get(resource.course_uuid)
    if course is None and point is not None:
        course = courses_by_id.get(int(point.course_id))
    return course, point


def _detail_brief(detail: dict) -> dict:
    return {
        "answer": detail.get("answer", ""),
        "score": detail.get("score", 0.0),
        "correct": bool(detail.get("correct")),
        "feedback": detail.get("feedback", ""),
        "matched_points": detail.get("matched_points") or [],
        "missing_points": detail.get("missing_points") or [],
        "degraded": bool(detail.get("degraded")),
    }


def _parse_time_bound(value: Optional[str], *, end: bool = False) -> Optional[datetime]:
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    if len(text) == 10:
        try:
            day = datetime.fromisoformat(text).date()
        except ValueError:
            raise HTTPException(status_code=422, detail="时间筛选格式无效") from None
        return datetime.combine(day, time.max if end else time.min)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(status_code=422, detail="时间筛选格式无效") from None
    if parsed.tzinfo is not None:
        from datetime import timezone

        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def wrong_state_payload(row: WrongQuestion) -> dict:
    return {
        "id": row.id,
        "quiz_item_id": row.quiz_item_id,
        "wrong_count": row.wrong_count,
        "consecutive_correct_count": row.consecutive_correct_count,
        "review_status": row.review_status,
        "first_wrong_at": iso_utc(row.first_wrong_at),
        "last_wrong_at": iso_utc(row.last_wrong_at),
        "last_reviewed_at": iso_utc(row.last_reviewed_at),
        "mastered_at": iso_utc(row.mastered_at),
        "updated_at": iso_utc(row.updated_at),
    }


# ---------------------------------------------------------------------------
# 错题列表 / 详情 / 历史 / 重新练习
# ---------------------------------------------------------------------------


def list_wrong_questions(
    session: Session,
    user_id: int,
    *,
    course_uuid: Optional[str] = None,
    kp_id: Optional[int] = None,
    question_type: Optional[str] = None,
    review_status: Optional[str] = None,
    wrong_since: Optional[str] = None,
    wrong_until: Optional[str] = None,
    sort: str = "recent",
) -> dict:
    rows = list(
        session.exec(
            select(WrongQuestion).where(WrongQuestion.user_id == user_id)
        ).all()
    )
    item_ids = {row.quiz_item_id for row in rows}
    items = {
        int(item.id): item
        for item in session.exec(
            select(QuizItem).where(QuizItem.id.in_(item_ids))  # type: ignore[attr-defined]
        ).all()
        if item.id is not None
    } if item_ids else {}
    points, courses_by_id, resources = _item_context(session, items)
    all_courses = {
        c.course_uuid: c
        for c in session.exec(select(Course)).all()
    }
    history_index = _attempt_details_for_items(session, user_id, item_ids)

    enriched: list[dict] = []
    course_options: dict[str, str] = {}
    kp_options: dict[int, dict] = {}
    question_type_options: set[str] = set()
    for row in rows:
        item = items.get(row.quiz_item_id)
        if item is None:
            continue
        course, point = _resolve_course_and_kp(item, points, courses_by_id, resources, all_courses)
        history = history_index.get(row.quiz_item_id, [])
        latest_attempt, latest_detail = history[0] if history else (None, {})
        if course is not None:
            course_options[course.course_uuid] = course.name
        if point is not None:
            kp_options[int(point.id or 0)] = {
                "kp_id": point.id,
                "title": point.title,
                "code": point.code,
            }
        question_type_options.add(item.question_type)
        enriched.append(
            {
                "id": row.id,
                "quiz_item_id": row.quiz_item_id,
                "stem": item.stem,
                "question_type": item.question_type,
                "options": item.options or [],
                "course_uuid": course.course_uuid if course else "",
                "course_name": course.name if course else "",
                "kp_id": point.id if point else None,
                "kp_title": point.title if point else "",
                "kp_code": point.code if point else "",
                "chapter_no": point.chapter_no if point else None,
                "wrong_count": row.wrong_count,
                "consecutive_correct_count": row.consecutive_correct_count,
                "review_status": row.review_status,
                "first_wrong_at": iso_utc(row.first_wrong_at),
                "last_wrong_at": iso_utc(row.last_wrong_at),
                "last_reviewed_at": iso_utc(row.last_reviewed_at),
                "mastered_at": iso_utc(row.mastered_at),
                "latest_attempt_id": latest_attempt.id if latest_attempt else None,
                "latest_answer": latest_detail.get("answer", ""),
                "latest_score": latest_detail.get("score"),
                "latest_correct": bool(latest_detail.get("correct")),
                "latest_feedback": latest_detail.get("feedback", ""),
                "latest_matched_points": latest_detail.get("matched_points") or [],
                "latest_missing_points": latest_detail.get("missing_points") or [],
            }
        )
    stats = {
        "total": len(enriched),
        "new": sum(1 for row in enriched if row["review_status"] == "new"),
        "reviewing": sum(1 for row in enriched if row["review_status"] == "reviewing"),
        "mastered": sum(1 for row in enriched if row["review_status"] == "mastered"),
        "knowledge_point_count": len(
            {row["kp_id"] for row in enriched if row["kp_id"] is not None}
        ),
    }
    filters_payload = {
        "courses": [
            {"course_uuid": uuid, "course_name": name}
            for uuid, name in sorted(course_options.items(), key=lambda item: item[1])
        ],
        "knowledge_points": sorted(
            kp_options.values(), key=lambda item: (item["code"] or "", item["title"])
        ),
        "question_types": sorted(question_type_options),
    }
    since = _parse_time_bound(wrong_since)
    until = _parse_time_bound(wrong_until, end=True)
    filtered: list[dict] = []
    for row in enriched:
        if course_uuid and row["course_uuid"] != course_uuid:
            continue
        if kp_id is not None and int(row["kp_id"] or -1) != int(kp_id):
            continue
        if question_type and row["question_type"] != question_type:
            continue
        if review_status and row["review_status"] != review_status:
            continue
        # 时间筛选按最近错误时间（解析为 naive UTC 后比较，避免 ISO 字符串小数位误差）
        last_wrong = row["last_wrong_at"]
        if last_wrong and (since is not None or until is not None):
            try:
                last_dt = datetime.fromisoformat(str(last_wrong).replace("Z", "+00:00")).replace(
                    tzinfo=None
                )
            except ValueError:
                last_dt = None
            if last_dt is not None:
                if since is not None and last_dt < since:
                    continue
                if until is not None and last_dt > until:
                    continue
        filtered.append(row)
    if sort == "wrong_count":
        filtered.sort(key=lambda row: (-int(row["wrong_count"] or 0), -int(row["id"] or 0)))
    elif sort == "status":
        order = {"new": 0, "reviewing": 1, "mastered": 2}
        filtered.sort(key=lambda row: (order.get(row["review_status"], 9), -int(row["id"] or 0)))
    else:
        filtered.sort(key=lambda row: (row["last_wrong_at"] or "", int(row["id"] or 0)), reverse=True)
    return {
        "count": len(filtered),
        "stats": stats,
        "filters": filters_payload,
        "items": filtered,
    }


def _history_for_item(
    session: Session, user_id: int, item_id: int
) -> list[dict]:
    index = _attempt_details_for_items(session, user_id, {item_id})
    history: list[dict] = []
    for attempt, detail in index.get(item_id, []):
        history.append(
            {
                "attempt_id": attempt.id,
                "created_at": iso_utc(attempt.created_at),
                "answer": detail.get("answer", ""),
                "score": detail.get("score", 0.0),
                "correct": bool(detail.get("correct")),
                "fully_correct": _is_fully_correct(
                    detail, session.get(QuizItem, item_id) or QuizItem(
                        question_type=str(detail.get("question_type") or ""),
                        answer="", explanation="",
                    )
                ),
                "matched_points": detail.get("matched_points") or [],
                "missing_points": detail.get("missing_points") or [],
                "feedback": detail.get("feedback", ""),
                "explanation": detail.get("explanation", ""),
                "degraded": bool(detail.get("degraded")),
                "attempt_score": attempt.score,
                "attempt_total": attempt.total,
            }
        )
    return history




def _ensure_item_readable(session: Session, viewer_id: int, item: QuizItem) -> LearningResource:
    """错题详情/重练前的题目可见性校验：必须是已审核测验下的题目。"""
    if item.resource_id is None:
        raise HTTPException(status_code=404, detail="原题目已不存在")
    resource = session.get(LearningResource, item.resource_id)
    if resource is None or resource.resource_type != "quiz":
        raise HTTPException(status_code=404, detail="原题目已不存在")
    viewer = session.get(User, viewer_id)
    if viewer is not None and viewer.role == UserRole.STUDENT and resource.status != "approved":
        raise HTTPException(status_code=404, detail="原题目已不存在")
    return resource


def wrong_question_detail(session: Session, viewer_id: int, wrong_id: int) -> dict:
    row = get_wrong_question_or_404(session, wrong_id)
    _require_owner(row, viewer_id)
    item = session.get(QuizItem, row.quiz_item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="原题目已不存在")
    _ensure_item_readable(session, viewer_id, item)
    points, courses_by_id, resources = _item_context(session, {row.quiz_item_id: item})
    all_courses = {c.course_uuid: c for c in session.exec(select(Course)).all()}
    course, point = _resolve_course_and_kp(item, points, courses_by_id, resources, all_courses)
    history = _history_for_item(session, viewer_id, row.quiz_item_id)
    latest_attempt, latest_detail = None, {}
    if row.latest_wrong_attempt_id is not None:
        latest_attempt = session.get(QuizAttempt, row.latest_wrong_attempt_id)
        if latest_attempt is not None:
            for detail in latest_attempt.details or []:
                if int(detail.get("quiz_item_id") or 0) == row.quiz_item_id:
                    latest_detail = detail
                    break
    if not latest_detail and history:
        # 兜底：取最近一次含该题的作答
        from app.core.time import iso_utc as _iso

        latest_detail = {
            "answer": history[0]["answer"],
            "score": history[0]["score"],
            "correct": history[0]["correct"],
            "feedback": history[0]["feedback"],
            "matched_points": history[0]["matched_points"],
            "missing_points": history[0]["missing_points"],
            "explanation": history[0].get("explanation", ""),
        }
    excerpts: list[dict] = []
    if point is not None:
        chunks = list(
            session.exec(
                select(KnowledgeChunk)
                .join(ChunkKnowledgePoint, ChunkKnowledgePoint.chunk_id == KnowledgeChunk.id)
                .where(
                    ChunkKnowledgePoint.kp_id == point.id,
                    ChunkKnowledgePoint.relation_type == "core",
                    KnowledgeChunk.status == "published",
                    KnowledgeChunk.quality_status == "approved",
                )
                .order_by(
                    ChunkKnowledgePoint.order_index.asc(),  # type: ignore[attr-defined]
                    ChunkKnowledgePoint.chunk_id.asc(),  # type: ignore[attr-defined]
                )
                .limit(3)
            ).all()
        )
        for chunk in chunks:
            excerpts.append(
                {
                    "title": chunk.title or "知识点内容",
                    "excerpt": (chunk.content or "")[:500],
                }
            )
    return {
        **wrong_state_payload(row),
        "question": {
            "quiz_item_id": item.id,
            "stem": item.stem,
            "question_type": item.question_type,
            "options": item.options or [],
            "difficulty": item.difficulty,
            "correct_answer": item.answer,
            "reference_answer": item.answer,
            "explanation": item.explanation,
            "rubric": item.rubric or [],
            "resource_id": item.resource_id,
        },
        "course": {
            "course_uuid": course.course_uuid if course else "",
            "course_name": course.name if course else "",
        },
        "knowledge_point": {
            "kp_id": point.id if point else None,
            "kp_code": point.code if point else "",
            "kp_title": point.title if point else "",
            "chapter_no": point.chapter_no if point else None,
        },
        "latest_wrong_attempt_id": latest_attempt.id if latest_attempt else row.latest_wrong_attempt_id,
        "latest_wrong": _detail_brief(latest_detail),
        "history": history,
        "knowledge_excerpts": excerpts,
    }


def wrong_question_attempts(session: Session, viewer_id: int, wrong_id: int) -> dict:
    row = get_wrong_question_or_404(session, wrong_id)
    _require_owner(row, viewer_id)
    return {
        "wrong_question_id": row.id,
        "quiz_item_id": row.quiz_item_id,
        "history": _history_for_item(session, viewer_id, row.quiz_item_id),
    }


def practice_wrong_question(
    session: Session, user_id: int, wrong_id: int, answer: str
) -> dict:
    row = get_wrong_question_or_404(session, wrong_id)
    _require_owner(row, user_id)
    item = session.get(QuizItem, row.quiz_item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="原题目已不存在")
    resource = _ensure_item_readable(session, user_id, item)
    from app.services.agents import assess as assess_agent

    result = assess_agent.run_assessment(
        session,
        user_id=user_id,
        course_uuid=resource.course_uuid,
        resource_id=None,
        answers=[{"quiz_item_id": row.quiz_item_id, "answer": answer or ""}],
        allow_unapproved=True,
    )
    session.refresh(row)
    result["wrong_question"] = wrong_state_payload(row)
    return result


__all__ = [
    "FULL_SCORE_RATIO",
    "MASTERED_STREAK",
    "get_wrong_question_or_404",
    "list_wrong_questions",
    "practice_wrong_question",
    "record_attempt",
    "wrong_question_attempts",
    "wrong_question_detail",
    "wrong_state_payload",
]

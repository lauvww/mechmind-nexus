"""行政班（Student Cohort）与成员管理服务。"""

from __future__ import annotations

from typing import Optional

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.core.time import iso_utc
from app.models import (
    COHORT_STATUSES,
    CohortMember,
    StudentCohort,
    User,
    UserRole,
    utcnow,
)


def cohort_payload(cohort: StudentCohort, member_count: Optional[int] = None) -> dict:
    payload = {
        "id": cohort.id,
        "name": cohort.name,
        "cohort_code": cohort.cohort_code,
        "major": cohort.major,
        "grade": cohort.grade,
        "enrollment_year": cohort.enrollment_year,
        "status": cohort.status,
        "created_at": iso_utc(cohort.created_at),
    }
    if member_count is not None:
        payload["member_count"] = member_count
    return payload


def member_payload(row: CohortMember, user: Optional[User] = None) -> dict:
    payload = {
        "id": row.id,
        "cohort_id": row.cohort_id,
        "user_id": row.user_id,
        "joined_at": iso_utc(row.joined_at),
        "left_at": iso_utc(row.left_at),
        "status": row.status,
    }
    if user is not None:
        payload.update(
            {
                "username": user.username,
                "email": user.email,
                "role": user.role,
            }
        )
    return payload


def get_cohort_or_404(session: Session, cohort_id: int) -> StudentCohort:
    cohort = session.get(StudentCohort, cohort_id)
    if cohort is None:
        raise HTTPException(status_code=404, detail="行政班不存在")
    return cohort


def list_cohorts(session: Session, status: Optional[str] = None) -> list[dict]:
    statement = select(StudentCohort)
    if status:
        statement = statement.where(StudentCohort.status == status)
    cohorts = list(
        session.exec(statement.order_by(StudentCohort.id.desc())).all()  # type: ignore[attr-defined]
    )
    result = []
    for cohort in cohorts:
        active_count = len(
            session.exec(
                select(CohortMember).where(
                    CohortMember.cohort_id == cohort.id,
                    CohortMember.status == "active",
                )
            ).all()
        )
        result.append(cohort_payload(cohort, active_count))
    return result


def create_cohort(
    session: Session,
    *,
    name: str,
    cohort_code: str,
    major: str = "",
    grade: str = "",
    enrollment_year: Optional[int] = None,
    status: str = "active",
) -> StudentCohort:
    name = (name or "").strip()
    cohort_code = (cohort_code or "").strip()
    if not name or not cohort_code:
        raise HTTPException(status_code=422, detail="行政班名称和编码不能为空")
    if status not in COHORT_STATUSES:
        raise HTTPException(status_code=422, detail="行政班状态必须是 active/archived")
    cohort = StudentCohort(
        name=name,
        cohort_code=cohort_code,
        major=major or "",
        grade=grade or "",
        enrollment_year=enrollment_year,
        status=status,
    )
    session.add(cohort)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="行政班编码已存在") from None
    session.refresh(cohort)
    return cohort


def update_cohort(session: Session, cohort: StudentCohort, data: dict) -> StudentCohort:
    if "status" in data and data["status"] not in COHORT_STATUSES:
        raise HTTPException(status_code=422, detail="行政班状态必须是 active/archived")
    for field in ("name", "cohort_code", "major", "grade", "enrollment_year", "status"):
        if field not in data:
            continue
        value = data[field]
        if field in ("name", "cohort_code"):
            if not isinstance(value, str) or not value.strip():
                raise HTTPException(status_code=422, detail="行政班名称和编码不能为空")
            value = value.strip()
        setattr(cohort, field, value)
    if data.get("status") == "archived":
        now = utcnow()
        active_rows = list(
            session.exec(
                select(CohortMember).where(
                    CohortMember.cohort_id == cohort.id,
                    CohortMember.status == "active",
                )
            ).all()
        )
        for row in active_rows:
            row.status = "graduated"
            row.left_at = now
            session.add(row)
    session.add(cohort)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="行政班编码已存在") from None
    session.refresh(cohort)
    return cohort


def archive_cohort(session: Session, cohort: StudentCohort) -> StudentCohort:
    """归档行政班：保留成员历史，把 active 成员标记为 graduated 释放唯一归属。"""
    cohort.status = "archived"
    now = utcnow()
    active_rows = list(
        session.exec(
            select(CohortMember).where(
                CohortMember.cohort_id == cohort.id,
                CohortMember.status == "active",
            )
        ).all()
    )
    for row in active_rows:
        row.status = "graduated"
        row.left_at = now
        session.add(row)
    session.add(cohort)
    session.commit()
    session.refresh(cohort)
    return cohort


def _get_student_or_422(session: Session, student_id: int) -> User:
    user = session.get(User, student_id)
    if user is None:
        raise HTTPException(status_code=404, detail="学生用户不存在")
    if user.role != UserRole.STUDENT:
        raise HTTPException(status_code=422, detail="只有学生账号可以加入行政班")
    if not user.is_active:
        raise HTTPException(status_code=422, detail="该学生账号已停用")
    return user


def add_cohort_member(session: Session, cohort: StudentCohort, student_id: int) -> CohortMember:
    if cohort.status != "active":
        raise HTTPException(status_code=409, detail="行政班已归档，不能添加学生")
    _get_student_or_422(session, student_id)
    active = session.exec(
        select(CohortMember).where(
            CohortMember.user_id == student_id,
            CohortMember.status == "active",
        )
    ).first()
    if active is not None:
        if active.cohort_id == cohort.id:
            raise HTTPException(status_code=409, detail="该学生已在本行政班")
        raise HTTPException(status_code=409, detail="该学生当前已属于其他行政班，请使用转班")
    row = CohortMember(cohort_id=int(cohort.id or 0), user_id=student_id, status="active")
    session.add(row)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="该学生已有有效行政班归属") from None
    session.refresh(row)
    return row


def remove_cohort_member(session: Session, cohort: StudentCohort, user_id: int) -> CohortMember:
    row = session.exec(
        select(CohortMember).where(
            CohortMember.cohort_id == cohort.id,
            CohortMember.user_id == user_id,
            CohortMember.status == "active",
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="该学生不在本行政班")
    row.status = "removed"
    row.left_at = utcnow()
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def transfer_cohort_member(
    session: Session, cohort: StudentCohort, user_id: int, target_cohort_id: int
) -> CohortMember:
    """转班：旧归属保留为 transferred，新行政班插入 active 记录。"""
    if target_cohort_id == cohort.id:
        raise HTTPException(status_code=422, detail="目标行政班不能与原行政班相同")
    target = get_cohort_or_404(session, target_cohort_id)
    if target.status != "active":
        raise HTTPException(status_code=409, detail="目标行政班已归档")
    row = session.exec(
        select(CohortMember).where(
            CohortMember.cohort_id == cohort.id,
            CohortMember.user_id == user_id,
            CohortMember.status == "active",
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="该学生不在本行政班")
    now = utcnow()
    row.status = "transferred"
    row.left_at = now
    session.add(row)
    # 先 flush 旧记录置为非 active，避免触发唯一部分索引
    session.flush()
    new_row = CohortMember(cohort_id=target_cohort_id, user_id=user_id, status="active")
    session.add(new_row)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="转班失败：学生已有有效行政班归属") from None
    session.refresh(new_row)
    return new_row


def list_cohort_members(
    session: Session, cohort_id: int, status: Optional[str] = None
) -> list[dict]:
    statement = select(CohortMember).where(CohortMember.cohort_id == cohort_id)
    if status:
        statement = statement.where(CohortMember.status == status)
    rows = list(
        session.exec(
            statement.order_by(CohortMember.id.desc())  # type: ignore[attr-defined]
        ).all()
    )
    user_ids = {row.user_id for row in rows}
    users = {
        int(u.id): u
        for u in session.exec(
            select(User).where(User.id.in_(user_ids))  # type: ignore[attr-defined]
        ).all()
        if u.id is not None
    } if user_ids else {}
    return [member_payload(row, users.get(row.user_id)) for row in rows]


def cohort_history(session: Session, user_id: int) -> list[dict]:
    """某学生的行政班历史记录。"""
    rows = list(
        session.exec(
            select(CohortMember)
            .where(CohortMember.user_id == user_id)
            .order_by(CohortMember.id.desc())  # type: ignore[attr-defined]
        ).all()
    )
    cohort_ids = {row.cohort_id for row in rows}
    cohorts = {
        int(c.id): c
        for c in session.exec(
            select(StudentCohort).where(StudentCohort.id.in_(cohort_ids))  # type: ignore[attr-defined]
        ).all()
        if c.id is not None
    } if cohort_ids else {}
    result = []
    for row in rows:
        cohort = cohorts.get(row.cohort_id)
        item = member_payload(row)
        item["cohort_name"] = cohort.name if cohort else ""
        item["cohort_code"] = cohort.cohort_code if cohort else ""
        result.append(item)
    return result


__all__ = [
    "add_cohort_member",
    "archive_cohort",
    "cohort_history",
    "cohort_payload",
    "create_cohort",
    "get_cohort_or_404",
    "list_cohort_members",
    "list_cohorts",
    "member_payload",
    "remove_cohort_member",
    "transfer_cohort_member",
    "update_cohort",
]

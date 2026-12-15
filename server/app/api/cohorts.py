"""教学组织接口：学期（AcademicTerm）、行政班（Student Cohort）与成员管理。

权限：学期/行政班写操作仅管理员；教师可读取行政班列表用于关联教学班；
``/teaching/users`` 供教师/管理员搜索学生或教师账号。
"""

from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.core.security import get_current_user
from app.core.time import iso_utc
from app.db import get_session
from app.models import User, UserRole
from app.services.teaching import cohort as cohort_service
from app.services.teaching import term as term_service
from app.services.teaching.cohort import (
    add_cohort_member,
    archive_cohort,
    cohort_payload,
    create_cohort,
    get_cohort_or_404,
    list_cohort_members,
    list_cohorts,
    member_payload,
    remove_cohort_member,
    transfer_cohort_member,
    update_cohort,
)

router = APIRouter()


def _require_admin(user: User) -> None:
    if user.role != UserRole.ADMIN:
        raise HTTPException(status_code=403, detail="只有管理员可以执行该操作")


def _require_staff(user: User) -> None:
    if user.role not in (UserRole.TEACHER, UserRole.ADMIN):
        raise HTTPException(status_code=403, detail="只有教师或管理员可以查看")


# ---------------------------------------------------------------------------
# 请求体
# ---------------------------------------------------------------------------


class TermCreate(BaseModel):
    academic_year: str = Field(min_length=1, max_length=32)
    term_name: str = Field(min_length=1, max_length=64)
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    status: str = Field(default="active", pattern="^(draft|active|completed|archived)$")


class TermUpdate(BaseModel):
    academic_year: Optional[str] = None
    term_name: Optional[str] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    status: Optional[str] = Field(default=None, pattern="^(draft|active|completed|archived)$")


class CohortCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    cohort_code: str = Field(min_length=1, max_length=64)
    major: str = Field(default="", max_length=120)
    grade: str = Field(default="", max_length=32)
    enrollment_year: Optional[int] = Field(default=None, ge=1900, le=2200)
    status: str = Field(default="active", pattern="^(active|archived)$")


class CohortUpdate(BaseModel):
    name: Optional[str] = None
    cohort_code: Optional[str] = None
    major: Optional[str] = None
    grade: Optional[str] = None
    enrollment_year: Optional[int] = None
    status: Optional[str] = Field(default=None, pattern="^(active|archived)$")


class CohortMemberAdd(BaseModel):
    student_id: Optional[int] = None
    email: Optional[str] = None


class CohortTransferRequest(BaseModel):
    target_cohort_id: int = Field(ge=1)


# ---------------------------------------------------------------------------
# 学期
# ---------------------------------------------------------------------------


@router.post("/teaching/terms", summary="创建学期（管理员）")
def create_term(
    payload: TermCreate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    _require_admin(user)
    term = term_service.create_term(
        session,
        academic_year=payload.academic_year,
        term_name=payload.term_name,
        start_date=payload.start_date,
        end_date=payload.end_date,
        status=payload.status,
    )
    return term_service.term_payload(term)


@router.get("/teaching/terms", summary="学期列表")
def list_terms(
    status: Optional[str] = Query(default=None),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    terms = term_service.list_terms(session, status=status)
    return {"count": len(terms), "terms": [term_service.term_payload(t) for t in terms]}


@router.get("/teaching/terms/{term_id}", summary="学期详情")
def get_term(
    term_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    term = term_service.get_term_or_404(session, term_id)
    return term_service.term_payload(term)


@router.patch("/teaching/terms/{term_id}", summary="更新学期/归档（管理员）")
def update_term(
    term_id: int,
    payload: TermUpdate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    _require_admin(user)
    term = term_service.get_term_or_404(session, term_id)
    data = payload.model_dump(exclude_unset=True)
    if "academic_year" in data and data["academic_year"] is None:
        raise HTTPException(status_code=422, detail="academic_year 不能为空")
    if "term_name" in data and data["term_name"] is None:
        raise HTTPException(status_code=422, detail="term_name 不能为空")
    if "status" in data and data["status"] is None:
        raise HTTPException(status_code=422, detail="status 不能为空")
    term = term_service.update_term(session, term, data)
    return term_service.term_payload(term)


# ---------------------------------------------------------------------------
# 行政班
# ---------------------------------------------------------------------------


@router.post("/cohorts", summary="创建行政班（管理员）")
def create_cohort_api(
    payload: CohortCreate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    _require_admin(user)
    cohort = create_cohort(
        session,
        name=payload.name,
        cohort_code=payload.cohort_code,
        major=payload.major,
        grade=payload.grade,
        enrollment_year=payload.enrollment_year,
        status=payload.status,
    )
    return cohort_payload(cohort, 0)


@router.get("/cohorts", summary="行政班列表（教师/管理员）")
def list_cohorts_api(
    status: Optional[str] = Query(default=None),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    _require_staff(user)
    rows = list_cohorts(session, status=status)
    return {"count": len(rows), "cohorts": rows}


@router.get("/cohorts/{cohort_id}", summary="行政班详情与成员（教师/管理员）")
def get_cohort(
    cohort_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    _require_staff(user)
    cohort = get_cohort_or_404(session, cohort_id)
    members = list_cohort_members(session, cohort_id)
    active_count = sum(1 for row in members if row["status"] == "active")
    return {
        **cohort_payload(cohort, active_count),
        "members": members,
    }


@router.patch("/cohorts/{cohort_id}", summary="修改行政班（管理员）")
def update_cohort_api(
    cohort_id: int,
    payload: CohortUpdate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    _require_admin(user)
    cohort = get_cohort_or_404(session, cohort_id)
    data = payload.model_dump(exclude_unset=True)
    for field in ("name", "cohort_code"):
        if field in data and data[field] is None:
            raise HTTPException(status_code=422, detail=f"{field} 不能为空")
    if "status" in data and data["status"] is None:
        raise HTTPException(status_code=422, detail="status 不能为空")
    cohort = update_cohort(session, cohort, data)
    return cohort_payload(cohort)


@router.post("/cohorts/{cohort_id}/archive", summary="归档行政班（管理员）")
def archive_cohort_api(
    cohort_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    _require_admin(user)
    cohort = get_cohort_or_404(session, cohort_id)
    cohort = archive_cohort(session, cohort)
    return cohort_payload(cohort, 0)


@router.get("/cohorts/{cohort_id}/members", summary="行政班成员（教师/管理员）")
def list_cohort_members_api(
    cohort_id: int,
    status: Optional[str] = Query(default=None),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    _require_staff(user)
    get_cohort_or_404(session, cohort_id)
    members = list_cohort_members(session, cohort_id, status=status)
    return {"count": len(members), "members": members}


@router.post("/cohorts/{cohort_id}/members", summary="添加学生到行政班（管理员）")
def add_cohort_member_api(
    cohort_id: int,
    payload: CohortMemberAdd,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    _require_admin(user)
    cohort = get_cohort_or_404(session, cohort_id)
    student = _resolve_student(session, payload.student_id, payload.email)
    row = add_cohort_member(session, cohort, int(student.id or 0))
    return member_payload(row, student)


@router.delete("/cohorts/{cohort_id}/members/{user_id}", summary="移除行政班学生（管理员）")
def remove_cohort_member_api(
    cohort_id: int,
    user_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    _require_admin(user)
    cohort = get_cohort_or_404(session, cohort_id)
    row = remove_cohort_member(session, cohort, user_id)
    return member_payload(row)


@router.post(
    "/cohorts/{cohort_id}/members/{user_id}/transfer",
    summary="学生转班（保留历史，管理员）",
)
def transfer_cohort_member_api(
    cohort_id: int,
    user_id: int,
    payload: CohortTransferRequest,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    _require_admin(user)
    cohort = get_cohort_or_404(session, cohort_id)
    row = transfer_cohort_member(session, cohort, user_id, payload.target_cohort_id)
    target = get_cohort_or_404(session, payload.target_cohort_id)
    return {
        **member_payload(row),
        "cohort_name": target.name,
        "cohort_code": target.cohort_code,
    }


# ---------------------------------------------------------------------------
# 用户检索（教学班添加学生/教师用）
# ---------------------------------------------------------------------------


@router.get("/teaching/users", summary="按角色检索用户（教师/管理员）")
def search_users(
    role: Optional[str] = Query(default=None, pattern="^(student|teacher|admin)$"),
    query: str = Query(default="", max_length=120),
    limit: int = Query(default=20, ge=1, le=50),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    _require_staff(user)
    statement = select(User).where(User.is_active == True)  # noqa: E712
    if role:
        statement = statement.where(User.role == role)
    rows = list(session.exec(statement.order_by(User.id.asc())).all())  # type: ignore[attr-defined]
    keyword = query.strip().lower()
    if keyword:
        rows = [
            row
            for row in rows
            if keyword in (row.username or "").lower()
            or keyword in (row.email or "").lower()
            or keyword in str(row.id)
        ]
    rows = rows[:limit]
    return {
        "count": len(rows),
        "users": [
            {
                "id": row.id,
                "username": row.username,
                "email": row.email,
                "role": row.role,
            }
            for row in rows
        ],
    }


def _resolve_student(session: Session, student_id: Optional[int], email: Optional[str]) -> User:
    if student_id is not None:
        student = session.get(User, student_id)
        if student is None:
            raise HTTPException(status_code=404, detail="学生用户不存在")
        return student
    if email and email.strip():
        student = session.exec(
            select(User).where(User.email == email.strip().lower())  # type: ignore[arg-type]
        ).first()
        if student is None:
            student = session.exec(select(User).where(User.email == email.strip())).first()
        if student is None:
            raise HTTPException(status_code=404, detail="学生用户不存在")
        return student
    raise HTTPException(status_code=422, detail="请提供 student_id 或 email")


__all__ = ["router"]

"""学期教学班接口：创建 / 查询 / 修改 / 归档、行政班关联、教师分配、学生管理与邀请码加入。"""

from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, model_validator
from sqlmodel import Session, select

from app.core.security import get_current_user
from app.db import get_session
from app.models import (
    CourseOffering,
    CourseOfferingCohort,
    CourseOfferingMember,
    CourseOfferingTeacher,
    StudentCohort,
    User,
    UserRole,
)
from app.services.teaching import offering as offering_service
from app.services.teaching.cohort import get_cohort_or_404
from app.services.teaching.offering import (
    active_member_ids,
    add_offering_member,
    archive_offering,
    assign_teacher,
    create_offering,
    dashboard_overview,
    get_offering_or_404,
    join_offering_by_code,
    link_offering_cohort,
    list_offering_members,
    list_offering_teachers,
    list_offerings,
    member_payload_offering,
    offering_cohort_payload,
    offering_payload,
    remove_offering_member,
    remove_teacher,
    require_offering_manager,
    require_offering_teacher,
    require_offering_view,
    sync_offering_cohort,
    teacher_payload,
    unlink_offering_cohort,
    update_offering,
)

router = APIRouter()


# ---------------------------------------------------------------------------
# 请求体
# ---------------------------------------------------------------------------


class OfferingCreate(BaseModel):
    course_uuid: str = Field(min_length=1)
    term_id: int = Field(ge=1)
    section_name: str = Field(min_length=1, max_length=64)
    name: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=4000)
    enrollment_code: Optional[str] = Field(default=None, max_length=64)
    status: str = Field(default="active", pattern="^(draft|active|completed|archived)$")
    start_date: Optional[date] = None
    end_date: Optional[date] = None


class OfferingUpdate(BaseModel):
    section_name: Optional[str] = None
    name: Optional[str] = None
    description: Optional[str] = None
    enrollment_code: Optional[str] = None
    status: Optional[str] = Field(default=None, pattern="^(draft|active|completed|archived)$")
    start_date: Optional[date] = None
    end_date: Optional[date] = None


class OfferingCohortLink(BaseModel):
    cohort_id: int = Field(ge=1)


class OfferingTeacherAssign(BaseModel):
    teacher_id: Optional[int] = None
    email: Optional[str] = None
    teaching_role: str = Field(default="instructor", pattern="^(lead|instructor|assistant)$")

    @model_validator(mode="after")
    def _need_identity(self):
        if self.teacher_id is None and not (self.email and self.email.strip()):
            raise ValueError("请提供 teacher_id 或 email")
        return self


class OfferingTeacherUpdate(BaseModel):
    teaching_role: str = Field(pattern="^(lead|instructor|assistant)$")


class OfferingMemberAdd(BaseModel):
    student_id: Optional[int] = None
    email: Optional[str] = None

    @model_validator(mode="after")
    def _need_identity(self):
        if self.student_id is None and not (self.email and self.email.strip()):
            raise ValueError("请提供 student_id 或 email")
        return self


class OfferingJoinRequest(BaseModel):
    enrollment_code: str = Field(min_length=1, max_length=64)


def _require_staff(user: User) -> None:
    if user.role not in (UserRole.TEACHER, UserRole.ADMIN):
        raise HTTPException(status_code=403, detail="只有教师或管理员可以执行该操作")


def _resolve_user(
    session: Session,
    *,
    user_id: Optional[int],
    email: Optional[str],
    allowed_roles: tuple[str, ...],
    missing_detail: str,
) -> User:
    target: Optional[User] = None
    if user_id is not None:
        target = session.get(User, user_id)
    elif email and email.strip():
        cleaned = email.strip()
        target = session.exec(
            select(User).where(User.email == cleaned.lower())
        ).first()
        if target is None:
            target = session.exec(select(User).where(User.email == cleaned)).first()
    if target is None:
        raise HTTPException(status_code=404, detail=missing_detail)
    if target.role not in allowed_roles:
        raise HTTPException(status_code=422, detail="目标用户角色不符合要求")
    return target


# ---------------------------------------------------------------------------
# 教师工作台
# ---------------------------------------------------------------------------


@router.get("/teaching/overview", summary="教师教学工作台概览")
def teaching_overview(
    term_id: Optional[int] = Query(default=None),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    _require_staff(user)
    return dashboard_overview(session, user, term_id)


# ---------------------------------------------------------------------------
# 教学班 CRUD
# ---------------------------------------------------------------------------


@router.post("/offerings", summary="创建学期教学班（教师/管理员）")
def create_offering_api(
    payload: OfferingCreate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    offering = create_offering(
        session,
        actor=user,
        course_uuid=payload.course_uuid,
        term_id=payload.term_id,
        section_name=payload.section_name,
        name=payload.name,
        description=payload.description,
        enrollment_code=payload.enrollment_code,
        status=payload.status,
        start_date=payload.start_date,
        end_date=payload.end_date,
    )
    return offering_payload(session, offering, user, detail=True)


@router.get("/offerings", summary="教学班列表（按角色过滤）")
def list_offerings_api(
    term_id: Optional[int] = Query(default=None),
    status: Optional[str] = Query(default=None),
    course_uuid: Optional[str] = Query(default=None),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    rows = list_offerings(
        session,
        user,
        term_id=term_id,
        status=status,
        course_uuid=course_uuid,
    )
    return {"count": len(rows), "offerings": rows}


@router.post("/offerings/join", summary="学生使用邀请码加入教学班")
def join_offering_api(
    payload: OfferingJoinRequest,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    offering = join_offering_by_code(session, user, payload.enrollment_code)
    return offering_payload(session, offering, user, detail=True)


@router.get("/offerings/{offering_id}", summary="教学班详情")
def get_offering_api(
    offering_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    offering = get_offering_or_404(session, offering_id)
    require_offering_view(session, user, offering)
    return offering_payload(session, offering, user, detail=True)


@router.patch("/offerings/{offering_id}", summary="修改教学班（管理员/主讲/任课）")
def update_offering_api(
    offering_id: int,
    payload: OfferingUpdate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    offering = get_offering_or_404(session, offering_id)
    require_offering_manager(session, user, offering)
    data = payload.model_dump(exclude_unset=True)
    for field in ("section_name", "name", "enrollment_code", "status"):
        if field in data and data[field] is None:
            raise HTTPException(status_code=422, detail=f"{field} 不能为空")
    if "description" in data and data["description"] is None:
        data["description"] = ""
    offering = update_offering(session, offering, data)
    return offering_payload(session, offering, user, detail=True)


@router.post("/offerings/{offering_id}/archive", summary="归档教学班（管理员/主讲/任课）")
def archive_offering_api(
    offering_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    offering = get_offering_or_404(session, offering_id)
    require_offering_manager(session, user, offering)
    offering = archive_offering(session, offering)
    return offering_payload(session, offering, user, detail=True)


# ---------------------------------------------------------------------------
# 行政班关联 / 名单同步
# ---------------------------------------------------------------------------


@router.get("/offerings/{offering_id}/cohorts", summary="教学班关联的行政班")
def list_offering_cohorts_api(
    offering_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    offering = get_offering_or_404(session, offering_id)
    require_offering_teacher(session, user, offering)
    links = list(
        session.exec(
            select(CourseOfferingCohort).where(
                CourseOfferingCohort.offering_id == offering_id
            )
        ).all()
    )
    payload = []
    for link in links:
        cohort = session.get(StudentCohort, link.cohort_id)
        payload.append(offering_cohort_payload(link, cohort))
    return {"count": len(payload), "cohorts": payload}


@router.post("/offerings/{offering_id}/cohorts", summary="关联行政班并批量加入当前成员")
def link_offering_cohort_api(
    offering_id: int,
    payload: OfferingCohortLink,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    offering = get_offering_or_404(session, offering_id)
    require_offering_manager(session, user, offering)
    link, added = link_offering_cohort(session, offering, payload.cohort_id)
    cohort = session.get(StudentCohort, link.cohort_id)
    return {
        "link": offering_cohort_payload(link, cohort),
        "added_count": added,
        "offering": offering_payload(session, offering, user, detail=True),
    }


@router.post(
    "/offerings/{offering_id}/cohorts/{cohort_id}/sync",
    summary="从行政班主动同步新增学生",
)
def sync_offering_cohort_api(
    offering_id: int,
    cohort_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    offering = get_offering_or_404(session, offering_id)
    require_offering_manager(session, user, offering)
    added = sync_offering_cohort(session, offering, cohort_id)
    return {
        "added_count": added,
        "offering": offering_payload(session, offering, user, detail=True),
    }


@router.delete(
    "/offerings/{offering_id}/cohorts/{cohort_id}",
    summary="解除行政班关联（保留名单快照）",
)
def unlink_offering_cohort_api(
    offering_id: int,
    cohort_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    offering = get_offering_or_404(session, offering_id)
    require_offering_manager(session, user, offering)
    unlink_offering_cohort(session, offering, cohort_id)
    return {"deleted": cohort_id, "offering": offering_payload(session, offering, user, detail=True)}


# ---------------------------------------------------------------------------
# 教师分配
# ---------------------------------------------------------------------------


@router.get("/offerings/{offering_id}/teachers", summary="教学班教师成员（含历史）")
def list_offering_teachers_api(
    offering_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    offering = get_offering_or_404(session, offering_id)
    require_offering_teacher(session, user, offering)
    rows = list_offering_teachers(session, offering_id)
    return {
        "count": len(rows),
        "teachers": rows,
        "active_count": sum(1 for row in rows if row["is_active"]),
    }


@router.post("/offerings/{offering_id}/teachers", summary="分配任课教师/助教")
def assign_offering_teacher_api(
    offering_id: int,
    payload: OfferingTeacherAssign,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    offering = get_offering_or_404(session, offering_id)
    require_offering_manager(session, user, offering)
    target = _resolve_user(
        session,
        user_id=payload.teacher_id,
        email=payload.email,
        allowed_roles=(UserRole.TEACHER, UserRole.ADMIN),
        missing_detail="教师用户不存在",
    )
    row = assign_teacher(
        session, offering, teacher_id=int(target.id or 0), teaching_role=payload.teaching_role
    )
    return teacher_payload(row, target)


@router.patch(
    "/offerings/{offering_id}/teachers/{teacher_id}",
    summary="调整教学班内教师角色",
)
def update_offering_teacher_api(
    offering_id: int,
    teacher_id: int,
    payload: OfferingTeacherUpdate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    offering = get_offering_or_404(session, offering_id)
    require_offering_manager(session, user, offering)
    target = session.get(User, teacher_id)
    if target is None:
        raise HTTPException(status_code=404, detail="教师用户不存在")
    row = assign_teacher(
        session, offering, teacher_id=teacher_id, teaching_role=payload.teaching_role
    )
    return teacher_payload(row, target)


@router.delete(
    "/offerings/{offering_id}/teachers/{teacher_id}",
    summary="移除教学班教师（保留历史分配）",
)
def remove_offering_teacher_api(
    offering_id: int,
    teacher_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    offering = get_offering_or_404(session, offering_id)
    require_offering_manager(session, user, offering)
    row = remove_teacher(session, offering, teacher_id)
    target = session.get(User, teacher_id)
    return teacher_payload(row, target)


# ---------------------------------------------------------------------------
# 学生成员
# ---------------------------------------------------------------------------


@router.get("/offerings/{offering_id}/members", summary="教学班学生名单")
def list_offering_members_api(
    offering_id: int,
    query: str = Query(default="", max_length=120),
    status: str = Query(default="active", pattern="^(active|withdrawn|all)$"),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    offering = get_offering_or_404(session, offering_id)
    require_offering_teacher(session, user, offering)
    rows = list_offering_members(session, offering_id, query=query, status=status)
    return {"count": len(rows), "members": rows}


@router.post("/offerings/{offering_id}/members", summary="手动添加学生到教学班")
def add_offering_member_api(
    offering_id: int,
    payload: OfferingMemberAdd,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    offering = get_offering_or_404(session, offering_id)
    require_offering_manager(session, user, offering)
    target = _resolve_user(
        session,
        user_id=payload.student_id,
        email=payload.email,
        allowed_roles=(UserRole.STUDENT,),
        missing_detail="学生用户不存在",
    )
    row, reactivated = add_offering_member(
        session, offering, student_id=int(target.id or 0), source="manual"
    )
    return {**member_payload_offering(row, target), "reactivated": reactivated}


@router.delete(
    "/offerings/{offering_id}/members/{student_id}",
    summary="移除教学班学生（保留历史作答）",
)
def remove_offering_member_api(
    offering_id: int,
    student_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    offering = get_offering_or_404(session, offering_id)
    require_offering_manager(session, user, offering)
    row = remove_offering_member(session, offering, student_id)
    target = session.get(User, student_id)
    return member_payload_offering(row, target)


__all__ = ["router"]

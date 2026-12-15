"""学期教学班服务：权限校验、成员快照、教师分配与邀请码加入。

权限口径（后端逐请求校验，不依赖前端隐藏按钮）：
- 管理员：全部教学班与历史记录；
- 教师（全局 teacher）：只有被分配到教学班（``is_active=1``）才拥有该教学班
  范围内的权限；课程负责人身份不自动赋予教学班权限，教学班教师也不获得课程
  知识库编辑权；
- 助教（assistant）：教学班内授权身份，可查看教学班、处理教学任务与协助批改，
  不能管理成员/教师分配/归档/行政班关联；
- 学生：只能查看/操作自己以 ``active`` 状态加入的教学班。
"""

from __future__ import annotations

import secrets
from datetime import date
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.core.time import iso_utc
from app.models import (
    ENROLLMENT_SOURCES,
    OFFERING_STATUSES,
    TEACHING_ROLES,
    AcademicTerm,
    CohortMember,
    Course,
    CourseOffering,
    CourseOfferingCohort,
    CourseOfferingMember,
    CourseOfferingTeacher,
    CourseStatus,
    StudentCohort,
    TeachingTask,
    User,
    UserRole,
    utcnow,
)
from app.services.teaching.cohort import get_cohort_or_404, member_payload
from app.services.teaching.term import term_payload

# 可执行教学任务管理与批改的角色的（教学班内）
TEACHING_STAFF_ROLES: tuple[str, ...] = ("lead", "instructor", "assistant")
# 可管理教学班设置 / 成员 / 教师分配的角色
MANAGING_ROLES: tuple[str, ...] = ("lead", "instructor")


# ---------------------------------------------------------------------------
# 权限辅助
# ---------------------------------------------------------------------------


def get_offering_or_404(session: Session, offering_id: int) -> CourseOffering:
    offering = session.get(CourseOffering, offering_id)
    if offering is None:
        raise HTTPException(status_code=404, detail="教学班不存在")
    return offering


def active_teacher_assignment(
    session: Session, offering_id: int, user_id: int
) -> Optional[CourseOfferingTeacher]:
    return session.exec(
        select(CourseOfferingTeacher).where(
            CourseOfferingTeacher.offering_id == offering_id,
            CourseOfferingTeacher.teacher_id == user_id,
            CourseOfferingTeacher.is_active == True,  # noqa: E712
        )
    ).first()


def any_teacher_assignment(
    session: Session, offering_id: int, user_id: int
) -> Optional[CourseOfferingTeacher]:
    return session.exec(
        select(CourseOfferingTeacher)
        .where(
            CourseOfferingTeacher.offering_id == offering_id,
            CourseOfferingTeacher.teacher_id == user_id,
        )
        .order_by(CourseOfferingTeacher.id.desc())  # type: ignore[attr-defined]
    ).first()


def active_membership(
    session: Session, offering_id: int, user_id: int
) -> Optional[CourseOfferingMember]:
    return session.exec(
        select(CourseOfferingMember).where(
            CourseOfferingMember.offering_id == offering_id,
            CourseOfferingMember.student_id == user_id,
            CourseOfferingMember.status == "active",
        )
    ).first()


def offering_teacher_role(session: Session, offering: CourseOffering, user: User) -> Optional[str]:
    """当前用户在教学班内的有效教师身份；管理员不自动视为教师（但拥有全部管理权）。"""
    assignment = active_teacher_assignment(session, int(offering.id or 0), int(user.id or 0))
    return assignment.teaching_role if assignment is not None else None


def require_offering_view(session: Session, user: User, offering: CourseOffering) -> None:
    if user.role == UserRole.ADMIN:
        return
    if user.role == UserRole.TEACHER:
        if any_teacher_assignment(session, int(offering.id or 0), int(user.id or 0)) is not None:
            return
        raise HTTPException(status_code=403, detail="无权查看该教学班")
    if active_membership(session, int(offering.id or 0), int(user.id or 0)) is not None:
        return
    raise HTTPException(status_code=403, detail="你未加入该教学班")


def require_offering_teacher(session: Session, user: User, offering: CourseOffering) -> Optional[str]:
    """要求管理员或教学班内有效教师（含助教），返回教学班内教师角色（管理员返回 None）。"""
    if user.role == UserRole.ADMIN:
        return None
    if user.role != UserRole.TEACHER:
        raise HTTPException(status_code=403, detail="只有受权教师或管理员可以执行该操作")
    role = offering_teacher_role(session, offering, user)
    if role is None:
        raise HTTPException(status_code=403, detail="你不是该教学班的有效教师")
    return role


def require_offering_manager(session: Session, user: User, offering: CourseOffering) -> None:
    """管理教学班设置/成员/教师/归档/行政班关联：管理员或 lead/instructor。"""
    if user.role == UserRole.ADMIN:
        return
    role = require_offering_teacher(session, user, offering)
    if role not in MANAGING_ROLES:
        raise HTTPException(status_code=403, detail="助教无权管理教学班成员或设置")
    if role is None:
        # 管理员分支已在上面返回；这里不会到达
        raise HTTPException(status_code=403, detail="无权管理该教学班")


def require_offering_student(session: Session, user: User, offering: CourseOffering) -> None:
    if user.role != UserRole.STUDENT:
        raise HTTPException(status_code=403, detail="只有学生可以执行该操作")
    if active_membership(session, int(offering.id or 0), int(user.id or 0)) is None:
        raise HTTPException(status_code=403, detail="你未加入该教学班")


def active_member_ids(session: Session, offering_id: int) -> list[int]:
    rows = session.exec(
        select(CourseOfferingMember.student_id).where(
            CourseOfferingMember.offering_id == offering_id,
            CourseOfferingMember.status == "active",
        )
    ).all()
    return sorted({int(row) for row in rows})


# ---------------------------------------------------------------------------
# 序列化
# ---------------------------------------------------------------------------


def _user_brief(user: Optional[User]) -> dict:
    if user is None:
        return {"id": None, "username": "", "email": ""}
    return {"id": user.id, "username": user.username, "email": user.email}


def teacher_payload(row: CourseOfferingTeacher, user: Optional[User]) -> dict:
    payload = {
        "id": row.id,
        "offering_id": row.offering_id,
        "teacher_id": row.teacher_id,
        "teaching_role": row.teaching_role,
        "assigned_at": iso_utc(row.assigned_at),
        "ended_at": iso_utc(row.ended_at),
        "is_active": bool(row.is_active),
    }
    payload.update(_user_brief(user))
    return payload


def member_payload_offering(row: CourseOfferingMember, user: Optional[User]) -> dict:
    payload = {
        "id": row.id,
        "offering_id": row.offering_id,
        "student_id": row.student_id,
        "enrollment_source": row.enrollment_source,
        "enrolled_at": iso_utc(row.enrolled_at),
        "withdrawn_at": iso_utc(row.withdrawn_at),
        "status": row.status,
    }
    if user is not None:
        payload.update(
            {
                "username": user.username,
                "email": user.email,
                "role": user.role,
                "avatar": user.avatar,
            }
        )
    return payload


def offering_cohort_payload(row: CourseOfferingCohort, cohort: Optional[StudentCohort]) -> dict:
    return {
        "id": row.id,
        "cohort_id": row.cohort_id,
        "name": cohort.name if cohort else "",
        "cohort_code": cohort.cohort_code if cohort else "",
        "major": cohort.major if cohort else "",
        "grade": cohort.grade if cohort else "",
        "status": cohort.status if cohort else "",
        "created_at": iso_utc(row.created_at),
    }


def offering_payload(
    session: Session,
    offering: CourseOffering,
    viewer: Optional[User] = None,
    *,
    detail: bool = False,
) -> dict:
    course = session.get(Course, offering.course_id)
    term = session.get(AcademicTerm, offering.term_id)
    member_count = int(
        session.exec(
            select(func.count())
            .select_from(CourseOfferingMember)
            .where(
                CourseOfferingMember.offering_id == offering.id,
                CourseOfferingMember.status == "active",
            )
        ).one()
    )
    teacher_rows = list(
        session.exec(
            select(CourseOfferingTeacher)
            .where(CourseOfferingTeacher.offering_id == offering.id)
            .order_by(CourseOfferingTeacher.id.asc())  # type: ignore[attr-defined]
        ).all()
    )
    teacher_ids = {row.teacher_id for row in teacher_rows}
    teachers = {
        int(u.id): u
        for u in session.exec(
            select(User).where(User.id.in_(teacher_ids))  # type: ignore[attr-defined]
        ).all()
        if u.id is not None
    } if teacher_ids else {}
    active_teachers = [
        teacher_payload(row, teachers.get(row.teacher_id))
        for row in teacher_rows
        if row.is_active
    ]
    payload = {
        "id": offering.id,
        "course_id": offering.course_id,
        "course_uuid": course.course_uuid if course else "",
        "course_name": course.name if course else "",
        "course_category": course.category if course else "",
        "term_id": offering.term_id,
        "term": term_payload(term) if term else None,
        "section_name": offering.section_name,
        "name": offering.name,
        "description": offering.description,
        "status": offering.status,
        "start_date": offering.start_date.isoformat() if offering.start_date else None,
        "end_date": offering.end_date.isoformat() if offering.end_date else None,
        "created_by": offering.created_by,
        "created_at": iso_utc(offering.created_at),
        "updated_at": iso_utc(offering.updated_at),
        "member_count": member_count,
        "teachers": active_teachers,
        "teacher_names": [row["username"] or row["email"] for row in active_teachers],
    }
    links = list(
        session.exec(
            select(CourseOfferingCohort).where(CourseOfferingCohort.offering_id == offering.id)
        ).all()
    )
    cohort_map = {
        int(c.id): c
        for c in session.exec(
            select(StudentCohort).where(
                StudentCohort.id.in_([link.cohort_id for link in links])  # type: ignore[attr-defined]
            )
        ).all()
        if c.id is not None
    } if links else {}
    payload["cohorts"] = [
        offering_cohort_payload(link, cohort_map.get(link.cohort_id)) for link in links
    ]
    if detail:
        payload["teacher_history"] = [
            teacher_payload(row, teachers.get(row.teacher_id)) for row in teacher_rows
        ]
        payload["task_count"] = int(
            session.exec(
                select(func.count())
                .select_from(TeachingTask)
                .where(TeachingTask.offering_id == offering.id)
            ).one()
        )
    if viewer is not None:
        if viewer.role == UserRole.ADMIN:
            payload["my_role"] = "admin"
            payload["permissions"] = {
                "can_manage": True,
                "can_teach": True,
                "can_grade": True,
            }
            payload["enrollment_code"] = offering.enrollment_code
        elif viewer.role == UserRole.TEACHER:
            active = active_teacher_assignment(
                session, int(offering.id or 0), int(viewer.id or 0)
            )
            payload["my_role"] = active.teaching_role if active else "viewer"
            can_manage = active is not None and active.teaching_role in MANAGING_ROLES
            can_teach = active is not None and active.teaching_role in TEACHING_STAFF_ROLES
            payload["permissions"] = {
                "can_manage": can_manage,
                "can_teach": can_teach,
                "can_grade": can_teach,
            }
            if any_teacher_assignment(session, int(offering.id or 0), int(viewer.id or 0)):
                payload["enrollment_code"] = offering.enrollment_code
        else:
            payload["my_role"] = "student"
            payload["permissions"] = {
                "can_manage": False,
                "can_teach": False,
                "can_grade": False,
            }
    return payload


# ---------------------------------------------------------------------------
# 教学班 CRUD
# ---------------------------------------------------------------------------


def _generate_enrollment_code(session: Session) -> str:
    for _ in range(20):
        code = "ENR-" + secrets.token_hex(3).upper()
        exists = session.exec(
            select(CourseOffering).where(CourseOffering.enrollment_code == code)
        ).first()
        if exists is None:
            return code
    raise HTTPException(status_code=500, detail="邀请码生成失败，请重试")


def create_offering(
    session: Session,
    *,
    actor: User,
    course_uuid: str,
    term_id: int,
    section_name: str,
    name: str = "",
    description: str = "",
    enrollment_code: Optional[str] = None,
    status: str = "active",
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
) -> CourseOffering:
    if actor.role not in (UserRole.TEACHER, UserRole.ADMIN):
        raise HTTPException(status_code=403, detail="只有教师或管理员可以创建教学班")
    course = session.exec(select(Course).where(Course.course_uuid == course_uuid)).first()
    if course is None:
        raise HTTPException(status_code=404, detail="课程不存在")
    if actor.role == UserRole.TEACHER and course.status != CourseStatus.PUBLISHED:
        raise HTTPException(status_code=403, detail="教师只能为已发布课程创建教学班")
    term = session.get(AcademicTerm, term_id)
    if term is None:
        raise HTTPException(status_code=404, detail="学期不存在")
    if term.status in ("completed", "archived"):
        raise HTTPException(status_code=409, detail="该学期已完成或归档，不能创建新教学班")
    if status not in OFFERING_STATUSES:
        raise HTTPException(status_code=422, detail=f"教学班状态必须是 {'/'.join(OFFERING_STATUSES)}")
    section_name = (section_name or "").strip()
    if not section_name:
        raise HTTPException(status_code=422, detail="教学班班次标识不能为空")
    if start_date and end_date and end_date < start_date:
        raise HTTPException(status_code=422, detail="结束日期不能早于开始日期")
    code = (enrollment_code or "").strip() or _generate_enrollment_code(session)
    existing = session.exec(
        select(CourseOffering).where(CourseOffering.enrollment_code == code)
    ).first()
    if existing is not None:
        raise HTTPException(status_code=409, detail="邀请码已被使用，请更换")
    offering = CourseOffering(
        course_id=int(course.id or 0),
        term_id=term_id,
        section_name=section_name,
        name=(name or "").strip() or f"{course.name} {section_name}",
        description=description or "",
        enrollment_code=code,
        status=status,
        start_date=start_date,
        end_date=end_date,
        created_by=int(actor.id or 0),
    )
    session.add(offering)
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="同一学期该课程已存在相同班次") from None
    if actor.role == UserRole.TEACHER:
        # 教师创建的教学班默认自己为主讲教师
        session.add(
            CourseOfferingTeacher(
                offering_id=int(offering.id or 0),
                teacher_id=int(actor.id or 0),
                teaching_role="lead",
                is_active=True,
            )
        )
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="教学班已存在或邀请码冲突") from None
    session.refresh(offering)
    return offering


def update_offering(session: Session, offering: CourseOffering, data: dict) -> CourseOffering:
    if "status" in data and data["status"] not in OFFERING_STATUSES:
        raise HTTPException(status_code=422, detail=f"教学班状态必须是 {'/'.join(OFFERING_STATUSES)}")
    for field in (
        "section_name",
        "name",
        "description",
        "enrollment_code",
        "status",
        "start_date",
        "end_date",
    ):
        if field in data:
            value = data[field]
            if field in ("section_name", "name", "enrollment_code"):
                if not isinstance(value, str) or not value.strip():
                    raise HTTPException(status_code=422, detail=f"{field} 不能为空")
                value = value.strip()
            setattr(offering, field, value)
    if offering.start_date and offering.end_date and offering.end_date < offering.start_date:
        raise HTTPException(status_code=422, detail="结束日期不能早于开始日期")
    offering.updated_at = utcnow()
    session.add(offering)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="班次名称或邀请码重复") from None
    session.refresh(offering)
    return offering


def archive_offering(session: Session, offering: CourseOffering) -> CourseOffering:
    offering.status = "archived"
    offering.updated_at = utcnow()
    session.add(offering)
    session.commit()
    session.refresh(offering)
    return offering


def list_offerings(
    session: Session,
    actor: User,
    *,
    term_id: Optional[int] = None,
    status: Optional[str] = None,
    course_uuid: Optional[str] = None,
) -> list[dict]:
    statement = select(CourseOffering)
    if term_id:
        statement = statement.where(CourseOffering.term_id == term_id)
    if status:
        statement = statement.where(CourseOffering.status == status)
    if course_uuid:
        course = session.exec(select(Course).where(Course.course_uuid == course_uuid)).first()
        if course is None:
            return []
        statement = statement.where(CourseOffering.course_id == course.id)
    rows = list(
        session.exec(
            statement.order_by(CourseOffering.id.desc())  # type: ignore[attr-defined]
        ).all()
    )
    if actor.role == UserRole.ADMIN:
        visible = rows
    elif actor.role == UserRole.TEACHER:
        teacher_rows = session.exec(
            select(CourseOfferingTeacher).where(CourseOfferingTeacher.teacher_id == actor.id)
        ).all()
        allowed = {row.offering_id for row in teacher_rows}
        visible = [row for row in rows if row.id in allowed]
    else:
        member_rows = session.exec(
            select(CourseOfferingMember).where(
                CourseOfferingMember.student_id == actor.id,
                CourseOfferingMember.status == "active",
            )
        ).all()
        allowed = {row.offering_id for row in member_rows}
        visible = [row for row in rows if row.id in allowed]
    return [offering_payload(session, row, actor) for row in visible]


# ---------------------------------------------------------------------------
# 行政班关联与名单快照
# ---------------------------------------------------------------------------


def _sync_cohort_rows(
    session: Session, offering: CourseOffering, cohort_id: int
) -> int:
    """把行政班当前 active 成员加入教学班（只补缺，不静默移除已有人）。"""
    cohort = get_cohort_or_404(session, cohort_id)
    existing_rows = {
        row.student_id: row
        for row in session.exec(
            select(CourseOfferingMember).where(
                CourseOfferingMember.offering_id == offering.id
            )
        ).all()
    }
    active_cohort_members = list(
        session.exec(
            select(CohortMember).where(
                CohortMember.cohort_id == cohort_id,
                CohortMember.status == "active",
            )
        ).all()
    )
    added = 0
    for member in active_cohort_members:
        row = existing_rows.get(member.user_id)
        if row is not None:
            # 已有记录（含 withdrawn）保持原状态，不静默改回 active
            continue
        new_row = CourseOfferingMember(
            offering_id=int(offering.id or 0),
            student_id=member.user_id,
            enrollment_source="cohort_sync",
            status="active",
        )
        session.add(new_row)
        added += 1
    return added


def link_offering_cohort(
    session: Session, offering: CourseOffering, cohort_id: int
) -> tuple[CourseOfferingCohort, int]:
    if offering.status in ("completed", "archived"):
        raise HTTPException(status_code=409, detail="教学班已完成或归档，不能关联新行政班")
    cohort = get_cohort_or_404(session, cohort_id)
    if cohort.status != "active":
        raise HTTPException(status_code=409, detail="只能关联有效状态的行政班")
    link = session.exec(
        select(CourseOfferingCohort).where(
            CourseOfferingCohort.offering_id == offering.id,
            CourseOfferingCohort.cohort_id == cohort_id,
        )
    ).first()
    if link is None:
        link = CourseOfferingCohort(offering_id=int(offering.id or 0), cohort_id=cohort_id)
        session.add(link)
        session.flush()
    added = _sync_cohort_rows(session, offering, cohort_id)
    session.commit()
    session.refresh(link)
    return link, added


def sync_offering_cohort(
    session: Session, offering: CourseOffering, cohort_id: int
) -> int:
    if offering.status in ("completed", "archived"):
        raise HTTPException(status_code=409, detail="教学班已完成或归档，不能同步名单")
    link = session.exec(
        select(CourseOfferingCohort).where(
            CourseOfferingCohort.offering_id == offering.id,
            CourseOfferingCohort.cohort_id == cohort_id,
        )
    ).first()
    if link is None:
        raise HTTPException(status_code=404, detail="该行政班未关联到当前教学班")
    added = _sync_cohort_rows(session, offering, cohort_id)
    session.commit()
    return added


def unlink_offering_cohort(session: Session, offering: CourseOffering, cohort_id: int) -> None:
    link = session.exec(
        select(CourseOfferingCohort).where(
            CourseOfferingCohort.offering_id == offering.id,
            CourseOfferingCohort.cohort_id == cohort_id,
        )
    ).first()
    if link is None:
        raise HTTPException(status_code=404, detail="该行政班未关联到当前教学班")
    # 只解除关联，已写入教学班成员表的名单快照保留
    session.delete(link)
    session.commit()


# ---------------------------------------------------------------------------
# 教师分配
# ---------------------------------------------------------------------------


def list_offering_teachers(session: Session, offering_id: int) -> list[dict]:
    rows = list(
        session.exec(
            select(CourseOfferingTeacher)
            .where(CourseOfferingTeacher.offering_id == offering_id)
            .order_by(CourseOfferingTeacher.id.asc())  # type: ignore[attr-defined]
        ).all()
    )
    ids = {row.teacher_id for row in rows}
    users = {
        int(u.id): u
        for u in session.exec(select(User).where(User.id.in_(ids))).all()  # type: ignore[attr-defined]
        if u.id is not None
    } if ids else {}
    return [teacher_payload(row, users.get(row.teacher_id)) for row in rows]


def assign_teacher(
    session: Session,
    offering: CourseOffering,
    *,
    teacher_id: int,
    teaching_role: str,
) -> CourseOfferingTeacher:
    if teaching_role not in TEACHING_ROLES:
        raise HTTPException(
            status_code=422, detail=f"教学角色必须是 {'/'.join(TEACHING_ROLES)}"
        )
    if offering.status == "archived":
        raise HTTPException(status_code=409, detail="教学班已归档，不能调整教师")
    target = session.get(User, teacher_id)
    if target is None:
        raise HTTPException(status_code=404, detail="教师用户不存在")
    if target.role not in (UserRole.TEACHER, UserRole.ADMIN):
        raise HTTPException(status_code=422, detail="只有教师或管理员账号可以被分配为任课教师")
    if not target.is_active:
        raise HTTPException(status_code=422, detail="该教师账号已停用")
    active = active_teacher_assignment(session, int(offering.id or 0), teacher_id)
    if active is not None:
        # 调整已有有效分配的角色：保留同一条 active 记录，历史由退出记录保留
        active.teaching_role = teaching_role
        session.add(active)
        session.commit()
        session.refresh(active)
        return active
    row = CourseOfferingTeacher(
        offering_id=int(offering.id or 0),
        teacher_id=teacher_id,
        teaching_role=teaching_role,
        is_active=True,
    )
    session.add(row)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="该教师已在本教学班任教") from None
    session.refresh(row)
    return row


def remove_teacher(
    session: Session, offering: CourseOffering, teacher_id: int
) -> CourseOfferingTeacher:
    active = active_teacher_assignment(session, int(offering.id or 0), teacher_id)
    if active is None:
        raise HTTPException(status_code=404, detail="该教师不在本教学班有效任职")
    active.is_active = False
    active.ended_at = utcnow()
    session.add(active)
    session.commit()
    session.refresh(active)
    return active


# ---------------------------------------------------------------------------
# 教学班成员
# ---------------------------------------------------------------------------


def list_offering_members(
    session: Session,
    offering_id: int,
    *,
    query: Optional[str] = None,
    status: str = "active",
) -> list[dict]:
    statement = select(CourseOfferingMember).where(
        CourseOfferingMember.offering_id == offering_id
    )
    if status != "all":
        statement = statement.where(CourseOfferingMember.status == status)
    rows = list(
        session.exec(
            statement.order_by(CourseOfferingMember.id.asc())  # type: ignore[attr-defined]
        ).all()
    )
    ids = {row.student_id for row in rows}
    users = {
        int(u.id): u
        for u in session.exec(select(User).where(User.id.in_(ids))).all()  # type: ignore[attr-defined]
        if u.id is not None
    } if ids else {}
    payload = [member_payload_offering(row, users.get(row.student_id)) for row in rows]
    if query:
        keyword = query.strip().lower()
        payload = [
            row
            for row in payload
            if keyword in str(row.get("username", "")).lower()
            or keyword in str(row.get("email", "")).lower()
            or keyword in str(row.get("student_id", ""))
        ]
    return payload


def add_offering_member(
    session: Session,
    offering: CourseOffering,
    *,
    student_id: int,
    source: str = "manual",
) -> tuple[CourseOfferingMember, bool]:
    """添加学生到教学班；返回 (记录, 是否重新激活)。"""
    if source not in ENROLLMENT_SOURCES:
        raise HTTPException(status_code=422, detail="无效的选课来源")
    if offering.status in ("completed", "archived"):
        raise HTTPException(status_code=409, detail="教学班已完成或归档，不能添加学生")
    student = session.get(User, student_id)
    if student is None:
        raise HTTPException(status_code=404, detail="学生用户不存在")
    if student.role != UserRole.STUDENT:
        raise HTTPException(status_code=422, detail="只有学生账号可以加入教学班")
    if not student.is_active:
        raise HTTPException(status_code=422, detail="该学生账号已停用")
    existing = session.exec(
        select(CourseOfferingMember).where(
            CourseOfferingMember.offering_id == offering.id,
            CourseOfferingMember.student_id == student_id,
        )
    ).first()
    if existing is not None:
        if existing.status == "active":
            raise HTTPException(status_code=409, detail="该学生已在本教学班")
        existing.status = "active"
        existing.withdrawn_at = None
        existing.enrollment_source = source
        existing.enrolled_at = utcnow()
        session.add(existing)
        session.commit()
        session.refresh(existing)
        return existing, True
    row = CourseOfferingMember(
        offering_id=int(offering.id or 0),
        student_id=student_id,
        enrollment_source=source,
        status="active",
    )
    session.add(row)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="该学生已在本教学班") from None
    session.refresh(row)
    return row, False


def remove_offering_member(
    session: Session, offering: CourseOffering, student_id: int
) -> CourseOfferingMember:
    row = active_membership(session, int(offering.id or 0), student_id)
    if row is None:
        raise HTTPException(status_code=404, detail="该学生不在本教学班")
    row.status = "withdrawn"
    row.withdrawn_at = utcnow()
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def join_offering_by_code(session: Session, user: User, code: str) -> CourseOffering:
    """学生通过邀请码加入有效教学班；无效/过期邀请码拒绝。"""
    if user.role != UserRole.STUDENT:
        raise HTTPException(status_code=403, detail="只有学生可以使用邀请码加入教学班")
    normalized = (code or "").strip()
    if not normalized:
        raise HTTPException(status_code=404, detail="邀请码无效")
    offering = session.exec(
        select(CourseOffering).where(CourseOffering.enrollment_code == normalized)
    ).first()
    if offering is None:
        raise HTTPException(status_code=404, detail="邀请码无效")
    if offering.status != "active":
        raise HTTPException(status_code=410, detail="邀请码已过期（教学班不在进行中）")
    term = session.get(AcademicTerm, offering.term_id)
    if term is not None and term.status in ("completed", "archived"):
        raise HTTPException(status_code=410, detail="邀请码已过期（学期已结束）")
    if offering.end_date is not None and date.today() > offering.end_date:
        raise HTTPException(status_code=410, detail="邀请码已过期（教学班已结束）")
    existing = session.exec(
        select(CourseOfferingMember).where(
            CourseOfferingMember.offering_id == offering.id,
            CourseOfferingMember.student_id == user.id,
        )
    ).first()
    if existing is not None and existing.status == "active":
        raise HTTPException(status_code=409, detail="你已加入该教学班")
    add_offering_member(session, offering, student_id=int(user.id or 0), source="invitation")
    return offering


# ---------------------------------------------------------------------------
# 教师端工作台概览
# ---------------------------------------------------------------------------


def dashboard_overview(
    session: Session, actor: User, term_id: Optional[int] = None
) -> dict:
    from app.services.teaching.term import current_term

    term = session.get(AcademicTerm, term_id) if term_id else current_term(session)
    from app.models import AcademicTerm as _Term  # noqa: F401

    if term is None:
        return {
            "current_term": None,
            "offering_count": 0,
            "student_count": 0,
            "pending_grading_count": 0,
            "open_task_count": 0,
            "recent_activities": [],
        }
    if actor.role == UserRole.ADMIN:
        offerings = list(
            session.exec(
                select(CourseOffering).where(CourseOffering.term_id == term.id)
            ).all()
        )
    else:
        assignments = session.exec(
            select(CourseOfferingTeacher).where(
                CourseOfferingTeacher.teacher_id == actor.id,
                CourseOfferingTeacher.is_active == True,  # noqa: E712
            )
        ).all()
        assigned_ids = {row.offering_id for row in assignments}
        offerings = [
            row
            for row in session.exec(
                select(CourseOffering).where(CourseOffering.term_id == term.id)
            ).all()
            if row.id in assigned_ids
        ]
    offering_ids = [int(row.id or 0) for row in offerings]
    student_ids: set[int] = set()
    pending_grading = 0
    open_tasks = 0
    activities: list[dict] = []
    if offering_ids:
        member_rows = session.exec(
            select(CourseOfferingMember).where(
                CourseOfferingMember.offering_id.in_(offering_ids),  # type: ignore[attr-defined]
                CourseOfferingMember.status == "active",
            )
        ).all()
        student_ids = {row.student_id for row in member_rows}
        tasks = list(
            session.exec(
                select(TeachingTask).where(
                    TeachingTask.offering_id.in_(offering_ids)  # type: ignore[attr-defined]
                )
            ).all()
        )
        task_map = {int(t.id or 0): t for t in tasks}
        now = utcnow()
        open_tasks = sum(
            1
            for task in tasks
            if task.status == "published" and (task.due_at is None or task.due_at >= now)
        )
        from app.models import TeachingTaskSubmission

        active_member_ids = student_ids
        submissions = list(
            session.exec(
                select(TeachingTaskSubmission)
                .where(
                    TeachingTaskSubmission.task_id.in_(list(task_map.keys()))  # type: ignore[attr-defined]
                )
                .order_by(TeachingTaskSubmission.id.desc())  # type: ignore[attr-defined]
                .limit(50)
            ).all()
        ) if task_map else []
        pending_grading = sum(
            1
            for row in session.exec(
                select(TeachingTaskSubmission)
                .join(TeachingTask, TeachingTask.id == TeachingTaskSubmission.task_id)
                .where(
                    TeachingTask.offering_id.in_(offering_ids),  # type: ignore[attr-defined]
                    TeachingTaskSubmission.grading_status != "graded",
                    TeachingTaskSubmission.student_id.in_(active_member_ids),  # type: ignore[attr-defined]
                )
            ).all()
            if active_member_ids
        )
        offering_name = {int(row.id or 0): row.name for row in offerings}
        for sub in submissions[:10]:
            task = task_map.get(sub.task_id)
            if task is None:
                continue
            activities.append(
                {
                    "kind": "submission",
                    "title": task.title,
                    "offering_id": task.offering_id,
                    "offering_name": offering_name.get(task.offering_id, ""),
                    "student_id": sub.student_id,
                    "submission_id": sub.id,
                    "grading_status": sub.grading_status,
                    "at": iso_utc(sub.submitted_at),
                }
            )
        for task in sorted(
            tasks,
            key=lambda t: t.published_at or t.created_at,
            reverse=True,
        )[:5]:
            if task.published_at:
                activities.append(
                    {
                        "kind": "task_published",
                        "title": task.title,
                        "task_type": task.task_type,
                        "offering_id": task.offering_id,
                        "offering_name": offering_name.get(task.offering_id, ""),
                        "at": iso_utc(task.published_at),
                    }
                )
        activities.sort(key=lambda item: item.get("at") or "", reverse=True)
    return {
        "current_term": term_payload(term),
        "offering_count": len(offerings),
        "student_count": len(student_ids),
        "pending_grading_count": pending_grading,
        "open_task_count": open_tasks,
        "recent_activities": activities[:10],
    }


__all__ = [
    "MANAGING_ROLES",
    "TEACHING_STAFF_ROLES",
    "active_member_ids",
    "active_membership",
    "active_teacher_assignment",
    "add_offering_member",
    "any_teacher_assignment",
    "archive_offering",
    "assign_teacher",
    "create_offering",
    "dashboard_overview",
    "get_offering_or_404",
    "join_offering_by_code",
    "link_offering_cohort",
    "list_offering_members",
    "list_offering_teachers",
    "list_offerings",
    "member_payload_offering",
    "offering_payload",
    "offering_teacher_role",
    "remove_offering_member",
    "remove_teacher",
    "require_offering_manager",
    "require_offering_student",
    "require_offering_teacher",
    "require_offering_view",
    "sync_offering_cohort",
    "unlink_offering_cohort",
    "update_offering",
]

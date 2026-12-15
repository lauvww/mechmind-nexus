"""学期教学班（Course Offering）及成员 / 教师 / 行政班关联。

教学班是**某学期、某课程、由指定教师负责、面向一批学生**的具体教学单元：
- 课程（Course）通过教学班与学期关联，课程本身不绑学期、不绑行政班；
- 行政班（StudentCohort）通过 ``mm_course_offering_cohort`` 关联教学班，
  关联时把行政班当前 active 成员批量写入教学班成员表形成名单快照；
- 教师通过 ``mm_course_offering_teacher`` 获得教学班内授权身份
  （lead / instructor / assistant），不改变全局角色，也不扩大课程知识库编辑权；
- 实际选课名单以 ``mm_course_offering_member`` 为准，对 (offering, student)
  唯一，移除学生只置 withdrawn 保留历史。

历史不删除：教学班可归档；教师退出/调整保留旧分配记录；学生移除保留旧行与
历史作答。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlmodel import Field, SQLModel

from app.models.user import utcnow

OFFERING_STATUSES: tuple[str, ...] = ("draft", "active", "completed", "archived")
TEACHING_ROLES: tuple[str, ...] = ("lead", "instructor", "assistant")
ENROLLMENT_SOURCES: tuple[str, ...] = ("cohort_sync", "invitation", "manual")
OFFERING_MEMBER_STATUSES: tuple[str, ...] = ("active", "withdrawn")


class CourseOffering(SQLModel, table=True):
    """学期教学班。"""

    __tablename__ = "mm_course_offering"
    __table_args__ = (
        UniqueConstraint("course_id", "term_id", "section_name", name="ux_mm_offering_section"),
        Index("ix_mm_offering_term", "term_id", "status"),
        Index("ix_mm_offering_course", "course_id"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    course_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("mm_course.id", ondelete="CASCADE"), nullable=False
        )
    )
    term_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_academic_term.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    section_name: str = Field(max_length=64)
    name: str = Field(max_length=200)
    description: str = Field(default="", sa_column=Column(Text, nullable=False))
    enrollment_code: str = Field(
        sa_column=Column(String(64), unique=True, nullable=False, index=True)
    )
    # draft | active | completed | archived
    status: str = Field(default="active", max_length=16)
    start_date: Optional[date] = Field(default=None, sa_column=Column(Date, nullable=True))
    end_date: Optional[date] = Field(default=None, sa_column=Column(Date, nullable=True))
    created_by: Optional[int] = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("mm_user.id", ondelete="SET NULL"), nullable=True),
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


class CourseOfferingCohort(SQLModel, table=True):
    """教学班 ↔ 行政班（多对多）。"""

    __tablename__ = "mm_course_offering_cohort"
    __table_args__ = (
        UniqueConstraint("offering_id", "cohort_id", name="ux_mm_offering_cohort"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    offering_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_course_offering.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    cohort_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_student_cohort.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


class CourseOfferingTeacher(SQLModel, table=True):
    """教学班内教师身份（lead 主讲 / instructor 任课 / assistant 助教）。

    ``assistant`` 只是教学班内授权，不新增全局角色；退出保留记录（is_active=False）。
    """

    __tablename__ = "mm_course_offering_teacher"
    __table_args__ = (
        Index("ix_mm_offering_teacher_offering", "offering_id", "is_active"),
        Index("ix_mm_offering_teacher_teacher", "teacher_id", "is_active"),
        Index(
            "ux_mm_offering_teacher_active",
            "offering_id",
            "teacher_id",
            unique=True,
            sqlite_where=text("is_active = 1"),
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    offering_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_course_offering.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    teacher_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("mm_user.id", ondelete="CASCADE"), nullable=False
        )
    )
    # lead | instructor | assistant
    teaching_role: str = Field(default="instructor", max_length=16)
    assigned_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    ended_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime, nullable=True)
    )
    is_active: bool = Field(
        default=True, sa_column=Column(Boolean, nullable=False, default=True)
    )


class CourseOfferingMember(SQLModel, table=True):
    """教学班实际选课成员（名单快照）。"""

    __tablename__ = "mm_course_offering_member"
    __table_args__ = (
        UniqueConstraint("offering_id", "student_id", name="ux_mm_offering_member"),
        Index("ix_mm_offering_member_offering", "offering_id", "status"),
        Index("ix_mm_offering_member_student", "student_id", "status"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    offering_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_course_offering.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    student_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("mm_user.id", ondelete="CASCADE"), nullable=False
        )
    )
    # cohort_sync | invitation | manual
    enrollment_source: str = Field(default="manual", max_length=16)
    enrolled_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    withdrawn_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime, nullable=True)
    )
    # active | withdrawn
    status: str = Field(default="active", max_length=16)


__all__ = [
    "CourseOffering",
    "CourseOfferingCohort",
    "CourseOfferingMember",
    "CourseOfferingTeacher",
    "ENROLLMENT_SOURCES",
    "OFFERING_MEMBER_STATUSES",
    "OFFERING_STATUSES",
    "TEACHING_ROLES",
]

"""行政班模型（Student Cohort）与成员历史。

行政班只负责学生组织管理：专业、年级、入学年份、学生名单。
它不绑定课程、不绑定任课教师，也不能直接当作学期教学班使用。

成员记录保留历史变化：
- 同一学生同一时间只能有一个 ``active`` 行政班（数据库唯一部分索引兜底）；
- 转班/退出不删除旧行，只把旧行状态改为 ``transferred`` / ``removed`` 并写
  ``left_at``，再为新行政班插入新的 ``active`` 记录。
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    text,
)
from sqlmodel import Field, SQLModel

from app.models.user import utcnow

COHORT_STATUSES: tuple[str, ...] = ("active", "archived")
COHORT_MEMBER_STATUSES: tuple[str, ...] = ("active", "transferred", "removed", "graduated")


class StudentCohort(SQLModel, table=True):
    """行政班。"""

    __tablename__ = "mm_student_cohort"
    __table_args__ = (
        Index("ix_mm_cohort_code", "cohort_code", unique=True),
        Index("ix_mm_cohort_status", "status"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(max_length=200)
    cohort_code: str = Field(max_length=64)
    major: str = Field(default="", max_length=120)
    grade: str = Field(default="", max_length=32)
    enrollment_year: Optional[int] = Field(default=None)
    # active | archived
    status: str = Field(default="active", max_length=16)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


class CohortMember(SQLModel, table=True):
    """学生 ↔ 行政班 归属记录（保留历史）。"""

    __tablename__ = "mm_cohort_member"
    __table_args__ = (
        Index("ix_mm_cohort_member_cohort", "cohort_id", "status"),
        Index("ix_mm_cohort_member_user", "user_id", "status"),
        # 同一时间只能属于一个有效行政班：转班必须先把旧记录置为非 active。
        Index(
            "ux_mm_cohort_member_active_user",
            "user_id",
            unique=True,
            sqlite_where=text("status = 'active'"),
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    cohort_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_student_cohort.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    user_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("mm_user.id", ondelete="CASCADE"), nullable=False
        )
    )
    joined_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    left_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime, nullable=True)
    )
    # active | transferred | removed | graduated
    status: str = Field(default="active", max_length=16)


__all__ = [
    "COHORT_MEMBER_STATUSES",
    "COHORT_STATUSES",
    "CohortMember",
    "StudentCohort",
]

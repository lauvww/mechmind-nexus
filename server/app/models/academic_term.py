"""教学组织：学期模型（学年 / 学期 / 起止日期 / 状态）。

学期是教学班的时间维度，独立于课程与行政班。学期结束后状态改为
``archived`` 归档，不删除，历史教学班与学习记录继续保留。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import Column, Date, DateTime, Index, String, UniqueConstraint
from sqlmodel import Field, SQLModel

from app.models.user import utcnow

TERM_STATUSES: tuple[str, ...] = ("draft", "active", "completed", "archived")


class AcademicTerm(SQLModel, table=True):
    """学期（例如 2026-2027 学年第一学期）。"""

    __tablename__ = "mm_academic_term"
    __table_args__ = (
        UniqueConstraint("academic_year", "term_name", name="ux_mm_term_year_name"),
        Index("ix_mm_term_status", "status"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    academic_year: str = Field(max_length=32)
    term_name: str = Field(max_length=64)
    start_date: Optional[date] = Field(default=None, sa_column=Column(Date, nullable=True))
    end_date: Optional[date] = Field(default=None, sa_column=Column(Date, nullable=True))
    # draft | active | completed | archived
    status: str = Field(default="active", max_length=16)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


__all__ = ["AcademicTerm", "TERM_STATUSES"]

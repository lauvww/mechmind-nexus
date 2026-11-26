"""课程域模型：课程 → 章节 → 知识点（三级结构）。

``uuid`` 对外暴露（前端路由与检索都以 uuid 为准），
``id`` 仅内部关联使用，避免暴露连续主键。
"""

from __future__ import annotations

import uuid as uuid_lib
from datetime import datetime
from typing import Optional

from sqlalchemy import JSON, Column, DateTime, ForeignKey, Index, Integer, String, Text
from sqlmodel import Field, SQLModel

from app.models.user import utcnow


def new_uuid(prefix: str) -> str:
    """生成带前缀的 uuid，例如 ``course_9f2c...``。"""
    return f"{prefix}_{uuid_lib.uuid4().hex[:20]}"


class CourseStatus:
    """课程状态常量。"""

    DRAFT = "draft"
    PUBLISHED = "published"
    ARCHIVED = "archived"



class Course(SQLModel, table=True):
    """一门课程。"""

    __tablename__ = "mm_course"
    __table_args__ = (Index("ix_mm_course_status", "status"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    course_uuid: str = Field(
        default_factory=lambda: new_uuid("course"),
        sa_column=Column(String(64), unique=True, nullable=False, index=True),
    )
    title: str = Field(max_length=255)
    description: str = Field(default="", sa_column=Column(Text, nullable=False))
    cover: str = Field(default="", max_length=500)
    status: str = Field(default=CourseStatus.DRAFT, max_length=16)
    # 授课教师；教师只能编辑自己的课程，管理员可以编辑全部
    owner_id: Optional[int] = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("mm_user.id", ondelete="SET NULL"), nullable=True),
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


class Chapter(SQLModel, table=True):
    """课程下的一章。"""

    __tablename__ = "mm_chapter"
    __table_args__ = (Index("ix_mm_chapter_course_order", "course_id", "order_index"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    course_id: int = Field(
        sa_column=Column(Integer, ForeignKey("mm_course.id", ondelete="CASCADE"), nullable=False)
    )
    chapter_uuid: str = Field(
        default_factory=lambda: new_uuid("chapter"),
        sa_column=Column(String(64), unique=True, nullable=False, index=True),
    )
    title: str = Field(max_length=255)
    description: str = Field(default="", sa_column=Column(Text, nullable=False))
    order_index: int = Field(default=1)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


class KnowledgePoint(SQLModel, table=True):
    """知识点（可挂在章节下，也可直接挂在课程下）。

    仍然保留 ``course_uuid``：检索索引、路径、资源都以课程 uuid 为分区键，
    这样一次查询就能取到整门课程的全部知识点，不必先联表章节。
    """

    __tablename__ = "mm_knowledge_point"
    __table_args__ = (
        Index("ix_mm_kp_course_code", "course_uuid", "code", unique=True),
        Index("ix_mm_kp_chapter", "chapter_id"),
        Index("ix_mm_kp_parent", "course_uuid", "parent_code"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    course_uuid: str = Field(default="", max_length=64, index=True)
    chapter_id: Optional[int] = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("mm_chapter.id", ondelete="SET NULL"), nullable=True),
    )
    chapter: str = Field(default="", max_length=255)
    # 知识点编码，同一课程内唯一，例如 "1"、"1.2"
    code: str = Field(default="", max_length=64)
    parent_code: Optional[str] = Field(default=None, max_length=64)
    title: str = Field(max_length=255)
    objectives: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    # easy | medium | hard
    difficulty: str = Field(default="medium", max_length=16)
    keywords: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    content: str = Field(default="", sa_column=Column(Text, nullable=False))
    order_index: int = Field(default=0)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


__all__ = ["Chapter", "Course", "CourseStatus", "KnowledgePoint", "new_uuid"]

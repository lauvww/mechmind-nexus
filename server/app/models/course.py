"""课程域模型：课程 → 章级知识点（两级结构）。

``uuid`` 对外暴露（前端路由与检索都以 uuid 为准），
``id`` 仅内部关联使用，避免暴露连续主键。

**没有独立的 Chapter 表**：一门课直接包含章级知识点，``chapter_no`` 记录
它在教材里的章序号，``sort_order`` 决定展示顺序。小节级拆分不再入库——
知识内容由 :mod:`app.models.knowledge` 的规范知识内容承载，通过多对多关联
挂到知识点上。
"""

from __future__ import annotations

import uuid as uuid_lib
from datetime import datetime
from typing import Optional

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, Text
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


class PointStatus:
    """知识点状态常量（与课程状态同义，便于教师按章隐藏未定稿内容）。"""

    DRAFT = "draft"
    PUBLISHED = "published"
    ARCHIVED = "archived"


class Course(SQLModel, table=True):
    """一门正式课程。

    ``category`` 是专业方向（机械基础与设计 / 机械制造与材料成型 / 汽车工程），
    是展示与管理字段，不单独建专业层级表。
    """

    __tablename__ = "mm_course"
    __table_args__ = (
        Index("ix_mm_course_status", "status"),
        Index("ix_mm_course_category", "category"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    course_uuid: str = Field(
        default_factory=lambda: new_uuid("course"),
        sa_column=Column(String(64), unique=True, nullable=False, index=True),
    )
    name: str = Field(max_length=255)
    category: str = Field(default="", max_length=64)
    description: str = Field(default="", sa_column=Column(Text, nullable=False))
    sort_order: int = Field(default=0)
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


class KnowledgePoint(SQLModel, table=True):
    """章级知识点：一门课程的一章，也是资源生成与检索的最小教学单元。

    - ``code`` 在同一课程内唯一（沿用迁移前的教材编码，如 ``y10``）；
    - ``chapter_no`` 是教材章序号，``sort_order`` 是展示顺序；
    - ``group_label`` 用于“一门课合并多本教材”的场景（工程力学的理论力学 /
      材料力学）：两本书各自从第 1 章编号，必须靠分组标签区分，不能靠前端特判；
    - 不设置父子层级：小节内容由规范知识内容承载，不再单独建知识点。
    """

    __tablename__ = "mm_knowledge_point"
    __table_args__ = (
        Index("ix_mm_kp_course_code", "course_id", "code", unique=True),
        Index("ix_mm_kp_course_sort", "course_id", "sort_order"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    course_id: int = Field(
        sa_column=Column(Integer, ForeignKey("mm_course.id", ondelete="CASCADE"), nullable=False)
    )
    code: str = Field(min_length=1, max_length=64)
    title: str = Field(max_length=255)
    description: str = Field(default="", sa_column=Column(Text, nullable=False))
    chapter_no: int = Field(default=0)
    sort_order: int = Field(default=0)
    # 教材分组（例如“理论力学”“材料力学”）；空字符串表示课程只有一本教材
    group_label: str = Field(default="", max_length=64)
    status: str = Field(default=PointStatus.PUBLISHED, max_length=16)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


__all__ = [
    "Course",
    "CourseStatus",
    "KnowledgePoint",
    "PointStatus",
    "new_uuid",
]

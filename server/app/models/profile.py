"""机理智枢：学习情况模型。

六个画像维度由 A3 赛题要求固定，键名不可更改：
``knowledge_base``（知识基础）、``cognitive_style``（认知风格）、``pace``（学习节奏）、
``goal``（学习目标）、``weaknesses``（薄弱环节）、``interests``（兴趣方向）。

每一维同时保存置信度（0~1），供前端展示"信息是否可信"以及后续教师干预使用。

学习情况由学习助手在每次提问时静默更新（见 ``services/agents/profile.py``），
不再有独立的"画像对话"记录表。
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, JSON, Text
from sqlmodel import Field, SQLModel

from app.models.user import utcnow

# 画像的六个固定维度键，顺序即前端展示顺序。
PROFILE_DIMENSIONS: tuple[str, ...] = (
    "knowledge_base",
    "cognitive_style",
    "pace",
    "goal",
    "weaknesses",
    "interests",
)


class LearningProfile(SQLModel, table=True):
    """用户的学习画像（一人一条）。

    ``dimensions`` 形如 ``{"goal": "...", "interests": [...]}``；
    ``confidence`` 形如 ``{"goal": 0.9, "interests": 0.4}``，缺省维度视为未采集。
    """

    __tablename__ = "mm_learning_profile"
    __table_args__ = (Index("ix_mm_profile_user", "user_id", unique=True),)

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(
        sa_column=Column(Integer, ForeignKey("mm_user.id", ondelete="CASCADE"), nullable=False)
    )
    dimensions: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    confidence: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    # 最近一次更新画像的执行者标识：agent:<run_id> 或 rule:<原因>
    # 乐观并发版本号 + 上一句已处理文本的指纹：
    # 两轮问答几乎同时完成时，靠 revision 做条件更新，避免后写的覆盖先写的；
    # 靠 last_evidence_hash 去重，同一句话不会重复记。
    revision: int = Field(default=0)
    last_evidence_hash: str = Field(default="", max_length=64)
    updated_by_agent: str = Field(default="", max_length=120)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


__all__ = ["PROFILE_DIMENSIONS", "LearningProfile"]

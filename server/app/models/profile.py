"""机理智枢：学习画像与画像对话消息模型。

六个画像维度由 A3 赛题要求固定，键名不可更改：
``knowledge_base``（知识基础）、``cognitive_style``（认知风格）、``pace``（学习节奏）、
``goal``（学习目标）、``weaknesses``（薄弱环节）、``interests``（兴趣方向）。

每一维同时保存置信度（0~1），供前端展示"画像是否可信"以及后续教师干预使用。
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
    updated_by_agent: str = Field(default="", max_length=120)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


class ProfileMessage(SQLModel, table=True):
    """画像对话历史（一轮问答两条：user / assistant）。"""

    __tablename__ = "mm_profile_message"
    __table_args__ = (Index("ix_mm_profile_message_user", "user_id", "created_at"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(
        sa_column=Column(Integer, ForeignKey("mm_user.id", ondelete="CASCADE"), nullable=False)
    )
    # user | assistant
    role: str = Field(default="user", max_length=16)
    content: str = Field(default="", sa_column=Column(Text, nullable=False))
    # 该条消息产生的 agent 运行 id（assistant 消息才有）
    agent_run_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer, ForeignKey("mm_agent_run.id", ondelete="SET NULL"), nullable=True
        ),
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


__all__ = ["PROFILE_DIMENSIONS", "LearningProfile", "ProfileMessage"]

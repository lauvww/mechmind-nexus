"""机理智枢：章节学习进度模型（按用户 × 章级知识点记录）。

口径（与任务书一致，2026-11-29 课程学习中心落地）：

- **首次进入章节**建立 ``in_progress`` 记录，只写 ``first_accessed_at`` /
  ``last_accessed_at``；
- **重复进入**只更新 ``last_accessed_at``，不改变状态，也不会把 ``completed``
  打回 ``in_progress``；
- **只有明确的用户动作**才写 ``completed``：章节页的「完成本章」，以及学习路径里
  完成该知识点对应步骤（``POST /paths/steps/{id}/complete``，既有可靠完成条件）。
  浏览章节、答错一题都不会改变完成状态。

``mm_knowledge_point_progress`` 是**新增**的最小表：课程进度按这里的真实章节记录
计算，不再用知识内容（chunk）条数近似。

唯一约束 ``(user_id, knowledge_point_id)``：一名用户对一章只有一条记录，
重复进入走更新而不是插入，避免同一章出现多条进度互相覆盖。
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlmodel import Field, SQLModel

from app.models.user import utcnow


class ProgressStatus:
    """章节学习状态。

    ``NOT_STARTED`` 只是"没有任何记录"的展示口径，不落库——没有记录就等于未开始，
    不需要为 165 个知识点预先插 165 行。
    """

    NOT_STARTED = "not_started"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"


class KnowledgePointProgress(SQLModel, table=True):
    """一名用户在一门课程某一章上的学习进度。"""

    __tablename__ = "mm_knowledge_point_progress"
    __table_args__ = (
        # 一名用户对同一章只有一条记录：重复进入更新，不插入
        UniqueConstraint("user_id", "knowledge_point_id", name="ux_mm_kp_progress_user_kp"),
        Index("ix_mm_kp_progress_user_status", "user_id", "status"),
        Index("ix_mm_kp_progress_kp", "knowledge_point_id"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(
        sa_column=Column(Integer, ForeignKey("mm_user.id", ondelete="CASCADE"), nullable=False)
    )
    knowledge_point_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_knowledge_point.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    # not_started 不落库；库里只有 in_progress / completed
    status: str = Field(default=ProgressStatus.IN_PROGRESS, max_length=16)
    first_accessed_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    last_accessed_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    # 只有明确完成才写；未完成保持 NULL（不能用默认值冒充完成时间）
    completed_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime, nullable=True))
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


__all__ = [
    "KnowledgePointProgress",
    "ProgressStatus",
]

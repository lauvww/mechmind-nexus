"""错题本模型：一名学生 × 一道题唯一一条记录，保留与原始作答的关联。

不复制题目正文与完整答案历史：详情/历史作答通过 ``QuizAttempt.details``
按 ``quiz_item_id`` 读取现有作答记录。

状态机：
- 首次答错 → ``new``，wrong_count=1；
- 再次答错 → wrong_count+1，连续正确清零，进入 ``reviewing``；
- 重新练习完整答对 → consecutive_correct_count+1，进入 ``reviewing``；
- 连续两次完整答对 → ``mastered`` 并记录 mastered_at；
- 已掌握后再次答错 → 回到 ``reviewing``，清空连续正确计数，保留历史错误次数。
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, UniqueConstraint
from sqlmodel import Field, SQLModel

from app.models.user import utcnow

WRONG_REVIEW_STATUSES: tuple[str, ...] = ("new", "reviewing", "mastered")


class WrongQuestion(SQLModel, table=True):
    """学生错题记录。"""

    __tablename__ = "mm_wrong_question"
    __table_args__ = (
        UniqueConstraint("user_id", "quiz_item_id", name="ux_mm_wrong_user_item"),
        Index("ix_mm_wrong_user_status", "user_id", "review_status"),
        Index("ix_mm_wrong_last_wrong", "user_id", "last_wrong_at"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("mm_user.id", ondelete="CASCADE"), nullable=False
        )
    )
    quiz_item_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_quiz_item.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    first_wrong_attempt_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("mm_quiz_attempt.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    latest_wrong_attempt_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("mm_quiz_attempt.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    wrong_count: int = Field(default=1)
    consecutive_correct_count: int = Field(default=0)
    # new | reviewing | mastered
    review_status: str = Field(default="new", max_length=16)
    first_wrong_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    last_wrong_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    last_reviewed_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime, nullable=True)
    )
    mastered_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime, nullable=True)
    )
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


__all__ = ["WRONG_REVIEW_STATUSES", "WrongQuestion"]

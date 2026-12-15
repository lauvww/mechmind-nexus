"""教学任务、参与记录、提交记录与任务题目模型。

教学任务必须归属于具体学期教学班（``offering_id``），不直接归属课程或行政班。
支持三类任务：
- ``chapter``：章节学习（绑定一个知识点，学生明确提交后记录任务完成）；
- ``quiz``：练习测评（题目来自现有题库 ``mm_quiz_item``，只存关联与分值，
  不复制题干/答案；实际作答复用 ``mm_quiz_attempt``，提交记录通过
  ``quiz_attempt_id`` 直接关联，不复制答案）；
- ``assignment``：工程作业（文字 + 现有媒体附件，评分要点存在
  ``rubric_json``，AI 建议分 ``ai_score_ratio`` 与教师最终分
  ``teacher_score_ratio`` / ``final_score`` 分开保存）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlmodel import Field, SQLModel

from app.models.user import utcnow

TASK_TYPES: tuple[str, ...] = ("chapter", "quiz", "assignment", "experiment")
TASK_STATUSES: tuple[str, ...] = ("draft", "published", "closed", "archived")
PARTICIPATION_STATUSES: tuple[str, ...] = ("not_started", "in_progress", "submitted", "completed")
GRADING_STATUSES: tuple[str, ...] = ("pending", "ai_suggested", "graded")


class TeachingTask(SQLModel, table=True):
    """教学任务。"""

    __tablename__ = "mm_teaching_task"
    __table_args__ = (
        Index("ix_mm_teaching_task_offering", "offering_id", "status"),
        Index("ix_mm_teaching_task_type", "task_type"),
        Index("ix_mm_teaching_task_due", "due_at"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    offering_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_course_offering.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    # chapter | quiz | assignment
    task_type: str = Field(max_length=16)
    title: str = Field(max_length=300)
    description: str = Field(default="", sa_column=Column(Text, nullable=False))
    knowledge_point_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("mm_knowledge_point.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    # 实验任务关联的虚拟实验（task_type == "experiment" 时必填）
    experiment_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("mm_3d_experiment.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    start_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime, nullable=True))
    due_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime, nullable=True))
    # draft | published | closed | archived
    status: str = Field(default="draft", max_length=16)
    # 0 表示不限制次数
    max_attempts: int = Field(default=1)
    total_points: float = Field(default=100.0)
    # 工程作业评分要点：[{name, points, description, key_condition}]
    rubric_json: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    allow_resubmission: bool = Field(
        default=False, sa_column=Column(Boolean, nullable=False, default=False)
    )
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
    published_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime, nullable=True)
    )


class TeachingTaskQuestion(SQLModel, table=True):
    """测验任务 ↔ 现有题库题目（不复制题干正文）。"""

    __tablename__ = "mm_teaching_task_question"
    __table_args__ = (
        UniqueConstraint("task_id", "quiz_item_id", name="ux_mm_task_question"),
        Index("ix_mm_task_question_task", "task_id", "order_index"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    task_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_teaching_task.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    quiz_item_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_quiz_item.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    points: float = Field(default=1.0)
    order_index: int = Field(default=1)


class TeachingTaskParticipation(SQLModel, table=True):
    """学生在某教学任务上的参与/完成状态（独立于全局章节进度）。"""

    __tablename__ = "mm_teaching_task_participation"
    __table_args__ = (
        UniqueConstraint("task_id", "student_id", name="ux_mm_task_participation"),
        Index("ix_mm_task_participation_student", "student_id", "status"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    task_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_teaching_task.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    student_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("mm_user.id", ondelete="CASCADE"), nullable=False
        )
    )
    # not_started | in_progress | submitted | completed
    status: str = Field(default="not_started", max_length=16)
    started_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime, nullable=True)
    )
    submitted_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime, nullable=True)
    )
    completed_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime, nullable=True)
    )
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


class TeachingTaskSubmission(SQLModel, table=True):
    """一次任务提交记录（允许多次提交时保留全部历史，不覆盖）。"""

    __tablename__ = "mm_teaching_task_submission"
    __table_args__ = (
        UniqueConstraint("task_id", "student_id", "submission_no", name="ux_mm_task_submission_no"),
        Index("ix_mm_task_submission_task", "task_id", "student_id"),
        Index("ix_mm_task_submission_grading", "grading_status"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    task_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_teaching_task.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    student_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("mm_user.id", ondelete="CASCADE"), nullable=False
        )
    )
    submission_no: int = Field(default=1)
    answer_text: str = Field(default="", sa_column=Column(Text, nullable=False))
    # 现有媒体库 media_uuid 列表，不另建文件存储
    attachment_refs: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    submitted_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    # pending | ai_suggested | graded
    grading_status: str = Field(default="pending", max_length=16)
    # AI 建议分（0~1）与教师最终分（0~1）分开保存，未确认的 AI 建议不作为最终成绩
    ai_score_ratio: Optional[float] = Field(
        default=None, sa_column=Column(Float, nullable=True)
    )
    teacher_score_ratio: Optional[float] = Field(
        default=None, sa_column=Column(Float, nullable=True)
    )
    # 最终得分（按任务满分折算后的分数），仅教师确认/自动批改后写入
    final_score: Optional[float] = Field(
        default=None, sa_column=Column(Float, nullable=True)
    )
    rubric_result_json: dict = Field(
        default_factory=dict, sa_column=Column(JSON, nullable=False)
    )
    ai_feedback: str = Field(default="", sa_column=Column(Text, nullable=False))
    teacher_feedback: str = Field(default="", sa_column=Column(Text, nullable=False))
    graded_by: Optional[int] = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("mm_user.id", ondelete="SET NULL"), nullable=True),
    )
    graded_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime, nullable=True)
    )
    # 测验任务直接关联现有作答记录，不复制学生答案
    quiz_attempt_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("mm_quiz_attempt.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


__all__ = [
    "GRADING_STATUSES",
    "PARTICIPATION_STATUSES",
    "TASK_STATUSES",
    "TASK_TYPES",
    "TeachingTask",
    "TeachingTaskParticipation",
    "TeachingTaskQuestion",
    "TeachingTaskSubmission",
]

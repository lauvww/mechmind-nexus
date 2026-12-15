"""虚拟实验中心模型：实验定义、实验-知识点关联、学生实验记录。

实验配置与学生记录分开：``config_json`` 版本化保存在 ``mm_3d_experiment``，
每次提交/保存的记录写入 ``mm_3d_experiment_attempt``，并携带创建时的
``experiment_version`` 与 ``config_snapshot``，旧记录不因Definition更新而失真。
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Column, DateTime, Float, ForeignKey, Index, Integer, JSON, Text, UniqueConstraint
from sqlmodel import Field, SQLModel

from app.models.user import utcnow

EXPERIMENT_TYPES: tuple[str, ...] = (
    "kinematics",
    "transmission",
    "assembly",
    "engineering_parameter",
)
EXPERIMENT_STATUSES: tuple[str, ...] = ("draft", "published", "offline")
ATTEMPT_STATUSES: tuple[str, ...] = ("in_progress", "submitted")


class Experiment(SQLModel, table=True):
    """虚拟实验定义（教学配置，与 GLB manifest 分开存储）。"""

    __tablename__ = "mm_3d_experiment"
    __table_args__ = (
        Index("ix_mm_experiment_status", "status"),
        Index("ix_mm_experiment_type", "experiment_type"),
        Index("ix_mm_experiment_asset", "asset_id"),
        Index("ix_mm_experiment_creator", "created_by"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    asset_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_asset3d.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    title: str = Field(default="", max_length=300)
    description: str = Field(default="", sa_column=Column(Text, nullable=False))
    # kinematics | transmission | assembly | engineering_parameter
    experiment_type: str = Field(default="kinematics", max_length=32)
    # 教学配置：目标、参数、绑定、输出、步骤、问题、评价标准（版本化）
    config_json: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    config_version: int = Field(default=1)
    # draft | published | offline
    status: str = Field(default="draft", max_length=16)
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


class ExperimentKnowledgePoint(SQLModel, table=True):
    """实验与现有课程知识点多对多关联（不复制课程/知识点结构）。"""

    __tablename__ = "mm_3d_experiment_knowledge_point"
    __table_args__ = (
        UniqueConstraint("experiment_id", "knowledge_point_id", name="ux_mm_experiment_kp"),
        Index("ix_mm_experiment_kp_kp", "knowledge_point_id"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    experiment_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_3d_experiment.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    knowledge_point_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_knowledge_point.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    is_primary: bool = Field(default=False)
    # 该实验在知识点下的展示顺序（越小越靠前）与教学说明
    display_order: int = Field(default=0)
    learning_note: str = Field(default="", sa_column=Column(Text, nullable=False))


class ExperimentAttempt(SQLModel, table=True):
    """一次学生实验记录（参数快照、预测、观察、分析、结果与成绩）。

    ``teaching_task_id`` 可空：自由实验为空，教学任务实验关联现有教学任务。
    每次实验独立保存，不覆盖历史。
    """

    __tablename__ = "mm_3d_experiment_attempt"
    __table_args__ = (
        Index("ix_mm_experiment_attempt_exp_user", "experiment_id", "user_id"),
        Index("ix_mm_experiment_attempt_user_status", "user_id", "status"),
        Index("ix_mm_experiment_attempt_task", "teaching_task_id"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    experiment_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_3d_experiment.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    user_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_user.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    teaching_task_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("mm_teaching_task.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    experiment_version: int = Field(default=1)
    parameter_values: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    prediction_answers: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    observation_data: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    analysis_answers: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    result_json: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    # 创建记录时的实验配置快照（保证配置更新后旧记录仍可按原版本解释）
    config_snapshot: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    score: Optional[float] = Field(default=None, sa_column=Column(Float, nullable=True))
    teacher_score: Optional[float] = Field(default=None, sa_column=Column(Float, nullable=True))
    teacher_feedback: str = Field(default="", sa_column=Column(Text, nullable=False))
    # in_progress | submitted
    status: str = Field(default="in_progress", max_length=16)
    started_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    submitted_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime, nullable=True)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


__all__ = [
    "ATTEMPT_STATUSES",
    "EXPERIMENT_STATUSES",
    "EXPERIMENT_TYPES",
    "Experiment",
    "ExperimentAttempt",
    "ExperimentKnowledgePoint",
]

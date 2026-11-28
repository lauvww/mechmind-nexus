"""机理智枢：学习资源、学习路径、题目、作答、掌握度与 3D 资源模型。

资源类型固定五类（``doc`` / ``mindmap`` / ``quiz`` / ``reading`` / ``animation``），
``status`` 走"生成 → 教师审核"流程：``draft`` 待审、``approved`` 通过、``rejected`` 驳回。
所有资源都必须带 ``citations``，指向知识库中的真实分块。
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, JSON, Text, text
from sqlmodel import Field, SQLModel

from app.models.user import utcnow

# 五类学习资源，与赛题要求一一对应。
RESOURCE_TYPES: tuple[str, ...] = ("doc", "mindmap", "quiz", "reading", "animation")


class LearningResource(SQLModel, table=True):
    """AI 生成（或降级模板生成）的学习资源。

    ``content`` 的结构随 ``resource_type`` 变化，并由 :mod:`app.services.agents.validators`
    做严格结构校验；``validation_error`` 记录最后一次校验失败的原因。
    """

    __tablename__ = "mm_learning_resource"
    __table_args__ = (
        Index("ix_mm_resource_course", "course_uuid"),
        Index("ix_mm_resource_status", "status"),
        Index("ix_mm_resource_kp", "kp_id"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    course_uuid: str = Field(default="", max_length=64, index=True)
    kp_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("mm_knowledge_point.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    owner_user_id: int = Field(
        sa_column=Column(Integer, ForeignKey("mm_user.id", ondelete="CASCADE"), nullable=False)
    )
    # doc | mindmap | quiz | reading | animation
    resource_type: str = Field(default="doc", max_length=32)
    title: str = Field(default="", max_length=500)
    content: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    citations: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    # draft | approved | rejected
    status: str = Field(default="draft", max_length=16)
    # 是否为降级模板产物（无 LLM 时由知识库原文汇编）
    degraded: bool = Field(default=False)
    validation_error: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    reviewed_by: Optional[int] = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("mm_user.id", ondelete="SET NULL"), nullable=True),
    )
    review_note: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    reviewed_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime, nullable=True))
    agent_run_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer, ForeignKey("mm_agent_run.id", ondelete="SET NULL"), nullable=True
        ),
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


class LearningPath(SQLModel, table=True):
    """个性化学习路径（一名用户在某课程下可有多条，``current`` 取最新一条）。"""

    __tablename__ = "mm_learning_path"
    __table_args__ = (
        Index("ix_mm_path_user_course", "user_id", "course_uuid"),
        Index("ix_mm_path_status", "status"),
        # 同一用户在同一课程下只能有一条 active 路径：归档与新插入必须在
        # 同一个事务里完成，数据库这一层再兜一次底。
        Index(
            "ux_mm_path_active",
            "user_id",
            "course_uuid",
            unique=True,
            sqlite_where=text("status = 'active'"),
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(
        sa_column=Column(Integer, ForeignKey("mm_user.id", ondelete="CASCADE"), nullable=False)
    )
    course_uuid: str = Field(default="", max_length=64)
    goal: str = Field(default="", max_length=500)
    rationale: str = Field(default="", sa_column=Column(Text, nullable=False))
    # active | completed | archived
    status: str = Field(default="active", max_length=16)
    degraded: bool = Field(default=False)
    agent_run_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer, ForeignKey("mm_agent_run.id", ondelete="SET NULL"), nullable=True
        ),
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


class LearningPathStep(SQLModel, table=True):
    """路径中的一步，``order_index`` 从 1 开始递增。"""

    __tablename__ = "mm_learning_path_step"
    __table_args__ = (Index("ix_mm_path_step_path", "path_id", "order_index"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    path_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("mm_learning_path.id", ondelete="CASCADE"), nullable=False
        )
    )
    order_index: int = Field(default=1)
    kp_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_knowledge_point.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    # learn | practice | review | assess
    action: str = Field(default="learn", max_length=32)
    est_minutes: int = Field(default=30)
    resource_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("mm_learning_resource.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    # pending | completed
    status: str = Field(default="pending", max_length=16)
    # 为什么排这一步：生成理由，落库并由前端展示
    reason: str = Field(default="", max_length=500)
    completed_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime, nullable=True))
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


class QuizItem(SQLModel, table=True):
    """题库题目。

    资源类型为 ``quiz`` 时，题目同时写进 ``LearningResource.content``（供渲染）
    和本表（供作答批改按 id 取答案）。
    """

    __tablename__ = "mm_quiz_item"
    __table_args__ = (
        Index("ix_mm_quiz_item_kp", "kp_id"),
        Index("ix_mm_quiz_item_resource", "resource_id"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    resource_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("mm_learning_resource.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    kp_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("mm_knowledge_point.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    # single_choice | multi_choice | true_false | short_answer
    question_type: str = Field(default="single_choice", max_length=32)
    stem: str = Field(default="", sa_column=Column(Text, nullable=False))
    options: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    answer: str = Field(default="", sa_column=Column(Text, nullable=False))
    explanation: str = Field(default="", sa_column=Column(Text, nullable=False))
    difficulty: str = Field(default="medium", max_length=16)
    # 主观题评分要点
    rubric: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


class QuizAttempt(SQLModel, table=True):
    """一次作答记录（含逐题批改结果）。"""

    __tablename__ = "mm_quiz_attempt"
    __table_args__ = (
        Index("ix_mm_quiz_attempt_user", "user_id", "created_at"),
        Index("ix_mm_quiz_attempt_resource", "resource_id"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(
        sa_column=Column(Integer, ForeignKey("mm_user.id", ondelete="CASCADE"), nullable=False)
    )
    course_uuid: str = Field(default="", max_length=64)
    resource_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("mm_learning_resource.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    score: float = Field(default=0.0)
    total: int = Field(default=0)
    correct: int = Field(default=0)
    # 逐题结果：[{"quiz_item_id": 1, "correct": true, "score": 1.0, ...}]
    details: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    # 薄弱知识点 id 列表（批改时计算）
    weak_kp_ids: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    degraded: bool = Field(default=False)
    agent_run_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer, ForeignKey("mm_agent_run.id", ondelete="SET NULL"), nullable=True
        ),
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


class MasteryRecord(SQLModel, table=True):
    """知识点掌握度（0~1），用指数滑动平均（EMA）随每次作答更新。"""

    __tablename__ = "mm_mastery_record"
    __table_args__ = (Index("ix_mm_mastery_user_kp", "user_id", "kp_id", unique=True),)

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(
        sa_column=Column(Integer, ForeignKey("mm_user.id", ondelete="CASCADE"), nullable=False)
    )
    kp_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_knowledge_point.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    mastery: float = Field(default=0.0)
    attempts: int = Field(default=0)
    last_score: float = Field(default=0.0)
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


class Asset3D(SQLModel, table=True):
    """3D 教学模型资源：``manifest`` 存模型清单/材质信息，``hotspots`` 存热点标注。"""

    __tablename__ = "mm_asset3d"
    __table_args__ = (
        Index("ix_mm_asset3d_course", "course_uuid"),
        Index("ix_mm_asset3d_kp", "kp_id"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    course_uuid: Optional[str] = Field(default=None, max_length=64)
    kp_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("mm_knowledge_point.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    # 上传者。教师只能改自己上传的模型；管理员不受限。NULL = 建库时导入的历史数据。
    owner_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("mm_user.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    # 归入哪个目录（NULL = 未分类）。目录是数据，见 app.models.asset_category
    category_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("mm_asset_category.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    name: str = Field(default="", max_length=255)
    # 指向媒体库中的 GLB：填 ``MediaFile.media_uuid``，前端拼成 /api/media/{uuid} 加载。
    # 不存"磁盘相对路径"，否则前端无法直接取到文件（曾出现此不一致）。
    glb_path: str = Field(default="", max_length=1000)
    manifest: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    hotspots: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    # draft | published | archived
    status: str = Field(default="draft", max_length=16)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


__all__ = [
    "RESOURCE_TYPES",
    "Asset3D",
    "LearningPath",
    "LearningPathStep",
    "LearningResource",
    "MasteryRecord",
    "QuizAttempt",
    "QuizItem",
]

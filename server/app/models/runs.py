"""机理智枢：Agent 运行轨迹、Token 用量与 LLM 供应商配置模型。

``AgentRun`` 是"可解释性"的落点：每次 AI 生成都会留下输入、输出、引用、
完整 trace（含每步耗时）与 token/成本，前端"执行轨迹"页面直接读这张表。
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, JSON, Numeric, Text, text
from sqlmodel import Field, SQLModel

from app.models.user import utcnow


class AgentRun(SQLModel, table=True):
    """一次 Agent 执行的完整记录（成功、降级、失败都记录）。"""

    __tablename__ = "mm_agent_run"
    __table_args__ = (
        Index("ix_mm_agent_run_user", "user_id", "started_at"),
        Index("ix_mm_agent_run_course", "course_uuid"),
        Index("ix_mm_agent_run_type", "agent_type"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(
        sa_column=Column(Integer, ForeignKey("mm_user.id", ondelete="CASCADE"), nullable=False)
    )
    # profile | resource | path | tutor | assess
    agent_type: str = Field(default="", max_length=32)
    course_uuid: Optional[str] = Field(default=None, max_length=64)
    # running | succeeded | degraded | refused | failed | cancelled
    status: str = Field(default="running", max_length=32)
    input: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    output: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    citations: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    trace: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    prompt_tokens: int = Field(default=0)
    completion_tokens: int = Field(default=0)
    cost_usd: float = Field(default=0.0)
    # 降级原因 / 拒答原因 / 异常信息
    error: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    started_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    finished_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime, nullable=True))


class TokenUsage(SQLModel, table=True):
    """按次记录的 token 消耗，供 ``GET /admin/llm/usage`` 聚合。"""

    __tablename__ = "mm_token_usage"
    __table_args__ = (
        Index("ix_mm_usage_created", "created_at"),
        Index("ix_mm_usage_model", "model"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(
        sa_column=Column(Integer, ForeignKey("mm_user.id", ondelete="CASCADE"), nullable=False)
    )
    provider_id: Optional[int] = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("mm_llm_provider.id", ondelete="SET NULL"), nullable=True),
    )
    model: str = Field(default="", max_length=200)
    agent_run_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer, ForeignKey("mm_agent_run.id", ondelete="SET NULL"), nullable=True
        ),
    )
    prompt_tokens: int = Field(default=0)
    completion_tokens: int = Field(default=0)
    cost_usd: float = Field(default=0.0)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


class LLMProvider(SQLModel, table=True):
    """OpenAI 兼容的 LLM 供应商配置。

    ``api_key_encrypted`` 只存 Fernet 密文；接口层永远只返回掩码，
    任何读接口都不会把明文 key 发出去（含管理员接口）。
    """

    __tablename__ = "mm_llm_provider"
    __table_args__ = (
        # 默认供应商标记最多只能有一个；并发“设为默认”由数据库兜底。
        Index(
            "ux_mm_llm_provider_default",
            "is_default",
            unique=True,
            sqlite_where=text("is_default = 1"),
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(default="", max_length=120)
    base_url: str = Field(default="", max_length=500)
    api_key_encrypted: str = Field(default="", sa_column=Column(Text, nullable=False))
    model_fast: str = Field(default="", max_length=200)
    model_standard: str = Field(default="", max_length=200)
    model_pro: str = Field(default="", max_length=200)
    # 非空时启用向量混合检索（OpenAI 兼容 /embeddings）
    embedding_model: str = Field(default="", max_length=200)
    # 百万 token 单价（美元），用于成本估算；0 表示不计价
    input_price_per_mtok: float = Field(default=0.0, sa_column=Column(Numeric(12, 6), nullable=False))
    output_price_per_mtok: float = Field(default=0.0, sa_column=Column(Numeric(12, 6), nullable=False))
    is_enabled: bool = Field(default=True)
    is_default: bool = Field(default=False)
    last_check_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime, nullable=True))
    last_check_ok: Optional[bool] = Field(default=None)
    last_check_error: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


__all__ = ["AgentRun", "LLMProvider", "TokenUsage"]

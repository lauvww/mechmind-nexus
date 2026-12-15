"""机理智枢：多粒度语义向量索引表（Knowledge Engine 2.0）。

三张表分别承担三个检索粒度，全部使用同一个本地 Granite ONNX 模型与一致的
编码配置（CLS pooling、384 维、L2 归一化、512 token 截断）：

- ``mm_knowledge_point_vector``：知识点级语义向量。每个知识点一行，由该知识点
  关联的有效规范知识内容聚合出的语义描述编码而成；负责识别知识领域与召回
  相关知识范围。
- ``mm_chunk_vector``：知识单元级向量。每条规范知识内容一行，负责召回完整
  知识内容。
- ``mm_semantic_segment``：语义片段级向量。较长知识内容按标题/自然段/句子边界
  生成的语义片段，连同向量存一行；负责精确召回具体知识依据，并能恢复父级内容
  与相邻片段上下文。

每条向量都记录模型、模型版本、维度、编码配置版本、内容版本与索引版本。
内容变化时旧行被标记为 ``stale``（不再参与检索），重新编码后写回新版本。
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlmodel import Field, SQLModel

from app.models.user import utcnow


class KnowledgePointVector(SQLModel, table=True):
    """知识点级语义向量（每个知识点 × 模型版本一行）。"""

    __tablename__ = "mm_knowledge_point_vector"
    __table_args__ = (
        UniqueConstraint("kp_id", "model_name", "model_version", name="ux_mm_kp_vector"),
        Index("ix_mm_kp_vector_model", "model_name", "model_version"),
        Index("ix_mm_kp_vector_status", "status"),
        Index("ix_mm_kp_vector_course", "course_id"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    kp_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_knowledge_point.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    course_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_course.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    model_name: str = Field(default="", max_length=128)
    model_version: str = Field(default="", max_length=64)
    embedding_dimension: int = Field(default=384)
    encoding_config_version: str = Field(default="", max_length=64)
    content_version: str = Field(default="", max_length=64)
    index_version: str = Field(default="", max_length=64)
    # 聚合语义描述（用于审计与复现；实际编码文本）
    description: str = Field(default="", sa_column=Column(Text, nullable=False))
    source_chunk_count: int = Field(default=0)
    vector_data: bytes = Field(sa_column=Column(LargeBinary, nullable=False))
    # ready | stale
    status: str = Field(default="ready", max_length=16)
    encoded_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


class ChunkVector(SQLModel, table=True):
    """知识单元级向量（每条规范知识内容 × 模型版本一行）。

    ``knowledge_point_ids`` 保存建向量时该内容关联的知识点 id（JSON 数组），
    供检索结果带出知识点关联；归属关系仍以 ``mm_chunk_knowledge_point`` 为准。
    """

    __tablename__ = "mm_chunk_vector"
    __table_args__ = (
        UniqueConstraint(
            "chunk_id", "model_name", "model_version", name="ux_mm_chunk_vector"
        ),
        Index("ix_mm_chunk_vector_model", "model_name", "model_version"),
        Index("ix_mm_chunk_vector_chunk", "chunk_id"),
        Index("ix_mm_chunk_vector_status", "status"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    chunk_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_knowledge_chunk.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    model_name: str = Field(default="", max_length=128)
    model_version: str = Field(default="", max_length=64)
    dimension: int = Field(default=384)
    vector_data: bytes = Field(sa_column=Column(LargeBinary, nullable=False))
    # 建向量时的正文指纹（兼容旧字段名；content_version 使用同一口径）
    content_hash: str = Field(default="", max_length=64)
    content_version: str = Field(default="", max_length=64)
    encoding_config_version: str = Field(default="", max_length=64)
    index_version: str = Field(default="", max_length=64)
    knowledge_point_ids: str = Field(
        default="[]", sa_column=Column(Text, nullable=False)
    )
    # ready | stale
    status: str = Field(default="ready", max_length=16)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


class SemanticSegment(SQLModel, table=True):
    """语义片段级索引（片段内容、父子关联、上下文与向量同表一行）。"""

    __tablename__ = "mm_semantic_segment"
    __table_args__ = (
        UniqueConstraint(
            "chunk_id",
            "segment_index",
            "model_name",
            "model_version",
            name="ux_mm_semantic_segment",
        ),
        Index("ix_mm_semantic_segment_parent", "chunk_id", "segment_index"),
        Index("ix_mm_semantic_segment_kp_parent", "parent_knowledge_id"),
        Index("ix_mm_semantic_segment_model", "model_name", "model_version"),
        Index("ix_mm_semantic_segment_status", "status"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    # 父级规范知识内容 id（mm_knowledge_chunk.id）
    chunk_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_knowledge_chunk.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    # 父子关系显式字段：片段所属父知识内容 id（与 chunk_id 同值，语义命名保留）
    parent_knowledge_id: int = Field(default=0)
    # 建索引时关联的知识点 id（JSON 数组，便于候选携带；归属以关联表为准）
    knowledge_point_ids: str = Field(
        default="[]", sa_column=Column(Text, nullable=False)
    )
    # 片段在父内容中的顺序（0 起）
    segment_index: int = Field(default=0)
    # 原始父内容快照（用于溯源与恢复父级完整内容）
    original_content: str = Field(default="", sa_column=Column(Text, nullable=False))
    # 片段文本（用于编码与引用）
    content: str = Field(default="", sa_column=Column(Text, nullable=False))
    # 上下文（JSON：heading_path / before / after / block_types）
    context: str = Field(default="{}", sa_column=Column(Text, nullable=False))
    heading_path: str = Field(default="", max_length=1000)
    content_hash: str = Field(default="", max_length=64)
    char_count: int = Field(default=0)
    token_count: int = Field(default=0)
    model_name: str = Field(default="", max_length=128)
    model_version: str = Field(default="", max_length=64)
    embedding_dimension: int = Field(default=384)
    encoding_config_version: str = Field(default="", max_length=64)
    content_version: str = Field(default="", max_length=64)
    index_version: str = Field(default="", max_length=64)
    vector_data: bytes = Field(sa_column=Column(LargeBinary, nullable=False))
    # ready | stale
    status: str = Field(default="ready", max_length=16)
    encoded_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


class EmbeddingMeta(SQLModel, table=True):
    """索引元数据（key-value）：签名、模型、维度、构建时间等。"""

    __tablename__ = "mm_embedding_meta"

    key: str = Field(primary_key=True, max_length=64)
    value: str = Field(default="", sa_column=Column(String, nullable=False))
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


__all__ = [
    "ChunkVector",
    "EmbeddingMeta",
    "KnowledgePointVector",
    "SemanticSegment",
]

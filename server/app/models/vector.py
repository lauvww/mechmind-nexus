"""机理智枢：分块向量索引表。

一条分块对应一行，``vector_data`` 存 float32 的原始字节（小端，384 维 = 1,536 B）。
选 BLOB 而不是 JSON：全库 21,523 块约 33 MB，JSON 会膨胀到 3~4 倍且解析更慢。

唯一键是 ``(chunk_id, model_name, model_version)``：换模型或换版本后，新向量
与旧向量各自成行，检索按当前模型加载，不会把两个模型的向量混在同一个余弦
空间里算相似度（那等于随机数）。``content_hash`` 记录建向量时的正文指纹，
正文被原地改写（chunk_id 不变）时能识别出来并重建。

**不再存 course_uuid**：分块本身没有课程归属，按课程过滤一律通过
``mm_chunk_knowledge_point`` → ``mm_knowledge_point.course_id`` 关联得到。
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
    UniqueConstraint,
)
from sqlmodel import Field, SQLModel

from app.models.user import utcnow


class ChunkVector(SQLModel, table=True):
    """分块向量（每个分块 × 模型版本一行）。"""

    __tablename__ = "mm_chunk_vector"
    __table_args__ = (
        UniqueConstraint(
            "chunk_id", "model_name", "model_version", name="ux_mm_chunk_vector"
        ),
        Index("ix_mm_chunk_vector_model", "model_name", "model_version"),
        Index("ix_mm_chunk_vector_chunk", "chunk_id"),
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
    # 建向量时的 content_hash：正文被改写（chunk_id 不变）时识别过期
    content_hash: str = Field(default="", max_length=64)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


class EmbeddingMeta(SQLModel, table=True):
    """向量索引的全局元数据（单行 key-value）。

    用途：
    - ``signature``：规范知识内容的指纹。内容重建后指纹变化，
      由 :func:`app.services.knowledge.vector_index.is_fresh` 判断向量是否过期；
    - ``built_at`` / ``model`` / ``dim`` / ``model_version``：运维排查用。
    """

    __tablename__ = "mm_embedding_meta"

    key: str = Field(primary_key=True, max_length=64)
    value: str = Field(default="", sa_column=Column(String, nullable=False))
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


__all__ = ["ChunkVector", "EmbeddingMeta"]

"""机理智枢：分块向量索引表。

一条分块对应一行，``vector`` 存 float32 的原始字节（小端，384 维 = 1,536 B）。
选 BLOB 而不是 JSON：全库 29k 块约 43 MB，JSON 会膨胀到 3~4 倍且解析更慢。

``model`` / ``dim`` 两个字段是**校验用**的：换模型或换维度后，旧向量会被
:func:`app.services.vector_index._load_matrix` 识别为不可用，必须重建，
避免把两个模型的向量放在同一个空间里算余弦相似度（那等于随机数）。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, LargeBinary, String
from sqlmodel import Field, SQLModel

from app.models.user import utcnow


class ChunkVector(SQLModel, table=True):
    """分块向量（每个分块一行）。"""

    __tablename__ = "mm_chunk_vector"
    __table_args__ = (
        Index("ix_mm_chunk_vector_model", "model"),
        Index("ix_mm_chunk_vector_course", "course_uuid"),
    )

    chunk_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_knowledge_chunk.id", ondelete="CASCADE"),
            primary_key=True,
        )
    )
    # 冗余存课程 uuid：建索引/统计/按课程加载矩阵时不必回表 join
    course_uuid: str = Field(default="", max_length=64)
    model: str = Field(default="", max_length=128)
    dim: int = Field(default=384)
    # 分块正文的 sha1：正文被原地改写（未换 chunk_id）时能识别出来并重建
    text_sha: str = Field(default="", max_length=64)
    vector: bytes = Field(sa_column=Column(LargeBinary, nullable=False))
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


class EmbeddingMeta(SQLModel, table=True):
    """向量索引的全局元数据（单行 key-value）。

    用途：
    - ``signature``：分块文本的指纹。资料重建分块后指纹变化，
      由 :func:`app.services.vector_index.is_fresh` 判断向量是否过期；
    - ``built_at`` / ``model`` / ``dim``：运维排查用。
    """

    __tablename__ = "mm_embedding_meta"

    key: str = Field(primary_key=True, max_length=64)
    value: str = Field(default="", sa_column=Column(String, nullable=False))
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


__all__ = ["ChunkVector", "EmbeddingMeta"]

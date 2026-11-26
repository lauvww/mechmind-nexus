"""机理智枢：知识库资料与检索分块模型。

单机构部署（路线 C 精简版）下不再有 ``org_id``：所有数据属于同一所学校，
权限隔离靠用户角色与课程归属实现，而不是多租户字段。

知识点模型在 :mod:`app.models.course` 中（与课程/章节同属课程域），
这里只放知识库相关的资料与分块。
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, JSON, Text
from sqlmodel import Field, SQLModel

from app.models.user import utcnow


class KnowledgeDocument(SQLModel, table=True):
    """知识库资料。

    ``license`` / ``source_type`` / ``filename`` 三个字段用于合规标注：所有进入检索的
    文本都必须能追溯到来源与授权协议，生成内容的引用条目里也会带上这些信息。
    """

    __tablename__ = "mm_knowledge_document"
    __table_args__ = (
        Index("ix_mm_doc_course", "course_uuid"),
        Index("ix_mm_doc_kp", "kp_id"),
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
    title: str = Field(default="", max_length=500)
    # manual | txt | md | pdf
    source_type: str = Field(default="manual", max_length=32)
    # 授权协议/来源说明，例如 "CC BY-NC-SA 4.0 / 课程组自编"
    license: str = Field(default="", max_length=255)
    filename: str = Field(default="", max_length=500)
    raw_text: str = Field(default="", sa_column=Column(Text, nullable=False))
    chunk_count: int = Field(default=0)
    # 最近一次成功建立索引的时间；未索引为 None
    indexed_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime, nullable=True))
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


class KnowledgeChunk(SQLModel, table=True):
    """知识库检索分块（BM25 索引的数据源）。

    ``bm25_terms`` 保存预先切好的词项，重建索引时直接复用，避免重复分词；
    ``text`` 保存原始分块文本，供引用摘录与上下文拼接使用。
    """

    __tablename__ = "mm_knowledge_chunk"
    __table_args__ = (
        Index("ix_mm_chunk_course", "course_uuid"),
        Index("ix_mm_chunk_doc", "document_id", "chunk_index"),
        Index("ix_mm_chunk_kp", "kp_id"),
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
    document_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_knowledge_document.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    chunk_index: int = Field(default=0)
    text: str = Field(default="", sa_column=Column(Text, nullable=False))
    # 以字符/词表估算的 token 数，用于上下文预算与统计
    tokens: int = Field(default=0)
    bm25_terms: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


__all__ = ["KnowledgeChunk", "KnowledgeDocument"]

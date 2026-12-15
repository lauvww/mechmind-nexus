"""机理智枢：规范知识内容、知识点关联与索引状态模型。

知识库的底层口径（2026-11-27 重构后）：

- **知识内容独立存在**：:class:`KnowledgeChunk` 只描述"一段知识"，不保存
  书名、作者、出版社、文件名、原路径、页码、原文件哈希——来源信息只登记在
  语料台账与 ``.meta.yaml`` 里，不进数据库、不进检索。
- **内容与知识点多对多**：:class:`ChunkKnowledgePoint` 让同一段正文同时服务
  多个知识点（含跨课程的辅助资料），不再把内容复制多份。
- **知识点之间可建教学关联**：:class:`KnowledgePointRelation` 表达前置
  （prerequisite，有方向）与相关/拓展（无向，写入时去重）。
- **索引状态可追溯**：:class:`KnowledgeIndex` 记录知识点 / 知识单元 / 语义片段
  三粒度向量索引的构建版本，便于重建失败不破坏当前有效索引。

单机构部署下没有 ``org_id``：所有数据属于同一所学校，
权限隔离靠用户角色与课程归属实现，而不是多租户字段。
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
)
from sqlmodel import Field, SQLModel

from app.models.user import utcnow

# 内容类型：正文 / 公式 / 例题 / 参考资料摘录
CONTENT_TYPES: tuple[str, ...] = ("text", "formula", "example", "reference")
# 质量状态：待审 / 通过 / 驳回
QUALITY_STATUSES: tuple[str, ...] = ("pending", "approved", "rejected")
# 内容发布状态
CHUNK_STATUSES: tuple[str, ...] = ("draft", "published", "archived")
# 内容与知识点的关联类型
RELATION_TYPES: tuple[str, ...] = ("core", "supplementary", "reference")
# 知识点之间的关联类型
POINT_RELATION_TYPES: tuple[str, ...] = ("prerequisite", "related", "extension")
# 无向关系：写入时按 (小 id, 大 id) 归一化去重
UNDIRECTED_POINT_RELATIONS: frozenset[str] = frozenset({"related", "extension"})
# 索引类型
INDEX_TYPES: tuple[str, ...] = (
    "knowledge_point",
    "knowledge_unit",
    "semantic_segment",
)
INDEX_STATUSES: tuple[str, ...] = ("building", "ready", "failed")


def content_hash(text: str) -> str:
    """规范化正文哈希：只用于重复检测，不承载任何来源信息。

    归一化规则：统一换行、去掉行尾空白、压缩连续空白、去除首尾空白。
    这样同一段正文因为空格/换行差异不会被误判成两份内容。
    """
    normalized = "\n".join(
        " ".join(line.split()) for line in (text or "").replace("\r\n", "\n").split("\n")
    )
    normalized = "\n".join(line for line in normalized.split("\n") if line).strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


class KnowledgeChunk(SQLModel, table=True):
    """规范知识内容（检索与资源生成的唯一正文来源）。"""

    __tablename__ = "mm_knowledge_chunk"
    __table_args__ = (
        Index("ux_mm_chunk_content_hash", "content_hash", unique=True),
        Index("ix_mm_chunk_status", "status", "quality_status"),
        Index("ix_mm_chunk_type", "content_type"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    title: str = Field(default="", max_length=500)
    content: str = Field(default="", sa_column=Column(Text, nullable=False))
    content_hash: str = Field(default="", max_length=64)
    # text | formula | example | reference
    content_type: str = Field(default="text", max_length=16)
    # pending | approved | rejected
    quality_status: str = Field(default="approved", max_length=16)
    # draft | published | archived
    status: str = Field(default="published", max_length=16)
    token_count: int = Field(default=0)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


class ChunkKnowledgePoint(SQLModel, table=True):
    """知识内容 ↔ 知识点（多对多）。

    ``relation_type=core`` 表示这段内容是该知识点的主干；``supplementary`` /
    ``reference`` 用于辅助资料跨课程复用。一条内容原则上只有一个 core 归属，
    但数据库只保证 (chunk_id, kp_id) 唯一，业务层的 core 唯一由迁移与写入逻辑保证。

    ``order_index`` 是**在该知识点内的教材阅读顺序**（导入时按正文先后写入）。
    早期版本没有这一列，读取只能按标题排序，会把“（1）”“（2）”跨节拼在一起；
    现在读取一律 ``ORDER BY order_index, chunk_id``，不再按标题重排。
    """

    __tablename__ = "mm_chunk_knowledge_point"
    __table_args__ = (
        UniqueConstraint("chunk_id", "kp_id", name="ux_mm_chunk_kp"),
        Index("ix_mm_chunk_kp_kp", "kp_id", "relation_type", "order_index"),
        Index("ix_mm_chunk_kp_review", "review_status"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    chunk_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("mm_knowledge_chunk.id", ondelete="CASCADE"), nullable=False
        )
    )
    kp_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("mm_knowledge_point.id", ondelete="CASCADE"), nullable=False
        )
    )
    # core | supplementary | reference
    relation_type: str = Field(default="core", max_length=16)
    # pending | approved | rejected
    review_status: str = Field(default="approved", max_length=16)
    # 知识点内的教材顺序：导入时按正文先后写入，0 表示历史数据待回填
    order_index: int = Field(default=0)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


class KnowledgePointRelation(SQLModel, table=True):
    """知识点之间的教学关联（可跨课程）。

    ``prerequisite`` 有方向（source 是 target 的前置）；``related`` / ``extension``
    无向，写入时按 ``(min_id, max_id)`` 归一化并用唯一索引去重。
    自关联在库层用 CHECK 约束拦住。
    """

    __tablename__ = "mm_knowledge_point_relation"
    __table_args__ = (
        UniqueConstraint(
            "source_kp_id", "target_kp_id", "relation_type", name="ux_mm_kp_relation"
        ),
        # 自关联在库层拦住：迁移脚本建表时已有同名约束，这里保证全新建库也一致
        CheckConstraint("source_kp_id <> target_kp_id", name="ck_mm_kp_relation_self"),
        Index("ix_mm_kp_relation_source", "source_kp_id", "relation_type"),
        Index("ix_mm_kp_relation_target", "target_kp_id", "relation_type"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    source_kp_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("mm_knowledge_point.id", ondelete="CASCADE"), nullable=False
        )
    )
    target_kp_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("mm_knowledge_point.id", ondelete="CASCADE"), nullable=False
        )
    )
    # prerequisite | related | extension
    relation_type: str = Field(default="related", max_length=16)
    weight: float = Field(default=1.0)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


class KnowledgeIndex(SQLModel, table=True):
    """多粒度向量索引构建台账（知识点 / 知识单元 / 语义片段）。

    索引数据本体分别在 ``mm_knowledge_point_vector``、``mm_chunk_vector``、
    ``mm_semantic_segment``；这张表只记版本、计数与激活时间，供运维查看与失败恢复。
    """

    __tablename__ = "mm_knowledge_index"
    __table_args__ = (
        Index("ix_mm_knowledge_index_type", "index_type", "status"),
        Index("ix_mm_knowledge_index_revision", "corpus_revision"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    # knowledge_point | knowledge_unit | semantic_segment
    index_type: str = Field(max_length=32)
    model_name: str = Field(default="", max_length=128)
    model_version: str = Field(default="", max_length=64)
    corpus_revision: str = Field(default="", max_length=64)
    encoding_config_version: str = Field(default="", max_length=64)
    index_version: str = Field(default="", max_length=64)
    # building | ready | failed
    status: str = Field(default="building", max_length=16)
    total_count: int = Field(default=0)
    built_count: int = Field(default=0)
    failed_count: int = Field(default=0)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    activated_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime, nullable=True)
    )


__all__ = [
    "CHUNK_STATUSES",
    "CONTENT_TYPES",
    "INDEX_STATUSES",
    "INDEX_TYPES",
    "KnowledgeChunk",
    "KnowledgeIndex",
    "KnowledgePointRelation",
    "POINT_RELATION_TYPES",
    "QUALITY_STATUSES",
    "RELATION_TYPES",
    "UNDIRECTED_POINT_RELATIONS",
    "ChunkKnowledgePoint",
    "content_hash",
]

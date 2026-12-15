"""知识点 ↔ 三维教学资源关联（多对多）。

``mm_knowledge_point_asset3d`` 是"知识点使用哪些三维模型"的唯一来源：
同一模型可被多个课程/知识点复用，同一知识点可关联多个模型；角色、顺序、
教学说明、重点观察零件都是**知识点侧的关联配置**，不写回模型 Manifest，
也不修改模型记录本身。

``mm_knowledge_point_experiment`` 属于虚拟实验模块（并行开发），本分支
只预留服务/接口扩展位，不创建表、不写入占位数据。
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, JSON, Text, UniqueConstraint, text
from sqlmodel import Field, SQLModel

from app.models.user import utcnow

# 资源角色：主资源 / 补充资源 / 参考资源
TEACHING_DISPLAY_ROLES: tuple[str, ...] = ("primary", "supplementary", "reference")


class KnowledgePointAsset3D(SQLModel, table=True):
    """知识点与三维资产的多对多教学关联。"""

    __tablename__ = "mm_knowledge_point_asset3d"
    __table_args__ = (
        UniqueConstraint("knowledge_point_id", "asset_id", name="ux_mm_kp_asset"),
        Index("ix_mm_kp_asset_kp", "knowledge_point_id", "display_order"),
        Index("ix_mm_kp_asset_asset", "asset_id"),
        # 每个知识点最多一个 primary；无 primary 时按 display_order 展示。
        Index(
            "ux_mm_kp_asset_primary",
            "knowledge_point_id",
            unique=True,
            sqlite_where=text("display_role = 'primary'"),
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    knowledge_point_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_knowledge_point.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    asset_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("mm_asset3d.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    # primary | supplementary | reference
    display_role: str = Field(default="supplementary", max_length=16)
    # Manifest 实际节点名称列表（重点观察零件）
    focus_nodes: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    # 节点名 → 教学说明
    node_notes: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    learning_note: str = Field(default="", sa_column=Column(Text, nullable=False))
    display_order: int = Field(default=0)
    created_by: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("mm_user.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


__all__ = ["TEACHING_DISPLAY_ROLES", "KnowledgePointAsset3D"]

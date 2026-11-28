"""3D 资源分类目录模型。

两级就够（顶级分类 → 子分类），但用 ``parent_id`` 表达，不写死层级：
以后真需要三级时加一行即可，前端树本来就是递归渲染的。
"""

from __future__ import annotations

from typing import Optional

from sqlalchemy import Column, Index, Integer, text
from sqlmodel import Field, SQLModel


class AssetCategory(SQLModel, table=True):
    """3D 资源目录（如 机械传动 / 齿轮传动）。"""

    __tablename__ = "mm_asset_category"
    __table_args__ = (
        # 顶级目录 parent_id 为 NULL，SQLite 的普通唯一索引不约束 NULL；
        # 根目录与子目录各用一个部分唯一索引。
        Index(
            "ux_mm_asset_category_root",
            "name",
            unique=True,
            sqlite_where=text("parent_id IS NULL"),
        ),
        Index(
            "ux_mm_asset_category_child",
            "parent_id",
            "name",
            unique=True,
            sqlite_where=text("parent_id IS NOT NULL"),
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    # 顶级目录为 NULL
    parent_id: Optional[int] = Field(
        default=None, sa_column=Column(Integer, nullable=True, index=True)
    )
    name: str = Field(default="", max_length=64)
    # 同一父级下的展示顺序
    sort: int = Field(default=0)


__all__ = ["AssetCategory"]
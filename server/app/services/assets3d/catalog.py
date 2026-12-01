"""3D 资源分类目录。

目录结构是**数据**（``mm_asset_category`` 表），不是前端常量：这样以后加目录
只要插一行，不用改前后端；没有资产的目录也会出现在树里（用户先建目录、后补模型）。

初始目录来自 ``assets3d/models/`` 的磁盘结构，逐字对应。
"""

from __future__ import annotations

from typing import Optional

from sqlmodel import Session, select

from app.models.asset_category import AssetCategory

# 顶级目录 → 子目录。顺序即展示顺序。
CATEGORY_TREE: list[tuple[str, list[str]]] = [
    ("常用机构", ["凸轮机构", "平面四杆机构"]),
    ("支撑零部件", ["滑动轴承", "轴", "滚动轴承", "轴承座", "密封", "液压元件"]),
    (
        "机械传动",
        ["带传动", "蜗杆传动", "螺旋传动", "链传动", "齿轮传动", "齿轮系和减速器"],
    ),
]


def _ensure(
    session: Session, name: str, parent_id: Optional[int], sort: int
) -> tuple[AssetCategory, bool]:
    statement = select(AssetCategory).where(AssetCategory.name == name)
    if parent_id is None:
        statement = statement.where(AssetCategory.parent_id.is_(None))  # type: ignore[union-attr]
    else:
        statement = statement.where(AssetCategory.parent_id == parent_id)
    row = session.exec(statement).first()
    if row is not None:
        return row, False
    row = AssetCategory(name=name, parent_id=parent_id, sort=sort)
    session.add(row)
    session.flush()
    return row, True


def seed_categories(session: Session) -> int:
    """仅在空表时播种初始目录；已有目录是用户数据，不再回填。

    旧实现每次启动都按名字补齐：用户删掉/改名一个默认目录，下次启动又
    长回来，违背“目录是数据”的约定。
    """
    if session.exec(select(AssetCategory.id).limit(1)).first() is not None:
        return 0
    created = 0
    for top_sort, (top_name, children) in enumerate(CATEGORY_TREE):
        top, is_new = _ensure(session, top_name, None, top_sort)
        created += int(is_new)
        for child_sort, child_name in enumerate(children):
            _, is_new = _ensure(session, child_name, top.id, child_sort)
            created += int(is_new)
    session.commit()
    return created


__all__ = ["CATEGORY_TREE", "seed_categories"]
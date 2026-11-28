"""PATCH 局部更新的统一字段应用。

规则与 Pydantic 的 ``exclude_unset`` 对齐：
- 只处理调用方**显式传入**的字段（数据来自 ``model_dump(exclude_unset=True)``）；
- 可空列允许显式 ``null``；
- NOT NULL 列显式 ``null`` 返回 422，而不是把 ``None`` 写进数据库触发 500；
- 未知字段忽略（Pydantic 默认 ``extra=ignore``；字段集合已由请求模型限定）。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from fastapi import HTTPException


def apply_patch(
    instance: Any,
    data: dict[str, Any],
    *,
    nullable: Iterable[str] = (),
) -> None:
    """把 ``data`` 里的显式字段写到 ``instance``。

    ``nullable`` 是数据库允许 NULL 的字段名；其余字段显式传 ``None`` 时抛 422。
    """
    nullable_fields = set(nullable)
    for field, value in data.items():
        if not hasattr(instance, field):
            continue
        if value is None and field not in nullable_fields:
            raise HTTPException(status_code=422, detail=f"{field} 不能为空")
        setattr(instance, field, value)


__all__ = ["apply_patch"]
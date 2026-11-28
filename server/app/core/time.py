"""对外时间序列化：统一输出带 ``Z`` 的 UTC ISO 8601。

数据库仍存 naive UTC（见 ``app.models.user.utcnow``），只在 API 边界转换：
- naive 时间按 UTC 解释，补 ``Z``；
- 带时区的时间先转成 UTC，再输出 ``Z``；
- ``None`` 原样返回，便于 payload 里直接写 ``iso_utc(row.created_at)``。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional


def iso_utc(value: Optional[datetime]) -> Optional[str]:
    """把 datetime 序列化成带 ``Z`` 的 UTC ISO 字符串。"""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    else:
        value = value.astimezone(timezone.utc)
    text = value.isoformat()
    if text.endswith("+00:00"):
        text = text[:-6] + "Z"
    return text


__all__ = ["iso_utc"]
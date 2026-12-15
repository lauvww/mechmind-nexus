"""教学服务通用时间工具（数据库统一存 naive UTC）。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional


def to_naive_utc(value: Optional[datetime]) -> Optional[datetime]:
    """把带时区的 datetime 转成 naive UTC；naive 原样返回。"""
    if value is None:
        return None
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def clean_datetime(value: Any) -> Optional[datetime]:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return to_naive_utc(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        return to_naive_utc(datetime.fromisoformat(text))
    raise ValueError("无效的时间格式")


__all__ = ["clean_datetime", "to_naive_utc"]

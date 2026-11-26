"""机理智枢：SSE（Server-Sent Events）输出工具。

统一服务端事件格式，前端只需按 ``event:``/``data:`` 解析：

    event: trace
    data: {"type": "retrieval", "summary": "...", "elapsed_ms": 12}

约定：每条消息都带 ``event`` 行，末尾补一个 ``done`` 事件，
方便前端在断线或异常时判断流是否正常结束。
"""

from __future__ import annotations

import json
from typing import Any, AsyncIterator

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    # 关闭 Nginx 缓冲，保证逐 token 推送
    "X-Accel-Buffering": "no",
}


def format_sse(event_type: str, payload: dict[str, Any]) -> str:
    """把一条事件序列化成 SSE 帧。"""
    data = json.dumps(payload, ensure_ascii=False, default=str)
    return f"event: {event_type}\ndata: {data}\n\n"


async def sse_stream(events: AsyncIterator[dict[str, Any]]) -> AsyncIterator[str]:
    """把业务事件字典转换成 SSE 文本流。

    业务事件形如 ``{"type": "trace", "event": {...}}``；``type`` 即 SSE 事件名，
    其余字段作为 data 下发。
    """
    async for event in events:
        event_type = str(event.get("type") or "message")
        payload = {key: value for key, value in event.items() if key != "type"}
        yield format_sse(event_type, payload)


__all__ = ["SSE_HEADERS", "format_sse", "sse_stream"]

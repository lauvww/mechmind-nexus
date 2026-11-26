"""把同步 Agent 的执行轨迹实时转成 SSE 事件流。

Agent 主体是同步的（SQLModel Session），而 SSE 是异步的。这里的桥接办法：

1. 路由层创建一个 ``asyncio.Queue``；
2. 用 :class:`ThreadQueue` 包一层，把 ``put_nowait`` 转成
   ``loop.call_soon_threadsafe``（跨线程安全）；
3. 把 ``ThreadQueue`` 作为 ``queue`` 传给 Agent，Agent 每记录一条 trace 就会投递；
4. 协程一边等队列、一边等任务完成，任务结束后再补发 ``result``/``done``。

这样 Agent 只写一套同步逻辑，SSE 也能"边跑边推"，不必把业务改写成异步。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, AsyncIterator, Callable

logger = logging.getLogger(__name__)


class ThreadQueue:
    """线程安全的投递器：把事件塞进主循环的 asyncio 队列。"""

    def __init__(self, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue) -> None:
        self._loop = loop
        self._queue = queue

    def put_nowait(self, item: Any) -> None:
        """供同步线程调用。"""
        try:
            self._loop.call_soon_threadsafe(self._queue.put_nowait, item)
        except RuntimeError:  # pragma: no cover - 事件循环已关闭
            pass


async def run_sync_agent_stream(
    func: Callable[..., dict],
    /,
    *args: Any,
    finalize: Callable[[dict], list[dict]] | None = None,
    **kwargs: Any,
) -> AsyncIterator[dict]:
    """运行同步 Agent 并把 trace 实时转成事件流。

    参数：
    - ``func``：同步 Agent 函数，接受 ``queue=`` 关键字参数；
    - ``finalize``：把 Agent 返回值转成若干 SSE 事件（默认一个 ``result`` + ``done``）。
    """
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()
    bridge = ThreadQueue(loop, queue)

    task = asyncio.create_task(
        asyncio.to_thread(func, *args, queue=bridge, **kwargs)
    )

    try:
        while True:
            if task.done() and queue.empty():
                break
            try:
                event = await asyncio.wait_for(queue.get(), timeout=0.15)
            except asyncio.TimeoutError:
                continue
            yield {"type": "trace", "event": event}

        result = await task
        events = finalize(result) if finalize is not None else [
            {"type": "result", "result": result},
            {"type": "done", "run_id": result.get("run_id")},
        ]
        for event in events:
            yield event
    except Exception as exc:  # pragma: no cover - 流异常出口
        logger.exception("流式 Agent 执行失败")
        if not task.done():
            task.cancel()
        yield {"type": "error", "message": str(exc)[:500]}


def resource_events(result: dict) -> list[dict]:
    """资源生成的收尾事件：refused 或 result，最后 done。"""
    if result.get("refused"):
        return [
            {"type": "refused", "reason": result.get("reason", ""), "run_id": result.get("run_id")},
            {"type": "done", "run_id": result.get("run_id"), "refused": True},
        ]
    return [
        {
            "type": "result",
            "resource": result.get("resource"),
            "degraded": result.get("degraded", False),
            "citations": result.get("citations", []),
            "run_id": result.get("run_id"),
        },
        {"type": "done", "run_id": result.get("run_id")},
    ]


__all__ = ["ThreadQueue", "resource_events", "run_sync_agent_stream"]

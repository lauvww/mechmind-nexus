"""同步/异步桥接工具。

Agent 主体是同步代码（SQLModel 的 ``Session`` 是同步的，SQLite 也足够快），
但 LLM 调用是 ``httpx.AsyncClient`` 的异步 API。两者之间需要一个明确的边界：

- FastAPI 的同步路由在线程池里执行，该线程**没有**运行中的事件循环，
  因此 ``asyncio.run`` 是安全的；
- 如果在已有事件循环的上下文里调用（例如某个异步测试直接调用同步 Agent），
  则退化为在新线程里跑一个独立循环，避免 "loop already running" 报错。
"""

from __future__ import annotations

import asyncio
import concurrent.futures
from typing import Coroutine, TypeVar

T = TypeVar("T")


def run_async(coro: Coroutine[object, object, T]) -> T:
    """在一个干净的循环里运行协程，并返回结果。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


__all__ = ["run_async"]

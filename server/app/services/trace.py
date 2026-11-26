"""机理智枢：Agent 执行轨迹（trace）记录器。

trace 是"可解释性"的数据基础：每一步都要有事件类型、摘要与耗时。
设计为**同步记录 + 可选异步推送**：
- Agent 主体是同步代码（Session 是同步的），直接调用 ``emit_sync``；
- SSE 接口把同样的方法桥接到异步：生成器先跑 Agent，再按游标逐条下发事件
  （见 ``app/api/sse_jobs.py`` 与各 SSE 路由），避免同步/异步两套 trace 逻辑。

事件格式：

    {"type": "agent_start", "summary": "...", "elapsed_ms": 3, "at": "..."}
"""

from __future__ import annotations

import logging
import time
from typing import Any, Optional

logger = logging.getLogger(__name__)


class TraceRecorder:
    """按时间顺序收集执行轨迹。

    参数：
    - ``queue``：可选的 ``asyncio.Queue``。SSE 接口传入队列后，每条事件在记录的
      同时 ``put_nowait``，前端就能在 LLM 调用之间实时看到轨迹，而不是等全部结束；
    - ``agent_type``：写入每条事件，方便前端按 agent 过滤。
    """

    def __init__(self, agent_type: str, queue: Optional[Any] = None) -> None:
        self.agent_type = agent_type
        self._queue = queue
        self._events: list[dict[str, Any]] = []
        self._started = time.monotonic()

    @property
    def events(self) -> list[dict[str, Any]]:
        """返回事件副本，避免调用方误改内部状态。"""
        return list(self._events)

    def elapsed_ms(self) -> int:
        """距离创建时刻的耗时（毫秒）。"""
        return int((time.monotonic() - self._started) * 1000)

    def emit_sync(
        self,
        event_type: str,
        summary: str,
        *,
        step_ms: Optional[int] = None,
        **data: Any,
    ) -> dict[str, Any]:
        """记录一条事件（同步）。``step_ms`` 缺省时用累计耗时。"""
        event = {
            "type": event_type,
            "agent_type": self.agent_type,
            "summary": summary,
            "elapsed_ms": self.elapsed_ms() if step_ms is None else int(step_ms),
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        if data:
            event["data"] = data
        self._events.append(event)
        if self._queue is not None:
            try:
                self._queue.put_nowait(event)
            except Exception:  # pragma: no cover - 队列满不应中断业务
                logger.warning("trace 队列写入失败", exc_info=True)
        return event


class StepTimer:
    """给单个步骤计时，用于 ``step_ms``。"""

    def __init__(self) -> None:
        self._start = time.monotonic()

    def ms(self) -> int:
        return int((time.monotonic() - self._start) * 1000)


__all__ = ["StepTimer", "TraceRecorder"]

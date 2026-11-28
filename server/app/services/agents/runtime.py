"""机理智枢：Agent 运行生命周期与执行轨迹（runtime）。

五个 Agent 共用同一套"开始运行 → 记录轨迹 → 结束落库"的生命周期，本模块提供：

1. :func:`start_run` / :func:`finish_run`：``AgentRun`` 的创建与收尾；
2. :class:`RunContext`：一次执行的 run + trace 记录器；
3. :class:`TraceRecorder` / :class:`StepTimer`：可解释性所需的事件与耗时；
4. 提示词与消息构造的小工具，避免各 Agent 重复拼字符串。

trace 设计为**同步记录 + 可选异步推送**：
- Agent 主体是同步代码（Session 是同步的），直接调用 ``emit_sync``；
- SSE 接口把队列桥接进事件循环，生成器按游标逐条下发事件
  （见 ``app/core/sse.py`` 与各 SSE 路由），避免同步/异步两套 trace 逻辑。

事件格式：

    {"type": "agent_start", "summary": "...", "elapsed_ms": 3, "at": "..."}

``status`` 取值：``succeeded``（正常）、``degraded``（无 LLM，模板结果/原文摘录）、
``refused``（资源生成要求"必须有资料"时的拒生成）、``failed``（异常）。
注意：学习助手**不产生 refused**——检索不到资料时由模型用通用知识回答。
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from sqlmodel import Session, select

from app.core.time import iso_utc
from app.models import AgentRun
from app.models.user import utcnow

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 运行记录
# ---------------------------------------------------------------------------


def start_run(
    session: Session,
    *,
    user_id: int,
    agent_type: str,
    course_uuid: Optional[str] = None,
    input_payload: Optional[dict] = None,
) -> AgentRun:
    """创建一条 ``running`` 状态的运行记录并提交（拿到自增 id）。"""
    run = AgentRun(
        user_id=user_id,
        agent_type=agent_type,
        course_uuid=course_uuid,
        status="running",
        input=input_payload or {},
        started_at=utcnow(),
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def finish_run(
    session: Session,
    run: AgentRun,
    *,
    status: str,
    output: Optional[dict] = None,
    citations: Optional[list] = None,
    trace: Optional[list] = None,
    error: Optional[str] = None,
) -> AgentRun:
    """结束运行：写状态、输出、引用、trace 与结束时间。

    ``cancelled`` 不能覆盖已经写入的终态：流式回答往往在 ``succeeded``
    落库之后才收到客户端断连，此时 ``GeneratorExit`` 不能再把答案清掉。
    """
    if status == "cancelled" and run.status != "running":
        return run
    run.status = status
    run.output = output or {}
    run.citations = citations or []
    run.trace = trace or []
    run.error = error
    run.finished_at = utcnow()
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def recover_stale_runs(session: Session) -> int:
    """把上次进程遗留的 ``running`` 记录收尾。

    单进程部署下，进程启动时不存在仍在执行的线程；这些行只可能是崩溃或
    被强杀留下的。标成 ``failed`` 并写结束时间，避免台账永远停在 running。
    """
    rows = list(session.exec(select(AgentRun).where(AgentRun.status == "running")).all())
    for run in rows:
        run.status = "failed"
        run.error = "进程重启，运行未完成"
        run.finished_at = utcnow()
        session.add(run)
    if rows:
        session.commit()
    return len(rows)


# ---------------------------------------------------------------------------
# 执行轨迹
# ---------------------------------------------------------------------------


class TraceRecorder:
    """按时间顺序收集执行轨迹。

    参数：
    - ``queue``：可选的投递器（SSE 接口传入线程安全队列）。传入后每条事件在
      记录的同时 ``put_nowait``，前端就能在 LLM 调用之间实时看到轨迹；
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
            "at": iso_utc(utcnow()),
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


# ---------------------------------------------------------------------------
# 运行上下文
# ---------------------------------------------------------------------------


@dataclass
class RunContext:
    """一次 Agent 执行的上下文（run + trace 记录器）。"""

    run: AgentRun
    trace: TraceRecorder
    extra: dict = field(default_factory=dict)

    @property
    def run_id(self) -> int:
        return int(self.run.id or 0)


def begin(
    session: Session,
    *,
    user_id: int,
    agent_type: str,
    course_uuid: Optional[str] = None,
    input_payload: Optional[dict] = None,
    queue=None,
) -> RunContext:
    """开始一次运行，并立即记一条 ``agent_start`` 事件。

    注意：``begin`` 是同步函数——它只写一行运行记录；trace 通过可选的
    ``asyncio.Queue`` 实时推给 SSE 消费者，Agent 主体因此保持同步，
    不需要为流式场景维护第二套实现。
    """
    run = start_run(
        session,
        user_id=user_id,
        agent_type=agent_type,
        course_uuid=course_uuid,
        input_payload=input_payload,
    )
    trace = TraceRecorder(agent_type, queue=queue)
    trace.emit_sync("agent_start", f"{agent_type} 开始执行", run_id=run.id)
    return RunContext(run=run, trace=trace)


# ---------------------------------------------------------------------------
# 提示词工具
# ---------------------------------------------------------------------------


def dumps(value: Any) -> str:
    """稳定的 JSON 序列化，供提示词内嵌 schema / 数据。"""
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


def profile_summary(dimensions: dict, confidence: dict) -> str:
    """把画像渲染成提示词片段，并标出低置信度维度。"""
    labels = {
        "knowledge_base": "知识基础",
        "cognitive_style": "认知风格",
        "pace": "学习节奏",
        "goal": "学习目标",
        "weaknesses": "薄弱环节",
        "interests": "兴趣方向",
    }
    lines: list[str] = []
    for key, label in labels.items():
        value = dimensions.get(key)
        if isinstance(value, list):
            value = "、".join(str(item) for item in value)
        value = str(value or "").strip() or "（未采集）"
        score = confidence.get(key, 0.0)
        flag = "（低置信）" if float(score or 0) < 0.5 else ""
        lines.append(f"- {label}：{value}{flag}")
    return "\n".join(lines)


__all__ = [
    "RunContext",
    "StepTimer",
    "TraceRecorder",
    "begin",
    "dumps",
    "finish_run",
    "profile_summary",
    "start_run",
]
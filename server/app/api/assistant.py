"""机理智枢：学习助手接口（统一对话入口 + 学习情况读取）。

职责划分（与前端页面一致，但后端**两个 Agent 各司其职**）：

- :mod:`app.services.agents.tutor`：检索 + 回答专业问题；
- :mod:`app.services.agents.profile`：从这一轮提问里抽画像增量。

一次请求的执行顺序：

1. 建运行记录 → 全库检索 → **同时**启动画像抽取任务 → 流式生成回答；
2. 回答生成期间抽取在另一个线程里跑（独立会话、独立事务），不占响应时间；
3. 抽取跑完 → 流尾发 ``profile_updated``，前端只刷新左侧卡片；
   超时没跑完 → ``done`` 里标 ``profile_pending``，抽取继续跑，
   前端按这个标记做有限轮询，不去猜"大概多久能好"；
4. 抽取失败只记日志，不影响已经给出的回答。

历史记录复用 ``AgentRun``（``agent_type='tutor'``），不再有独立的画像对话表。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.core.deps import ensure_can_view, get_course_or_404
from app.core.security import get_current_user
from app.core.sse import SSE_HEADERS, sse_stream
from app.core.time import iso_utc
from app.db import get_session
from app.models import AgentRun, KnowledgePoint, User
from app.models.course import PointStatus
from app.models.profile import PROFILE_DIMENSIONS
from app.services.agents import profile as profile_agent
from app.services.agents import tutor as tutor_agent
from app.services.agents.runtime import StepTimer, begin, finish_run, profile_summary
from app.services.knowledge.scope import GLOBAL_VISIBLE
from app.services.llm.async_bridge import run_async

logger = logging.getLogger(__name__)

router = APIRouter()

# 等画像抽取的上限：正文已经流完，这里只影响 done 事件到达时刻。
# 超时就先发 done 并标记 ``profile_pending``，抽取继续在后台跑完；
# 前端只在这种情况下做有限轮询，不去猜"大概多久能好"。
PROFILE_EVENT_TIMEOUT_SECONDS = 8.0


class AssistantAskRequest(BaseModel):
    """学习助手提问。

    ``course_uuid`` / ``kp_id`` 是**检索加权提示**，不是检索范围：后端仍按
    全库可见课程检索，只把当前课程/章节的候选分数按固定系数放大后重排。
    字段可选，缺省即纯全局问答。
    """

    question: str = Field(min_length=1, max_length=2000)
    course_uuid: Optional[str] = Field(default=None, max_length=64)
    kp_id: Optional[int] = Field(default=None, ge=1)


def _profile_hint(session: Session, user_id: int) -> str:
    """读取学生画像，渲染成提示词片段（只读，不写）。"""
    record = profile_agent.get_profile(session, user_id)
    if record is None or not record.dimensions:
        return ""
    return profile_summary(record.dimensions, record.confidence or {})




def _focus_kp_ids(
    session: Session, user: User, course_uuid: Optional[str], kp_id: Optional[int]
) -> set[int]:
    """把可选的课程/章节上下文转成检索加权知识点集合。

    课程不可见或章节不属于该课程时返回空集合：上下文只是提示，不能借此
    枚举草稿课程，也不能把检索范围缩小成单课。
    """
    if not course_uuid:
        return set()
    try:
        course = get_course_or_404(session, course_uuid)
        ensure_can_view(user, course)
    except HTTPException:
        # 上下文只是提示：课程被删除/转草稿/权限变化后静默降级为全局问答，
        # 不能因为旧 uuid 让整轮提问失败。
        logger.debug("助手上下文不可用，降级为全局问答：course_uuid=%s", course_uuid)
        return set()
    if kp_id is not None:
        point = session.get(KnowledgePoint, kp_id)
        if point is None or point.course_id != course.id:
            return set()
        if point.status != PointStatus.PUBLISHED:
            return set()
        return {int(point.id)}
    rows = session.exec(
        select(KnowledgePoint).where(
            KnowledgePoint.course_id == course.id,
            KnowledgePoint.status == PointStatus.PUBLISHED,
        )
    ).all()
    return {int(row.id) for row in rows if row.id is not None}

async def _events(
    session: Session,
    *,
    user_id: int,
    question: str,
    focus_kp_ids: Optional[set[int]] = None,
):
    """SSE 事件流：检索 → 回答 → 引用 → （后台画像）→ done。"""
    ctx = begin(
        session,
        user_id=user_id,
        agent_type="tutor",
        input_payload={"question": question, "scope": "global_visible"},
    )
    cursor = 0

    def drain():
        nonlocal cursor
        events = ctx.trace.events[cursor:]
        cursor = len(ctx.trace.events)
        return events

    try:
        timer = StepTimer()
        prepared = tutor_agent.prepare_context(
            session,
            question=question,
            scope=GLOBAL_VISIBLE,
            focus_kp_ids=focus_kp_ids,
            user_id=user_id,
        )
        ctx.trace.emit_sync(
            "retrieval",
            f"检索到 {len(prepared['candidates'])} 条候选，"
            f"可引用 {len(prepared['citations'])} 条，"
            f"证据状态 {prepared.get('evidence_status', 'UNCERTAIN')}",
            step_ms=timer.ms(),
        )
        for event in drain():
            yield {"type": "trace", "event": event}

        citations = prepared["citations"]
        kp_ids: set[int] = set()
        for citation in citations:
            for value in citation.get("kp_ids") or [citation.get("kp_id")]:
                if value:
                    kp_ids.add(int(value))
        if kp_ids:
            titles = tutor_agent.kp_titles(session, sorted(kp_ids))
            citations = tutor_agent.attach_kp_titles(citations, titles)

        # 画像抽取提前启动：与回答生成并发，不占响应时间
        learning_task = asyncio.create_task(
            profile_agent.learn_from_question_async(user_id, question)
        )

        timer = StepTimer()
        ctx.trace.emit_sync("llm_call", "生成回答", run_id=ctx.run_id)
        for event in drain():
            yield {"type": "trace", "event": event}

        answer_parts: list[str] = []
        reasoning_parts: list[str] = []
        degraded = False
        async for chunk in tutor_agent.answer_stream(
            question=question,
            context=prepared["context"],
            learning_profile=_profile_hint(session, user_id),
            session=session,
            user_id=user_id,
            agent_run=ctx.run,
            evidence_status=str(prepared.get("evidence_status") or ""),
        ):
            if chunk["type"] == "reasoning":
                reasoning_parts.append(chunk["text"])
                yield {"type": "reasoning", "text": chunk["text"]}
            elif chunk["type"] == "delta":
                answer_parts.append(chunk["text"])
                yield {"type": "delta", "text": chunk["text"]}
            elif chunk["type"] == "degraded":
                degraded = True
                ctx.trace.emit_sync("degraded", f"流式失败：{chunk['result'].reason}")
                for event in drain():
                    yield {"type": "trace", "event": event}
                fallback = tutor_agent.degraded_answer(
                    prepared["candidates"] if prepared["grounded"] else []
                )
                answer_parts = [fallback]
                yield {"type": "replace", "text": fallback}

        answer = "".join(answer_parts)
        if citations:
            used = tutor_agent.extract_citation_indexes(answer)
            if not any(1 <= i <= len(citations) for i in used):
                # 有资料但没标引用：只留痕，不改写答案
                ctx.trace.emit_sync("validation", "回答未标注引用编号（已保留原答案）")
        ctx.trace.emit_sync("agent_end", "回答完成", step_ms=timer.ms())
        for event in drain():
            yield {"type": "trace", "event": event}

        finish_run(
            session,
            ctx.run,
            status="degraded" if degraded else "succeeded",
            output={
                "answer": answer,
                "degraded": degraded,
                "reasoning": "".join(reasoning_parts),
            },
            citations=citations,
            trace=ctx.trace.events,
        )

        # 画像抽取与回答是并发跑的，正文流完时它通常已经结束。
        # 给它一个上限：结束就带结果发 profile_updated；没结束就标记 pending，
        # 任务继续在事件循环里跑完（shield 保证不被 wait_for 取消），
        # 由前端按契约做有限轮询。不重复起第二个抽取任务。
        record = None
        pending = False
        if learning_task.done():
            record = learning_task.result() if not learning_task.cancelled() else None
        else:
            try:
                record = await asyncio.wait_for(
                    asyncio.shield(learning_task), timeout=PROFILE_EVENT_TIMEOUT_SECONDS
                )
            except asyncio.TimeoutError:
                pending = True
            except Exception:  # noqa: BLE001 - 抽取自身异常已在内部处理，这里兜底
                pending = True
        if record is not None:
            yield {
                "type": "profile_updated",
                "dimensions": record.dimensions,
                "confidence": record.confidence,
            }

        yield {"type": "citations", "citations": citations}
        yield {
            "type": "done",
            "run_id": ctx.run_id,
            "degraded": degraded,
            "profile_pending": pending,
            "evidence_status": prepared.get("evidence_status", "UNCERTAIN"),
        }
    except GeneratorExit:
        # 回答已经成功落库后，浏览器可能在等画像抽取时断开；此时不能再把
        # succeeded 覆盖成 cancelled，否则历史里答案会丢失。
        if ctx.run.status == "running":
            finish_run(
                session,
                ctx.run,
                status="cancelled",
                trace=ctx.trace.events,
                error="客户端断开连接",
            )
        raise
    except Exception as exc:  # pragma: no cover
        logger.exception("学习助手执行失败")
        ctx.trace.emit_sync("error", f"执行失败：{exc}")
        finish_run(
            session, ctx.run, status="failed", trace=ctx.trace.events, error=str(exc)[:900]
        )
        yield {"type": "error", "message": str(exc)[:500]}


@router.post("/assistant/ask/stream", summary="学习助手答疑（SSE 流式，全库可见课程）")
async def ask_stream(
    body: AssistantAskRequest,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> StreamingResponse:
    """流式答疑。

    检索范围是**当前用户可见的全部已发布课程**（``GLOBAL_VISIBLE``），
    不含草稿课程。事件：``trace`` → ``reasoning``/``delta`` → ``citations`` → ``done``。
    画像抽取在回答结束后由后台任务执行。
    """
    return StreamingResponse(
        sse_stream(
            _events(
                session,
                user_id=int(user.id),
                question=body.question,
                focus_kp_ids=_focus_kp_ids(session, user, body.course_uuid, body.kp_id),
            )
        ),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@router.post("/assistant/ask", summary="学习助手答疑（非流式）")
def ask(
    body: AssistantAskRequest,
    background: BackgroundTasks,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """非流式答疑（脚本、调试与移动端降级用）。"""
    ctx = begin(
        session,
        user_id=int(user.id),
        agent_type="tutor",
        input_payload={"question": body.question, "scope": "global_visible"},
    )
    try:
        timer = StepTimer()
        prepared = tutor_agent.prepare_context(
            session,
            question=body.question,
            scope=GLOBAL_VISIBLE,
            focus_kp_ids=_focus_kp_ids(session, user, body.course_uuid, body.kp_id),
            user_id=int(user.id),
        )
        ctx.trace.emit_sync(
            "retrieval",
            f"检索到 {len(prepared['candidates'])} 条候选，"
            f"可引用 {len(prepared['citations'])} 条，"
            f"证据状态 {prepared.get('evidence_status', 'UNCERTAIN')}",
            step_ms=timer.ms(),
        )
        citations = prepared["citations"]
        kp_ids: set[int] = set()
        for citation in citations:
            for value in citation.get("kp_ids") or [citation.get("kp_id")]:
                if value:
                    kp_ids.add(int(value))
        if kp_ids:
            titles = tutor_agent.kp_titles(session, sorted(kp_ids))
            citations = tutor_agent.attach_kp_titles(citations, titles)

        timer = StepTimer()
        ctx.trace.emit_sync("llm_call", "生成回答", run_id=ctx.run_id)
        result = run_async(
            tutor_agent.answer_once(
                question=body.question,
                context=prepared["context"],
                learning_profile=_profile_hint(session, int(user.id)),
                session=session,
                user_id=int(user.id),
                agent_run=ctx.run,
                evidence_status=str(prepared.get("evidence_status") or ""),
            )
        )
        degraded = bool(result.degraded)
        answer = (
            tutor_agent.degraded_answer(
                prepared["candidates"] if prepared["grounded"] else []
            )
            if degraded
            else result.text
        )
        ctx.trace.emit_sync("agent_end", "回答完成", step_ms=timer.ms())
        finish_run(
            session,
            ctx.run,
            status="degraded" if degraded else "succeeded",
            output={"answer": answer, "degraded": degraded},
            citations=citations,
            trace=ctx.trace.events,
        )
        # 非流式没有事件流可用：画像抽取放到响应之后的后台任务里，
        # 不把 LLM 延迟叠加到调用方（与流式路径“不阻塞回答”一致）。
        background.add_task(profile_agent.learn_from_question, int(user.id), body.question)
        return {
            "answer": answer,
            "degraded": degraded,
            "citations": citations,
            "evidence_status": prepared.get("evidence_status", "UNCERTAIN"),
            "evidence_report": prepared.get("evidence_report"),
            "run_id": ctx.run_id,
            "trace": ctx.trace.events,
            "profile": None,
            "profile_pending": True,
        }
    except Exception as exc:  # pragma: no cover
        logger.exception("学习助手执行失败")
        finish_run(
            session, ctx.run, status="failed", trace=ctx.trace.events, error=str(exc)[:900]
        )
        raise


@router.get("/assistant/history", summary="学习助手对话记录")
def history(
    limit: int = Query(default=30, ge=1, le=100),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """当前用户最近的学习助手记录（含思考过程）。"""
    rows = list(
        session.exec(
            select(AgentRun)
            .where(AgentRun.user_id == user.id, AgentRun.agent_type == "tutor")
            .order_by(AgentRun.id.desc())  # type: ignore[attr-defined]
            .limit(limit)
        ).all()
    )
    return {
        "count": len(rows),
        "runs": [
            {
                "id": row.id,
                "status": row.status,
                "question": (row.input or {}).get("question", ""),
                "answer": (row.output or {}).get("answer", ""),
                "reasoning": (row.output or {}).get("reasoning", ""),
                "citations": row.citations,
                "created_at": iso_utc(row.started_at),
            }
            for row in rows
        ],
    }


@router.get("/assistant/profile", summary="读取学习情况")
def get_learning_profile(
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """六维学习情况；未采集时返回空占位，便于前端统一渲染。"""
    record = profile_agent.get_profile(session, int(user.id))
    if record is None:
        return {
            "exists": False,
            "dimensions": {
                dim: ([] if dim in ("weaknesses", "interests") else "")
                for dim in PROFILE_DIMENSIONS
            },
            "confidence": {dim: 0.0 for dim in PROFILE_DIMENSIONS},
            "updated_at": None,
        }
    return {
        "exists": True,
        "dimensions": record.dimensions or {},
        "confidence": record.confidence or {},
        "updated_at": iso_utc(record.updated_at),
    }


__all__ = ["router"]

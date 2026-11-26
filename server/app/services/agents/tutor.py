"""机理智枢：智能辅导 Agent（检索增强 + 无依据拒答）。

防幻觉的核心在这里：
1. 先检索，:func:`retrieval.has_evidence` 为 False 时**直接拒答**，
   返回 ``refused=True`` 与原因，不调用 LLM（避免模型靠参数记忆胡编）；
2. 有依据时把带编号的原文片段注入提示词，并要求答案用 ``[1]``/``[2]`` 标注来源；
3. 返回的 ``citations`` 全部来自真实分块，前端可逐条回链。

流式接口复用同一套检索与拒答判断，只是把答案 token 逐段推给前端；
LLM 不可用时返回原文摘录（明确说明未改写），不做任何生成式补全。
"""

from __future__ import annotations

import logging
import re
from typing import Any, AsyncIterator

from sqlmodel import Session, select

from app.models import KnowledgePoint
from app.services import gateway, retrieval
from app.services.agents.orchestrator import SAFETY_RULES, RunContext, begin, finish_run
from app.services.async_bridge import run_async
from app.services.trace import StepTimer

logger = logging.getLogger(__name__)

TUTOR_SYSTEM_PROMPT = (
    "你是一名机械类专业教学专家，具有扎实的机械工程专业知识和教学经验，"
    "熟悉机械原理、机械设计、机械制造、工程力学、机器人技术等相关领域，"
    "能够面向职业院校学生开展专业知识讲解、工作原理分析、技术问题解答和工程应用指导。"
    "回答应体现专业性、准确性和教学启发性，帮助学生理解知识原理并掌握实际应用方法。\n"
    + SAFETY_RULES
    + "\n回答要求：\n"
    "1. 知识依据：优先依据本轮检索到的课程知识库资料回答。"
    "不得编造知识点、公式、参数、技术标准、实验数据或参考来源。"
    "当现有证据只能支持部分结论时，仅回答有依据的部分，并明确说明信息局限；"
    "当证据不足以回答核心问题时，应明确说明依据不足，不得凭空推断。\n"
    "2. 内容组织：先给出明确结论，再根据问题需要分层次、分步骤解释。"
    "简单问题直接回答，不必强行拆分步骤；复杂问题应梳理概念、原理及其逻辑关系。\n"
    "3. 教学表达：使用准确、规范、清晰、易懂的中文，兼顾专业严谨性与职业院校学生的理解水平。"
    "必要时结合机械结构、工作原理、运动过程及典型工程应用进行说明，避免空泛解释。\n"
    "4. 公式与计算：涉及公式时，说明公式的物理意义、适用条件、各符号含义及单位；"
    "涉及计算时，依次列出已知条件、公式选用、代入过程和计算结果，确保计算过程完整、单位正确。\n"
    "5. 引用规范：涉及知识库资料时，使用系统提供的引用编号标注相应依据。"
    "引用内容必须能够支持对应结论，不得编造引用编号或将无关资料作为依据。\n"
    "6. 表达控制：紧扣问题，突出核心知识点，避免重复、冗长和无关扩展。"
    "使用中文，单次回答控制在500字以内，最后用一句话概括核心结论。"
)

REFUSAL_REASON = (
    "当前检索到的课程知识库资料不足以为该问题提供可靠依据。"
    "为避免提供未经证实的信息，暂不作答。"
)


def _kp_titles(session: Session, kp_ids: list[int]) -> dict[int, str]:
    """取知识点标题，用于引用里显示"来自哪个知识点"。"""
    if not kp_ids:
        return {}
    rows = session.exec(
        select(KnowledgePoint).where(KnowledgePoint.id.in_(kp_ids))  # type: ignore[attr-defined]
    ).all()
    return {int(row.id): f"{row.code} {row.title}".strip() for row in rows if row.id is not None}


def _attach_kp_titles(citations: list[dict], titles: dict[int, str]) -> list[dict]:
    """把知识点标题补进引用条目。"""
    for citation in citations:
        kp_id = citation.get("kp_id")
        if kp_id in titles:
            citation["kp_title"] = titles[kp_id]
    return citations


def prepare_answer(
    session: Session,
    *,
    course_uuid: str,
    question: str,
    top_k: int = 5,
) -> dict:
    """执行检索并判定是否可答（不调用 LLM）。

    返回 ``{"refused": bool, "reason": str, "citations": [...], "context": str, "candidates": [...]}``
    """
    candidates = retrieval.search(session, course_uuid, question, top_k=top_k)
    context, citations = retrieval.build_context(candidates)
    if not retrieval.has_evidence(candidates):
        return {
            "refused": True,
            "reason": REFUSAL_REASON,
            "citations": [],
            "context": "",
            "candidates": [],
        }
    return {
        "refused": False,
        "reason": "",
        "citations": citations,
        "context": context,
        "candidates": candidates,
    }


def build_tutor_messages(question: str, context: str) -> list[dict[str, str]]:
    """构造答疑提示词：资料在前，问题在后。"""
    return [
        {"role": "system", "content": TUTOR_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"【参考资料】\n{context}\n\n"
                f"【学生问题】{question}\n\n"
                "请仅依据参考资料回答，并在句末用 [编号] 标注来源。"
            ),
        },
    ]


def extractive_answer(
    candidates: list[retrieval.Candidate], limit: int = 1200
) -> str:
    """无 LLM 时的抽取式回答：拼接最相关原文，不添加任何新表述。"""
    parts = ["（AI 未配置，以下为知识库原文摘录，未做改写）"]
    used = 0
    for index, candidate in enumerate(candidates, start=1):
        excerpt = candidate.text.strip()
        if not excerpt:
            continue
        if used + len(excerpt) > limit:
            excerpt = excerpt[: max(0, limit - used)]
        used += len(excerpt)
        parts.append(f"[{index}] 《{candidate.title}》\n{excerpt}")
        if used >= limit:
            break
    return "\n\n".join(parts)


def _refuse(session: Session, ctx: RunContext, reason: str, question: str) -> dict:
    """统一拒答：写 refused 状态并返回结构化说明。"""
    ctx.trace.emit_sync("refusal", reason)
    finish_run(
        session,
        ctx.run,
        status="refused",
        output={"refused": True, "reason": reason, "question": question},
        citations=[],
        trace=ctx.trace.events,
        error=reason,
    )
    return {
        "refused": True,
        "reason": reason,
        "answer": "",
        "degraded": False,
        "citations": [],
        "run_id": ctx.run_id,
        "trace": ctx.trace.events,
    }


def run_tutor_ask(
    session: Session,
    *,
    user_id: int,
    course_uuid: str,
    question: str,
    queue=None,
) -> dict:
    """非流式答疑。"""
    ctx: RunContext = begin(
        session,
        user_id=user_id,
        agent_type="tutor",
        course_uuid=course_uuid,
        input_payload={"question": question},
        queue=queue,
    )
    try:
        timer = StepTimer()
        prepared = prepare_answer(session, course_uuid=course_uuid, question=question)
        ctx.trace.emit_sync(
            "retrieval",
            f"检索到 {len(prepared['candidates'])} 条候选，引用 {len(prepared['citations'])} 条",
            step_ms=timer.ms(),
        )
        if prepared["refused"]:
            return _refuse(session, ctx, prepared["reason"], question)

        kp_ids = [c["kp_id"] for c in prepared["citations"] if c.get("kp_id")]
        titles = _kp_titles(session, list({int(i) for i in kp_ids}))
        citations = _attach_kp_titles(prepared["citations"], titles)

        timer = StepTimer()
        ctx.trace.emit_sync("llm_call", "生成答疑回答", run_id=ctx.run_id)
        llm_result = run_async(
            gateway.generate(
                session,
                user_id=user_id,
                messages=build_tutor_messages(question, prepared["context"]),
                model_tier="standard",
                agent_run=ctx.run,
                temperature=0.2,
            )
        )
        if llm_result.degraded:
            # 降级：直接给原文摘录，明确说明不是 AI 生成
            answer = extractive_answer(prepared["candidates"])
            ctx.trace.emit_sync(
                "degraded",
                f"LLM 不可用，返回原文摘录：{llm_result.reason}",
                step_ms=timer.ms(),
            )
            finish_run(
                session,
                ctx.run,
                status="degraded",
                output={"answer": answer, "degraded": True},
                citations=citations,
                trace=ctx.trace.events,
                error=llm_result.reason,
            )
            return {
                "refused": False,
                "answer": answer,
                "degraded": True,
                "citations": citations,
                "run_id": ctx.run_id,
                "trace": ctx.trace.events,
            }

        # 引用校验：答案必须至少包含一个合法的 [n] 引用。
        # 否则降级为原文摘录（摘录本身带编号引用），不把"无引用的模型自由发挥"
        # 当作成功结果返回。
        used_indexes = extract_citation_indexes(llm_result.text)
        if citations and not any(1 <= i <= len(citations) for i in used_indexes):
            ctx.trace.emit_sync("validation", "回答未包含有效引用，降级为原文摘录")
            answer = extractive_answer(prepared["candidates"])
            finish_run(
                session,
                ctx.run,
                status="degraded",
                output={"answer": answer, "degraded": True},
                citations=citations,
                trace=ctx.trace.events,
                error="回答未包含有效引用",
            )
            return {
                "refused": False,
                "answer": answer,
                "degraded": True,
                "citations": citations,
                "run_id": ctx.run_id,
                "trace": ctx.trace.events,
            }

        ctx.trace.emit_sync("validation", "答案生成完成", step_ms=timer.ms())
        ctx.trace.emit_sync("agent_end", "答疑完成")
        finish_run(
            session,
            ctx.run,
            status="succeeded",
            output={"answer": llm_result.text, "degraded": False},
            citations=citations,
            trace=ctx.trace.events,
        )
        return {
            "refused": False,
            "answer": llm_result.text,
            "degraded": False,
            "citations": citations,
            "run_id": ctx.run_id,
            "trace": ctx.trace.events,
        }
    except Exception as exc:  # pragma: no cover
        logger.exception("答疑 Agent 执行失败")
        ctx.trace.emit_sync("error", f"答疑失败：{exc}")
        finish_run(
            session, ctx.run, status="failed", trace=ctx.trace.events, error=str(exc)[:900]
        )
        raise


async def stream_tutor_answer(
    session: Session,
    *,
    user_id: int,
    course_uuid: str,
    question: str,
    queue=None,
) -> AsyncIterator[dict[str, Any]]:
    """流式答疑（异步）：边检索/生成边产出事件。

    与同步版共享全部判定逻辑（``prepare_answer``），区别只是 LLM 走
    ``gateway.generate_stream``，答案逐段下发。
    """
    ctx: RunContext = begin(
        session,
        user_id=user_id,
        agent_type="tutor",
        course_uuid=course_uuid,
        input_payload={"question": question, "stream": True},
        queue=queue,
    )
    # trace 游标：每完成一步就把"新增的事件"作为 SSE trace 事件下发，
    # 这样前端能看到 retrieval → llm_call → delta… 的实时轨迹。
    cursor = 0

    def drain() -> list[dict[str, Any]]:
        nonlocal cursor
        events = ctx.trace.events[cursor:]
        cursor = len(ctx.trace.events)
        return events

    try:
        timer = StepTimer()
        prepared = prepare_answer(session, course_uuid=course_uuid, question=question)
        ctx.trace.emit_sync(
            "retrieval",
            f"检索到 {len(prepared['candidates'])} 条候选，引用 {len(prepared['citations'])} 条",
            step_ms=timer.ms(),
        )
        for event in drain():
            yield {"type": "trace", "event": event}

        if prepared["refused"]:
            ctx.trace.emit_sync("refusal", prepared["reason"])
            finish_run(
                session,
                ctx.run,
                status="refused",
                output={"refused": True, "reason": prepared["reason"]},
                trace=ctx.trace.events,
                error=prepared["reason"],
            )
            for event in drain():
                yield {"type": "trace", "event": event}
            yield {"type": "refused", "reason": prepared["reason"], "run_id": ctx.run_id}
            yield {"type": "done", "run_id": ctx.run_id, "refused": True}
            return

        kp_ids = [c["kp_id"] for c in prepared["citations"] if c.get("kp_id")]
        titles = _kp_titles(session, list({int(i) for i in kp_ids}))
        citations = _attach_kp_titles(prepared["citations"], titles)

        timer = StepTimer()
        ctx.trace.emit_sync("llm_call", "流式生成答疑回答", run_id=ctx.run_id)
        for event in drain():
            yield {"type": "trace", "event": event}

        answer_parts: list[str] = []
        reasoning_parts: list[str] = []
        degraded = False
        async for chunk in gateway.generate_stream(
            session,
            user_id=user_id,
            messages=build_tutor_messages(question, prepared["context"]),
            model_tier="standard",
            agent_run=ctx.run,
            temperature=0.2,
        ):
            if chunk["type"] == "reasoning":
                reasoning_parts.append(chunk["text"])
                yield {"type": "reasoning", "text": chunk["text"]}
            elif chunk["type"] == "delta":
                answer_parts.append(chunk["text"])
                yield {"type": "delta", "text": chunk["text"]}
            elif chunk["type"] == "degraded":
                degraded = True
                ctx.trace.emit_sync("degraded", f"LLM 流式失败：{chunk['result'].reason}")
                for event in drain():
                    yield {"type": "trace", "event": event}
                fallback = extractive_answer(prepared["candidates"])
                answer_parts.append(fallback)
                yield {"type": "delta", "text": fallback}

        answer = "".join(answer_parts)
        # 引用校验：答案必须至少含一个 [n]，且编号在 citations 范围内。
        # 早期版本直接返回模型文本，即使一个引用都没有也标记 succeeded，
        # "所有生成内容必须带引用"只在 citations 字段层面成立。
        used_indexes = extract_citation_indexes(answer)
        valid = [i for i in used_indexes if 1 <= i <= len(citations)]
        if not degraded and citations and not valid:
            ctx.trace.emit_sync("validation", "回答未包含有效引用，降级为原文摘录")
            degraded = True
            answer = extractive_answer(prepared["candidates"])
            yield {"type": "delta", "text": answer}
        ctx.trace.emit_sync("agent_end", "答疑完成", step_ms=timer.ms())
        for event in drain():
            yield {"type": "trace", "event": event}
        finish_run(
            session,
            ctx.run,
            status="degraded" if degraded else "succeeded",
            output={
                "answer": answer,
                "degraded": degraded,
                # 思考过程与回答一起落库，刷新后仍可展开查看
                "reasoning": "".join(reasoning_parts),
            },
            citations=citations,
            trace=ctx.trace.events,
        )
        yield {"type": "citations", "citations": citations}
        yield {"type": "done", "run_id": ctx.run_id, "degraded": degraded}
    except GeneratorExit:
        # 客户端断开时 Python 向生成器抛 GeneratorExit（BaseException，
        # 之前的 `except Exception` 捕获不到），run 会永远停在 running。
        # 这里显式收尾后重新抛出，让生成器正常关闭。
        finish_run(
            session,
            ctx.run,
            status="cancelled",
            trace=ctx.trace.events,
            error="客户端断开连接",
        )
        raise
    except Exception as exc:  # pragma: no cover
        logger.exception("流式答疑失败")
        ctx.trace.emit_sync("error", f"答疑失败：{exc}")
        finish_run(
            session, ctx.run, status="failed", trace=ctx.trace.events, error=str(exc)[:900]
        )
        yield {"type": "error", "message": str(exc)[:500]}


def extract_citation_indexes(answer: str) -> list[int]:
    """从答案里解析出 ``[1]`` 形式的引用编号（供前端高亮/校验）。"""
    return sorted({int(match) for match in re.findall(r"\[(\d+)\]", answer or "")})


__all__ = [
    "REFUSAL_REASON",
    "TUTOR_SYSTEM_PROMPT",
    "build_tutor_messages",
    "extract_citation_indexes",
    "extractive_answer",
    "prepare_answer",
    "run_tutor_ask",
    "stream_tutor_answer",
]

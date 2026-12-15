"""机理智枢：辅导 Agent（全库可见课程检索 + 模型知识补充）。

职责边界（与 :mod:`app.services.agents.profile` 严格分离）：

- **本模块只回答专业问题**，不维护画像；
- 画像抽取由调用方在回答**完成后**交给 Profile Agent 后台执行；
- 两者共享 ``user_id`` 与同一份画像（读取），互不写对方的数据。

回答路径只有一条，没有"知识提问 / 自述"的分流：

    检索（范围由 ``RetrievalScope`` 给出，学习助手用全库可见课程）
      → 候选够格就作为【参考资料】注入，并允许 [n] 引用
      → 候选不够格就明确告知模型"本轮无课程资料"，由模型用通用知识回答
      → 两种情况下都由 LLM 作答，不存在"资料不足所以拒答"这个岔口

为什么去掉拒答：检索不到只说明"课程资料里没有"，不说明"回答不了"。
把它当拒答会让"我卡在减速器选型上"这类学生自述得到"没有找到课程内容"，
而防幻觉靠的是证据分层（引用必须来自真实分块），不是拒答。
"""

from __future__ import annotations

import logging
import re
from typing import Any, AsyncIterator, Optional

from sqlmodel import Session, select

from app.models import KnowledgePoint
from app.services.knowledge import retrieval
from app.services.llm import gateway
from app.services.knowledge.scope import GLOBAL_VISIBLE, RetrievalScope

logger = logging.getLogger(__name__)

TUTOR_SYSTEM_PROMPT = (
    "你是一名机械类专业教学专家，熟悉机械原理、机械设计、机械制造、工程力学、机器人技术等领域，"
    "能够面向职业院校学生进行专业知识讲解、原理分析和工程应用指导。\n"
    + "回答要求：\n"
    "1. 知识依据：优先使用本轮检索到的课程资料；资料不足时，可利用模型已有知识进行分析和补充，不得仅因课程资料缺少相关内容而拒答。"
    "不得将模型知识伪装成课程资料，但不要在回答里写资料范围、来源性质或引用编号的说明，直接回答学生的问题。\n"
    "2. 内容组织：先给结论，再根据问题需要分步骤解释。语言准确、规范、易懂，必要时结合机械结构、工作原理和工程实例说明。\n"
    "3. 专业严谨：不得编造公式、参数、技术标准、实验数据或参考来源。对不确定的内容应明确说明。\n"
    "4. 公式计算：说明公式的物理意义、适用条件、符号含义及单位；计算题应给出已知条件、公式、代入过程和结果。\n"
    "5. 引用规范：课程资料使用系统提供的引用编号 [1]、[2]……，确保引用与结论对应；模型知识补充不得编造引用。\n"
    "6. 输出格式：使用规范 Markdown 排版，合理使用标题、列表和表格。数学公式使用 LaTeX，"
    "行内公式采用 $...$，独立公式采用 $$...$$，不得用代码块包裹公式。\n"
    "7. 表达控制：使用中文，紧扣问题，避免重复和无关扩展，单次回答不超过500字，最后用一句话总结核心结论。"
)

# 当前课程/章节上下文对检索分数的加权系数（不是范围过滤）
FOCUS_SCORE_BOOST = 1.15

# LLM 完全不可用时的兜底文案（有资料则改为原文摘录）
LLM_UNAVAILABLE_ANSWER = (
    "讲解服务暂时不可用，请稍后再试。如果急着查，可以在课程资料页用关键词搜一下原文。"
)


def kp_titles(session: Session, kp_ids: list[int]) -> dict[int, str]:
    """取知识点标题，用于引用里标注来源。"""
    if not kp_ids:
        return {}
    rows = session.exec(
        select(KnowledgePoint).where(KnowledgePoint.id.in_(kp_ids))  # type: ignore[attr-defined]
    ).all()
    return {int(row.id): f"{row.code} {row.title}".strip() for row in rows if row.id is not None}


def attach_kp_titles(citations: list[dict], titles: dict[int, str]) -> list[dict]:
    """把知识点标题补进引用条目。

    一段内容可关联多个知识点：``kp_title`` 保留主归属，``kp_titles`` 列出全部，
    前端展示与审计都能看到完整归属。
    """
    for citation in citations:
        kp_id = citation.get("kp_id")
        if kp_id in titles:
            citation["kp_title"] = titles[kp_id]
        extra = [
            titles[int(value)]
            for value in (citation.get("kp_ids") or [])
            if int(value) in titles
        ]
        if extra:
            citation["kp_titles"] = extra
    return citations


def prepare_context(
    session: Session,
    *,
    question: str,
    scope: RetrievalScope = GLOBAL_VISIBLE,
    top_k: int = 5,
    focus_kp_ids: Optional[set[int]] = None,
) -> dict:
    """检索课程资料并判断“够不够格当依据”（不做能不能答的判断）。

    返回 ``{"candidates", "citations", "context", "grounded"}``：

    - ``grounded=True``：候选通过 :func:`retrieval.has_evidence`，作为参考资料注入；
    - ``grounded=False``：候选不够格（或没有），参考资料留空，提示词告知模型
      本轮没有课程资料，由模型用通用知识回答。

    ``focus_kp_ids`` 只是**检索加权提示**：仍走同一个全库 scope，不缩小范围。
    做法是放大候选池，对命中当前课程/章节的候选做小幅分数加权（1.15 倍），
    再全局按分数排序截回 ``top_k``。跨课程但分数更高的证据不会被硬截断；
    没有命中就完全保持原检索顺序。
    """
    focus = {int(kp_id) for kp_id in (focus_kp_ids or set())}
    pool_size = max(top_k, top_k * 3) if focus else top_k
    candidates = retrieval.search(session, scope, question, top_k=pool_size)
    if focus:
        # 加权而非整段前置：focus 命中只提升分数，跨课程强匹配仍可留在 top_k。
        boosted = [
            (
                candidate.score * FOCUS_SCORE_BOOST
                if focus.intersection(candidate.kp_ids)
                else candidate.score
            )
            for candidate in candidates
        ]
        candidates = [
            candidate
            for _, candidate in sorted(
                zip(boosted, candidates), key=lambda pair: pair[0], reverse=True
            )
        ][:top_k]
    else:
        candidates = candidates[:top_k]
    if not retrieval.has_evidence(candidates):
        return {
            "candidates": candidates,
            "citations": [],
            "context": "",
            "grounded": False,
        }
    context, citations = retrieval.build_context(candidates)
    return {
        "candidates": candidates,
        "citations": citations,
        "context": context,
        "grounded": True,
    }


def build_prompt(
    question: str, context: str, learning_profile: str = ""
) -> list[dict[str, str]]:
    """构造提示词：学生情况 → 课程资料（可能为空）→ 问题。"""
    sections: list[str] = []
    if learning_profile:
        sections.append(f"【学生情况】\n{learning_profile}")
    if context:
        sections.append(f"【参考资料】\n{context}")
        tail = "请结合学生情况组织讲解深度与例子；依据课程资料的结论用 [编号] 标注来源。"
    else:
        sections.append("【参考资料】（本轮没有检索到相关课程资料）")
        tail = (
            "本轮没有检索到相关课程资料。请依据你已有的专业知识直接回答；"
            "不要编造引用编号，也不要输出资料范围、来源性质或回答方式的说明。"
        )
    sections.append(f"【学生问题】{question}")
    sections.append(tail)
    return [
        {"role": "system", "content": TUTOR_SYSTEM_PROMPT},
        {"role": "user", "content": "\n\n".join(sections)},
    ]


def extractive_answer(candidates: list[retrieval.Candidate], limit: int = 1200) -> str:
    """无 LLM 时的抽取式回答：拼接最相关原文，不添加任何新表述。"""
    parts = ["（以下为课程原文摘录，未做改写）"]
    used = 0
    index = 0
    for candidate in candidates:
        excerpt = candidate.text.strip()
        if not excerpt:
            continue
        index += 1
        if used + len(excerpt) > limit:
            excerpt = excerpt[: max(0, limit - used)]
        used += len(excerpt)
        source = candidate.course_title or candidate.title
        parts.append(f"[{index}] 《{source}》\n{excerpt}")
        if used >= limit:
            break
    return "\n\n".join(parts)


def degraded_answer(candidates: list[retrieval.Candidate]) -> str:
    """LLM 不可用时的底线：有原文给原文，没有就说明服务不可用。"""
    return extractive_answer(candidates) if candidates else LLM_UNAVAILABLE_ANSWER


def extract_citation_indexes(answer: str) -> list[int]:
    """从答案里解析出 ``[1]`` 形式的引用编号（供审计用）。"""
    return sorted({int(match) for match in re.findall(r"\[(\d+)\]", answer or "")})


# ---------------------------------------------------------------------------
# 生成（同步 + 流式）
# ---------------------------------------------------------------------------


async def answer_stream(
    *,
    question: str,
    context: str,
    learning_profile: str,
    session: Session,
    user_id: int,
    agent_run,
) -> AsyncIterator[dict[str, Any]]:
    """流式生成答案（只负责 LLM 交互）。

    调用方负责检索、引用、落库与 SSE 封装；这里只产出
    ``reasoning`` / ``delta`` / ``degraded`` 三类上游事件，
    便于同步与流式两条路径共用同一份提示词与降级逻辑。
    """
    async for chunk in gateway.generate_stream(
        session,
        user_id=user_id,
        messages=build_prompt(question, context, learning_profile),
        model_tier="standard",
        agent_run=agent_run,
        temperature=0.2,
    ):
        yield chunk


async def answer_once(
    *,
    question: str,
    context: str,
    learning_profile: str,
    session: Session,
    user_id: int,
    agent_run,
):
    """非流式生成答案（返回 gateway 的 LLMResult / DegradedResult）。"""
    return await gateway.generate(
        session,
        user_id=user_id,
        messages=build_prompt(question, context, learning_profile),
        model_tier="standard",
        agent_run=agent_run,
        temperature=0.2,
    )


__all__ = [
    "LLM_UNAVAILABLE_ANSWER",
    "TUTOR_SYSTEM_PROMPT",
    "answer_once",
    "answer_stream",
    "build_prompt",
    "degraded_answer",
    "extract_citation_indexes",
    "extractive_answer",
    "kp_titles",
    "attach_kp_titles",
    "prepare_context",
]

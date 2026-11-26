"""辅导 Agent 测试：无依据拒答、有依据作答、降级摘录、引用绑定。"""

from __future__ import annotations

import pytest
from sqlmodel import Session

from app.services.agents import tutor as tutor_agent
from app.services.gateway import LLMResult


def test_refuses_out_of_corpus_question(session: Session, corpus: dict, student):
    """知识库外的问题必须 refused=True 且带原因，且不调用 LLM。"""
    result = tutor_agent.run_tutor_ask(
        session,
        user_id=student.id,
        course_uuid=corpus["course"].course_uuid,
        question="量子计算机的退相干时间通常是多少？",
    )
    assert result["refused"] is True
    assert result["reason"] == tutor_agent.REFUSAL_REASON
    assert result["citations"] == []
    assert result["answer"] == ""


def test_refusal_writes_run_status(session: Session, corpus: dict, student):
    """拒答也要留下运行记录（status=refused），便于审计。"""
    
    from app.models import AgentRun

    result = tutor_agent.run_tutor_ask(
        session,
        user_id=student.id,
        course_uuid=corpus["course"].course_uuid,
        question="请介绍一下股票市场的走势",
    )
    run = session.get(AgentRun, result["run_id"])
    assert run is not None
    assert run.status == "refused"
    assert run.error


def test_answers_with_citations_when_evidence_exists(
    session: Session, corpus: dict, student, monkeypatch: pytest.MonkeyPatch
):
    """有依据时调用 LLM，返回答案 + 引用（引用来自真实分块）。"""
    captured: dict = {}

    async def _fake(session, **kwargs):  # noqa: ANN001, ARG001
        captured["messages"] = kwargs["messages"]
        return LLMResult(text="机械臂由基座、连杆、关节和末端执行器组成 [1]。", model="fake")

    monkeypatch.setattr("app.services.gateway.generate", _fake)
    result = tutor_agent.run_tutor_ask(
        session,
        user_id=student.id,
        course_uuid=corpus["course"].course_uuid,
        question="机械臂由哪些部分组成？",
    )
    assert result["refused"] is False
    assert result["degraded"] is False
    assert result["citations"], "必须带引用"
    assert all(citation["chunk_id"] for citation in result["citations"])
    assert all(citation["license"] for citation in result["citations"])
    # 提示词里必须真的注入了参考资料
    prompt_text = "".join(message["content"] for message in captured["messages"])
    assert "机械臂由基座" in prompt_text
    assert "【参考资料】" in prompt_text


def test_degraded_answer_is_extractive(
    session: Session, corpus: dict, student, monkeypatch: pytest.MonkeyPatch
):
    """无 LLM 时返回原文摘录，并明确标注未改写。"""
    from app.services.gateway import DegradedResult

    async def _fake(session, **kwargs):  # noqa: ANN001, ARG001
        return DegradedResult(reason="未配置")

    monkeypatch.setattr("app.services.gateway.generate", _fake)
    result = tutor_agent.run_tutor_ask(
        session,
        user_id=student.id,
        course_uuid=corpus["course"].course_uuid,
        question="关节是怎么驱动的？",
    )
    assert result["refused"] is False
    assert result["degraded"] is True
    assert "未做改写" in result["answer"]
    assert "伺服电机" in result["answer"]
    assert result["citations"]


def test_prepare_answer_reports_no_evidence_for_empty_course(session: Session, course, student):
    """课程没有任何资料时，prepare_answer 直接判定拒答。"""
    prepared = tutor_agent.prepare_answer(
        session, course_uuid=course.course_uuid, question="机械臂是什么"
    )
    assert prepared["refused"] is True
    assert prepared["candidates"] == []


def test_extractive_answer_marks_not_ai_generated():
    """抽取式回答的首行必须说明来源性质。"""
    candidate = __import__("app.services.retrieval", fromlist=["Candidate"]).Candidate(
        chunk_id=1, document_id=1, kp_id=None, title="讲义", text="原文内容", score=0.9
    )
    answer = tutor_agent.extractive_answer([candidate])
    assert answer.startswith("（以下为课程原文摘录")
    assert "原文内容" in answer


def test_extract_citation_indexes_parses_brackets():
    assert tutor_agent.extract_citation_indexes("结论见 [1] 与 [2]，另见 [1]。") == [1, 2]
    assert tutor_agent.extract_citation_indexes("没有引用") == []


def test_prompt_contains_safety_rules():
    """系统提示词必须包含防幻觉约束。"""
    messages = tutor_agent.build_tutor_messages("问题", "资料")
    system = messages[0]["content"]
    assert "不得编造" in system
    assert "[1]" in system

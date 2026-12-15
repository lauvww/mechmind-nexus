"""学习助手 Agent 测试：全库检索、模型知识补充、降级、引用。

分工：检索与提示词在 tutor Agent，编排在 API 层（``api/assistant.py``）。
所以这里测 Agent 的纯函数与"候选够不够格"，编排流程在 ``test_api.py`` 覆盖。
"""

from __future__ import annotations

import pytest
from sqlmodel import Session

from app.services.knowledge import scope
from app.services.agents import tutor as tutor_agent


def test_prepare_context_empty_course_is_not_grounded(session: Session, course):
    """课程没有资料 → grounded=False，但候选照常返回（不是拒答）。"""
    prepared = tutor_agent.prepare_context(
        session, question="机械臂是什么", scope=scope.for_course(course.course_uuid)
    )
    assert prepared["candidates"] == []
    assert prepared["citations"] == []
    assert prepared["context"] == ""
    assert prepared["grounded"] is False


def test_prepare_context_marks_grounded_when_evidence_passes(
    session: Session, corpus: dict
):
    """有依据时 grounded=True，参考资料带编号注入。"""
    prepared = tutor_agent.prepare_context(
        session,
        question="机械臂由哪些部分组成？",
        scope=scope.for_course(corpus["course"].course_uuid),
    )
    assert prepared["grounded"] is True
    assert prepared["citations"]
    assert "[1]" in prepared["context"]


def test_prepare_context_drops_noise_candidates(session: Session, corpus: dict):
    """候选不够格时结构上不给参考资料——避免把通用词凑出来的噪声当课程依据。"""
    prepared = tutor_agent.prepare_context(
        session,
        question="量子计算机的退相干时间通常是多少？",
        scope=scope.for_course(corpus["course"].course_uuid),
    )
    assert prepared["grounded"] is False
    assert prepared["context"] == ""
    assert prepared["citations"] == []


def test_prompt_with_context_asks_for_citations():
    messages = tutor_agent.build_prompt("问题", "【1】原文", "")
    user = messages[1]["content"]
    assert "【参考资料】" in user
    assert "[编号]" in user


def test_prompt_without_context_answers_without_meta_notice():
    """没有资料时仍直接回答，但不能把资料范围说明写进用户看到的正文。"""
    messages = tutor_agent.build_prompt("问题", "", "")
    user = messages[1]["content"]
    assert "本轮没有检索到相关课程资料" in user
    assert "直接回答" in user
    assert "不要编造引用编号" in user
    assert "通用专业知识" not in user
    assert "非本课程资料" not in user


def test_prompt_includes_learning_profile():
    messages = tutor_agent.build_prompt("问题", "资料", "- 薄弱环节：减速器选型")
    assert "【学生情况】" in messages[1]["content"]
    assert "减速器选型" in messages[1]["content"]


def test_system_prompt_has_safety_rules():
    system = tutor_agent.build_prompt("问题", "")[0]["content"]
    assert "不得编造" in system
    assert "[1]" in system


def test_extractive_answer_marks_not_rewritten():
    from app.services.knowledge.retrieval import Candidate

    candidate = Candidate(
        chunk_id=1, kp_ids=(), kp_id=None, title="讲义", text="原文内容", score=0.9
    )
    answer = tutor_agent.extractive_answer([candidate])
    assert answer.startswith("（以下为课程原文摘录")
    assert "原文内容" in answer


def test_degraded_answer_prefers_excerpt_then_falls_back():
    from app.services.knowledge.retrieval import Candidate

    candidate = Candidate(
        chunk_id=1, kp_ids=(), kp_id=None, title="讲义", text="原文内容", score=0.9
    )
    assert "原文内容" in tutor_agent.degraded_answer([candidate])
    assert tutor_agent.degraded_answer([]) == tutor_agent.LLM_UNAVAILABLE_ANSWER


def test_extract_citation_indexes():
    assert tutor_agent.extract_citation_indexes("见 [1] 与 [2]") == [1, 2]
    assert tutor_agent.extract_citation_indexes("没有引用") == []


def test_global_scope_sees_published_courses_only(
    session: Session, corpus: dict, other_course
):
    """全库检索包含所有已发布课程；草稿课程的资料不进。"""
    from app.models import Course, CourseStatus
    from tests.conftest import add_document

    add_document(
        session, other_course, title="液压泵选型", text="液压泵选型需确定压力与流量。"
    )
    prepared = tutor_agent.prepare_context(
        session, question="液压泵怎么选型？", scope=scope.GLOBAL_VISIBLE
    )
    assert any("液压泵" in row.text for row in prepared["candidates"])

    # 把其他课程改成草稿后，全库检索不能再命中它
    other_course.status = CourseStatus.DRAFT
    session.add(other_course)
    session.commit()
    from app.services.knowledge.cache import invalidate_retrieval

    invalidate_retrieval([other_course.course_uuid], affects_global=True)
    prepared = tutor_agent.prepare_context(
        session, question="液压泵怎么选型？", scope=scope.GLOBAL_VISIBLE
    )
    assert all("液压泵" not in row.text for row in prepared["candidates"])


def test_course_scope_stays_isolated(session: Session, corpus: dict, other_course):
    """课程内范围只检索那门课。"""
    from tests.conftest import add_document

    add_document(
        session, other_course, title="液压泵选型", text="液压泵选型需确定压力与流量。"
    )
    prepared = tutor_agent.prepare_context(
        session,
        question="液压泵怎么选型？",
        scope=scope.for_course(corpus["course"].course_uuid),
    )
    assert all("液压泵" not in row.text for row in prepared["candidates"])

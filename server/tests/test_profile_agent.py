"""学习情况 Agent 测试：模型判断增量、无信息不写库、并发安全、只补不覆盖。

设计约定（改动前请先读）：

- **不做关键词判断**。有没有信息由模型在固定 JSON 结构下判断；
- **没有信息就不写库**，不为了"更新而更新"；
- **不推断掌握程度**，只记录学生明确说过的关于自己的话；
- 写库用 ``revision`` 乐观并发 + ``last_evidence_hash`` 去重。
"""

from __future__ import annotations

import pytest
from sqlmodel import Session, select

from app.models import LearningProfile
from app.services.agents import profile as profile_agent
from app.services.llm.gateway import DegradedResult, LLMResult

EMPTY_JSON = """{
  "knowledge_base": "",
  "cognitive_style": "",
  "pace": "",
  "goal": "",
  "weaknesses": [],
  "interests": [],
  "confidence": {"knowledge_base": 0, "cognitive_style": 0, "pace": 0,
                 "goal": 0, "weaknesses": 0, "interests": 0}
}"""

FULL_JSON = """{
  "knowledge_base": "已学过工程力学与机械制图",
  "cognitive_style": "视觉型，喜欢动画演示",
  "pace": "每天 2 小时",
  "goal": "备战工业机器人技能大赛",
  "weaknesses": ["减速器选型"],
  "interests": ["机器人"],
  "confidence": {"knowledge_base": 0.9, "cognitive_style": 0.8, "pace": 0.7,
                 "goal": 0.9, "weaknesses": 0.6, "interests": 0.7}
}"""

PARTIAL_JSON = """{
  "knowledge_base": "",
  "cognitive_style": "",
  "pace": "",
  "goal": "",
  "weaknesses": ["液压缸密封选型"],
  "interests": [],
  "confidence": {"knowledge_base": 0, "cognitive_style": 0, "pace": 0,
                 "goal": 0, "weaknesses": 0.8, "interests": 0}
}"""


def _fake_llm(payload: str, *, degraded: bool = False, reason: str = ""):
    async def _generate(session, **kwargs):  # noqa: ANN001, ARG001
        if degraded:
            return DegradedResult(reason=reason or "测试降级")
        return LLMResult(text=payload, model="fake")

    return _generate


def test_no_signal_means_no_write(session: Session, student, monkeypatch: pytest.MonkeyPatch):
    """模型返回六维全空 → 不写库（不为更新而更新）。"""
    monkeypatch.setattr("app.services.llm.gateway.generate", _fake_llm(EMPTY_JSON))
    parsed = profile_agent.extract_increment(
        session, user_id=student.id, text="齿轮的失效形式有哪些？"
    )
    assert parsed is None
    assert profile_agent.get_profile(session, student.id) is None


def test_degraded_llm_means_no_write(session: Session, student, monkeypatch: pytest.MonkeyPatch):
    """LLM 不可用时跳过，不退回规则猜测（猜出来的画像会污染下游）。"""
    monkeypatch.setattr(
        "app.services.llm.gateway.generate", _fake_llm("", degraded=True, reason="未配置")
    )
    assert (
        profile_agent.extract_increment(session, user_id=student.id, text="我零基础")
        is None
    )
    assert profile_agent.get_profile(session, student.id) is None


def test_invalid_json_means_no_write(session: Session, student, monkeypatch: pytest.MonkeyPatch):
    """结构不合法时跳过，不猜。"""

    async def _bad(session, **kwargs):  # noqa: ANN001, ARG001
        return LLMResult(text="这不是 JSON", model="fake")

    monkeypatch.setattr("app.services.llm.gateway.generate", _bad)
    assert profile_agent.extract_increment(
        session, user_id=student.id, text="我零基础"
    ) is None


def test_increment_is_persisted(session: Session, student, monkeypatch: pytest.MonkeyPatch):
    """有信息时写入画像，六个维度齐全、置信度保留。"""
    monkeypatch.setattr("app.services.llm.gateway.generate", _fake_llm(FULL_JSON))
    parsed = profile_agent.extract_increment(
        session, user_id=student.id, text="我学过工程力学，想准备机器人比赛"
    )
    assert parsed is not None
    record = profile_agent.persist_increment(
        session, user_id=student.id, parsed=parsed, evidence_hash="h1"
    )
    assert record is not None
    assert record.dimensions["goal"] == "备战工业机器人技能大赛"
    assert record.dimensions["weaknesses"] == ["减速器选型"]
    assert record.confidence["goal"] == 0.9
    assert record.revision == 1


def test_merge_keeps_old_values(session: Session, student, monkeypatch: pytest.MonkeyPatch):
    """第二次只说薄弱点时，第一次记下的目标不能被抹掉。"""
    monkeypatch.setattr("app.services.llm.gateway.generate", _fake_llm(FULL_JSON))
    first = profile_agent.persist_increment(
        session,
        user_id=student.id,
        parsed=profile_agent.extract_increment(session, user_id=student.id, text="A"),
        evidence_hash="h1",
    )
    assert first is not None

    monkeypatch.setattr("app.services.llm.gateway.generate", _fake_llm(PARTIAL_JSON))
    second = profile_agent.persist_increment(
        session,
        user_id=student.id,
        parsed=profile_agent.extract_increment(session, user_id=student.id, text="B"),
        evidence_hash="h2",
    )
    assert second is not None
    assert second.dimensions["goal"] == "备战工业机器人技能大赛", "旧目标必须保留"
    assert second.dimensions["weaknesses"] == [
        "减速器选型",
        "液压缸密封选型",
    ], "列表维度做并集，旧薄弱点不能丢"
    assert second.revision == 2


def test_confidence_only_rises(session: Session, student, monkeypatch: pytest.MonkeyPatch):
    """置信度只升不降：已确认的信息不会因一次模糊表述被降级。"""
    monkeypatch.setattr("app.services.llm.gateway.generate", _fake_llm(FULL_JSON))
    profile_agent.persist_increment(
        session,
        user_id=student.id,
        parsed=profile_agent.extract_increment(session, user_id=student.id, text="A"),
        evidence_hash="h1",
    )
    low = FULL_JSON.replace('"goal": 0.9', '"goal": 0.2')
    monkeypatch.setattr("app.services.llm.gateway.generate", _fake_llm(low))
    record = profile_agent.persist_increment(
        session,
        user_id=student.id,
        parsed=profile_agent.extract_increment(session, user_id=student.id, text="B"),
        evidence_hash="h2",
    )
    assert record is not None
    assert record.confidence["goal"] == 0.9


def test_same_evidence_is_ignored(session: Session, student, monkeypatch: pytest.MonkeyPatch):
    """同一句话重复提交不会把画像改写两遍（hash 去重）。"""
    monkeypatch.setattr("app.services.llm.gateway.generate", _fake_llm(FULL_JSON))
    parsed = profile_agent.extract_increment(session, user_id=student.id, text="同一句")
    first = profile_agent.persist_increment(
        session, user_id=student.id, parsed=parsed, evidence_hash="same"
    )
    assert first is not None
    second = profile_agent.persist_increment(
        session, user_id=student.id, parsed=parsed, evidence_hash="same"
    )
    assert second is None
    stored = profile_agent.get_profile(session, student.id)
    assert stored is not None
    assert stored.revision == 1


def test_learn_from_question_uses_own_session(session: Session, student, monkeypatch: pytest.MonkeyPatch):
    """后台入口用独立会话：调用方会话关闭后画像仍然写进去了。"""
    monkeypatch.setattr("app.services.llm.gateway.generate", _fake_llm(FULL_JSON))
    created = profile_agent.learn_from_question(student.id, "我学过工程力学，想准备机器人比赛")
    assert created is not None

    session.expire_all()
    stored = session.exec(
        select(LearningProfile).where(LearningProfile.user_id == student.id)
    ).first()
    assert stored is not None
    assert stored.dimensions["goal"] == "备战工业机器人技能大赛"


def test_learn_from_question_swallows_errors(student, monkeypatch: pytest.MonkeyPatch):
    """后台任务失败只记日志，不向调用方抛异常。"""

    async def _boom(session, **kwargs):  # noqa: ANN001, ARG001
        raise RuntimeError("模拟 LLM 崩溃")

    monkeypatch.setattr("app.services.llm.gateway.generate", _boom)
    assert profile_agent.learn_from_question(student.id, "我零基础") is None


def test_get_profile_returns_none_when_absent(session: Session, student):
    assert profile_agent.get_profile(session, student.id) is None

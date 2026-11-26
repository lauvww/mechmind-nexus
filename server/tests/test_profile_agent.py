"""画像 Agent 测试：六维结构、JSON 校验降级、合并策略、消息落库。

LLM 用 monkeypatch 打桩，但校验、合并、写库、规则抽取全部跑真实代码。
"""

from __future__ import annotations

import pytest
from sqlmodel import Session, select

from app.models import LearningProfile, ProfileMessage
from app.services import gateway
from app.services.agents import profile as profile_agent
from app.services.gateway import DegradedResult, LLMResult
from app.services.validators import ValidationFailure, validate_profile


def _fake_llm(payload: str, *, degraded: bool = False, reason: str = "") -> object:
    """构造一个替换 gateway.generate 的函数。"""

    async def _generate(session, **kwargs):  # noqa: ANN001, ARG001
        if degraded:
            return DegradedResult(reason=reason or "测试降级")
        return LLMResult(text=payload, model="fake", prompt_tokens=10, completion_tokens=20)

    return _generate


GOOD_JSON = """{
  "knowledge_base": "已学过工程力学与机械制图",
  "cognitive_style": "视觉型，喜欢动画演示",
  "pace": "每天 2 小时，节奏稳定",
  "goal": "备战工业机器人技能大赛",
  "weaknesses": ["减速器选型", "闭环参数整定"],
  "interests": ["机器人", "视觉引导"],
  "confidence": {"knowledge_base": 0.9, "goal": 0.8, "weaknesses": 0.6, "interests": 0.7},
  "reply": "已记录，你的薄弱点在减速器选型与闭环整定。"
}"""


def test_rule_extract_returns_six_dimensions():
    """规则抽取必须输出六维结构，且置信度不超过 0.35。"""
    result = profile_agent.rule_extract(
        ["我是机电专业学生，想准备技能大赛，薄弱环节是液压传动，喜欢动画。"]
    )
    parsed = validate_profile(result)
    assert set(parsed.model_dump()) >= {
        "knowledge_base",
        "cognitive_style",
        "pace",
        "goal",
        "weaknesses",
        "interests",
    }
    assert all(value <= 0.35 for value in parsed.confidence.values())


def test_merge_dimensions_keeps_old_values():
    """新值为空时保留旧值，避免一次模糊回答抹掉已有信息。"""
    old = {"goal": "旧目标", "interests": ["机器人"], "weaknesses": ["A"]}
    new = {"goal": "", "interests": [], "weaknesses": [], "pace": "steady"}
    merged = profile_agent.merge_dimensions(old, new)
    assert merged["goal"] == "旧目标"
    assert merged["interests"] == ["机器人"]
    assert merged["weaknesses"] == ["A"]
    assert merged["pace"] == "steady"
    # 六维始终齐全
    assert all(dim in merged for dim in ("knowledge_base", "cognitive_style"))


def test_validate_profile_rejects_missing_confidence_dimensions():
    """缺置信度的维度会被补 0，而不是让结构校验失败。"""
    parsed = validate_profile({"goal": "考研"})
    assert parsed.confidence["goal"] == 0.0
    assert parsed.confidence["interests"] == 0.0


def test_validate_profile_clamps_confidence():
    """置信度被裁剪到 0~1。"""
    parsed = validate_profile({"confidence": {"goal": 3.5, "pace": -1}})
    assert parsed.confidence["goal"] == 1.0
    assert parsed.confidence["pace"] == 0.0


def test_run_profile_chat_with_llm(
    session: Session, student, monkeypatch: pytest.MonkeyPatch
):
    """LLM 正常返回时写入六维画像与两条消息。"""
    monkeypatch.setattr("app.services.gateway.generate", _fake_llm(GOOD_JSON))
    result = profile_agent.run_profile_chat(
        session, user_id=student.id, message="我学过工程力学，想准备机器人比赛"
    )
    assert result["degraded"] is False
    assert result["dimensions"]["goal"] == "备战工业机器人技能大赛"
    assert result["dimensions"]["weaknesses"] == ["减速器选型", "闭环参数整定"]

    stored = session.exec(
        select(LearningProfile).where(LearningProfile.user_id == student.id)
    ).first()
    assert stored is not None
    assert stored.confidence["goal"] == 0.8
    assert stored.updated_by_agent.startswith("agent:")

    messages = session.exec(
        select(ProfileMessage).where(ProfileMessage.user_id == student.id)
    ).all()
    assert len(messages) == 2
    assert {row.role for row in messages} == {"user", "assistant"}


def test_run_profile_chat_falls_back_to_rules(
    session: Session, student, monkeypatch: pytest.MonkeyPatch
):
    """无 LLM 时走规则抽取，degraded=True 且画像仍然落库。"""
    monkeypatch.setattr(
        "app.services.gateway.generate", _fake_llm("", degraded=True, reason="未配置供应商")
    )
    result = profile_agent.run_profile_chat(
        session, user_id=student.id, message="我零基础，想学机器人，喜欢看动画"
    )
    assert result["degraded"] is True
    assert result["dimensions"]["knowledge_base"] == "自述为零基础"
    assert result["dimensions"]["cognitive_style"] == "visual"

    stored = session.exec(
        select(LearningProfile).where(LearningProfile.user_id == student.id)
    ).first()
    assert stored is not None
    assert stored.updated_by_agent == "rule:fallback"
    assert all(value <= 0.35 for value in stored.confidence.values())


def test_run_profile_chat_retries_on_invalid_json_then_degrades(
    session: Session, student, monkeypatch: pytest.MonkeyPatch
):
    """两次都拿到非法 JSON 时，降级为规则抽取并记录 validation 事件。"""
    calls = {"n": 0}

    async def _bad_json(session, **kwargs):  # noqa: ANN001, ARG001
        calls["n"] += 1
        return LLMResult(text="这不是 JSON", model="fake")

    monkeypatch.setattr("app.services.gateway.generate", _bad_json)
    result = profile_agent.run_profile_chat(
        session, user_id=student.id, message="我想学机器人，薄弱环节是控制理论"
    )
    assert calls["n"] == 2, "应当重试一次"
    assert result["degraded"] is True
    assert any(event["type"] == "validation" for event in result["trace"])


def test_run_profile_chat_retry_succeeds(
    session: Session, student, monkeypatch: pytest.MonkeyPatch
):
    """第一次非法、第二次合法时，采用第二次结果且不降级。"""
    calls = {"n": 0}

    async def _flaky(session, **kwargs):  # noqa: ANN001, ARG001
        calls["n"] += 1
        if calls["n"] == 1:
            return LLMResult(text="{ 坏掉的 json", model="fake")
        return LLMResult(text=GOOD_JSON, model="fake")

    monkeypatch.setattr("app.services.gateway.generate", _flaky)
    result = profile_agent.run_profile_chat(
        session, user_id=student.id, message="我想学机器人"
    )
    assert calls["n"] == 2
    assert result["degraded"] is False
    assert result["dimensions"]["goal"] == "备战工业机器人技能大赛"


def test_run_profile_chat_ignores_assistant_text_in_rules(
    session: Session, student, monkeypatch: pytest.MonkeyPatch
):
    """规则抽取只看用户消息，不能把助手回复里的提示语当成薄弱点。"""
    # 先放一条助手历史消息，里面含"薄弱环节"字样
    session.add(
        ProfileMessage(
            user_id=student.id,
            role="assistant",
            content="补充说明学习目标与薄弱环节可以让推荐更准确。",
        )
    )
    session.commit()

    monkeypatch.setattr("app.services.gateway.generate", _fake_llm("", degraded=True))
    result = profile_agent.run_profile_chat(
        session, user_id=student.id, message="我只想了解机械臂的组成。"
    )
    weaknesses = result["dimensions"].get("weaknesses") or []
    assert "环节可以让推荐更准确" not in " ".join(weaknesses)


def test_extract_json_handles_fenced_output():
    """兼容 ```json 代码块与前后带解释文字的输出。"""
    from app.services.validators import extract_json

    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('好的，结果如下：{"a": 2} 以上。') == {"a": 2}


def test_extract_json_raises_on_garbage():
    from app.services.validators import extract_json

    with pytest.raises(ValidationFailure):
        extract_json("完全没有 JSON")

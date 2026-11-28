"""路径 Agent 测试：kp 合法性、时长范围、重复控制、规则规划与落库。"""

from __future__ import annotations

import pytest
from sqlmodel import Session, select

from app.models import LearningPath, LearningPathStep, MasteryRecord
from app.services.agents import path as path_agent
from app.services.llm.gateway import LLMResult
from app.services.agents.validators import ValidationFailure, validate_path


# ---------------------------------------------------------------------------
# 校验（纯函数）
# ---------------------------------------------------------------------------


def test_validate_path_rejects_unknown_kp():
    """引用不存在的知识点必须被拒绝。"""
    with pytest.raises(ValidationFailure) as exc:
        validate_path(
            {"steps": [{"kp_code": "9.9", "est_minutes": 30}, {"kp_code": "1.1", "est_minutes": 20}]},
            valid_kp_ids={1, 2},
            code_to_id={"1.1": 1, "1.2": 2},
        )
    assert "不存在" in exc.value.reason


def test_validate_path_rejects_bad_minutes():
    """est_minutes 必须落在 1~120。"""
    with pytest.raises(ValidationFailure):
        validate_path(
            {"steps": [{"kp_code": "1.1", "est_minutes": 0}, {"kp_code": "1.2", "est_minutes": 30}]},
            {1, 2},
            {"1.1": 1, "1.2": 2},
        )
    with pytest.raises(ValidationFailure):
        validate_path(
            {"steps": [{"kp_code": "1.1", "est_minutes": 500}, {"kp_code": "1.2", "est_minutes": 30}]},
            {1, 2},
            {"1.1": 1, "1.2": 2},
        )


def test_validate_path_rejects_single_step():
    with pytest.raises(ValidationFailure):
        validate_path({"steps": [{"kp_code": "1.1", "est_minutes": 30}]}, {1}, {"1.1": 1})


def test_validate_path_rejects_triple_repeat():
    """同一知识点最多两次（学习 + 复习）。"""
    with pytest.raises(ValidationFailure) as exc:
        validate_path(
            {
                "steps": [
                    {"kp_code": "1.1", "est_minutes": 10},
                    {"kp_code": "1.1", "est_minutes": 10},
                    {"kp_code": "1.1", "est_minutes": 10},
                ]
            },
            {1},
            {"1.1": 1},
        )
    assert "重复" in exc.value.reason


def test_validate_path_accepts_valid_plan():
    plan = validate_path(
        {
            "goal": "补基础",
            "rationale": "按掌握度",
            "steps": [
                {"kp_code": "1.1", "action": "learn", "est_minutes": 30},
                {"kp_code": "1.2", "action": "practice", "est_minutes": 45},
            ],
        },
        {1, 2},
        {"1.1": 1, "1.2": 2},
    )
    assert len(plan.steps) == 2
    assert plan.steps[0].kp_id == 1
    assert plan.goal == "补基础"


def test_validate_path_normalizes_unknown_action():
    """非法 action 归一为 learn，而不是整条路径失败。"""
    plan = validate_path(
        {"steps": [{"kp_code": "1.1", "action": "magic", "est_minutes": 20},
                   {"kp_code": "1.2", "action": "assess", "est_minutes": 20}]},
        {1, 2},
        {"1.1": 1, "1.2": 2},
    )
    assert plan.steps[0].action == "learn"


# ---------------------------------------------------------------------------
# Agent 流程
# ---------------------------------------------------------------------------


def test_rule_plan_prioritises_weak_points(session: Session, course, point, second_point, student):
    """掌握度低的点排前面，且动作是 practice/review。"""
    session.add(
        MasteryRecord(user_id=student.id, kp_id=second_point.id, mastery=0.2, attempts=1, last_score=0.2)
    )
    session.add(
        MasteryRecord(user_id=student.id, kp_id=point.id, mastery=0.75, attempts=2, last_score=0.8)
    )
    session.commit()

    points = path_agent.load_points(session, course.course_uuid)
    mastery = path_agent.load_mastery(session, student.id)
    plan = path_agent.build_rule_plan(points, mastery, None)
    assert path_agent.validate_path(plan, {p.id for p in points}, {p.code: p.id for p in points})
    first = plan["steps"][0]
    assert first["kp_id"] == second_point.id
    assert first["action"] in ("practice", "review")


def test_generate_path_degraded_writes_steps(
    session: Session, course, point, second_point, student, monkeypatch: pytest.MonkeyPatch
):
    """无 LLM 时生成规则路径并落库，步骤按 order_index 有序。"""
    result = path_agent.run_path_generation(
        session, user_id=student.id, course_uuid=course.course_uuid
    )
    assert result["degraded"] is True
    assert result["path_id"]
    steps = session.exec(
        select(LearningPathStep)
        .where(LearningPathStep.path_id == result["path_id"])
        .order_by(LearningPathStep.order_index.asc())
    ).all()
    assert len(steps) >= 2
    assert [row.order_index for row in steps] == list(range(1, len(steps) + 1))
    assert all(1 <= row.est_minutes <= 120 for row in steps)


def test_generate_path_archives_previous(
    session: Session, course, point, second_point, student
):
    """重新生成路径会归档旧路径，保证 /paths/current 唯一。"""
    first = path_agent.run_path_generation(
        session, user_id=student.id, course_uuid=course.course_uuid
    )
    second = path_agent.run_path_generation(
        session, user_id=student.id, course_uuid=course.course_uuid
    )
    assert first["path_id"] != second["path_id"]
    old = session.get(LearningPath, first["path_id"])
    assert old.status == "archived"
    active = session.exec(
        select(LearningPath).where(
            LearningPath.user_id == student.id, LearningPath.status == "active"
        )
    ).all()
    assert len(active) == 1


def test_generate_path_llm_plan_is_validated(
    session: Session, course, point, second_point, student, monkeypatch: pytest.MonkeyPatch
):
    """LLM 返回合法计划时按原计划落库，degraded=False。"""
    payload = (
        '{"goal":"掌握机械臂结构","rationale":"先学结构再练驱动",'
        '"steps":[{"kp_code":"1.1","action":"learn","est_minutes":40,"reason":"打基础"},'
        '{"kp_code":"2.1","action":"practice","est_minutes":50,"reason":"巩固驱动"}]}'
    )

    async def _fake(session, **kwargs):  # noqa: ANN001, ARG001
        return LLMResult(text=payload, model="fake")

    monkeypatch.setattr("app.services.llm.gateway.generate", _fake)
    result = path_agent.run_path_generation(
        session, user_id=student.id, course_uuid=course.course_uuid, goal="掌握结构"
    )
    assert result["degraded"] is False
    assert result["goal"] == "掌握机械臂结构"
    assert len(result["steps"]) == 2
    assert result["steps"][0]["est_minutes"] == 40


def test_generate_path_llm_hallucinated_kp_falls_back(
    session: Session, course, point, second_point, student, monkeypatch: pytest.MonkeyPatch
):
    """LLM 编造不存在的知识点 → 重试后仍非法 → 回退规则规划并标 degraded。"""
    bad = '{"goal":"x","rationale":"y","steps":[{"kp_code":"99.9","est_minutes":30},{"kp_code":"98.8","est_minutes":30}]}'
    calls = {"n": 0}

    async def _fake(session, **kwargs):  # noqa: ANN001, ARG001
        calls["n"] += 1
        return LLMResult(text=bad, model="fake")

    monkeypatch.setattr("app.services.llm.gateway.generate", _fake)
    result = path_agent.run_path_generation(
        session, user_id=student.id, course_uuid=course.course_uuid
    )
    assert calls["n"] == 2
    assert result["degraded"] is True
    valid_ids = {point.id, second_point.id}
    assert {step["kp_id"] for step in result["steps"]} <= valid_ids


def test_generate_path_without_points_fails(session: Session, course, student):
    """课程没有知识点时返回明确原因，不写空路径。"""
    result = path_agent.run_path_generation(
        session, user_id=student.id, course_uuid=course.course_uuid
    )
    assert result["path"] is None
    assert "知识点" in result["reason"]
    assert session.exec(select(LearningPath)).all() == []


def test_rule_plan_keeps_reason_and_skips_chapter_duplicates(
    session: Session, course, point, second_point, student
):
    """章级知识点有子节时不再重复成步骤，且每步都带 reason。"""
    points = path_agent.load_points(session, course.course_uuid)
    mastery = path_agent.load_mastery(session, student.id)
    plan = path_agent.build_rule_plan(points, mastery, None)
    assert all(step.get("reason") for step in plan["steps"])
    codes = [step["kp_code"] for step in plan["steps"]]
    assert len(codes) == len(set(codes))

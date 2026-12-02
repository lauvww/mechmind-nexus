"""资源 Agent 测试：五类资源结构校验、降级模板、无依据拒答、落库与题库写入。

LLM 打桩，校验/检索/写库全部真实执行。
"""

from __future__ import annotations

import pytest
from sqlmodel import Session, select

from app.models import LearningResource, QuizItem
from app.services.agents import resource as resource_agent
from app.services.llm.gateway import LLMResult
from app.services.agents.validators import ValidationFailure, validate_resource


# ---------------------------------------------------------------------------
# 结构校验（纯函数，无需数据库）
# ---------------------------------------------------------------------------


def test_validate_quiz_requires_three_questions():
    """少于 3 题的测验必须被拒绝。"""
    payload = {
        "title": "小测",
        "questions": [
            {"stem": "题1", "options": ["A", "B"], "answer": "A", "explanation": "因为A"},
            {"stem": "题2", "options": ["A", "B"], "answer": "B", "explanation": "因为B"},
        ],
    }
    with pytest.raises(ValidationFailure) as exc:
        validate_resource("quiz", payload)
    assert "3 题" in exc.value.reason


def test_validate_quiz_requires_answer_and_explanation():
    """每题必须有答案与解析。"""
    payload = {
        "questions": [
            {"stem": "题1", "options": ["A", "B"], "answer": "A", "explanation": ""},
            {"stem": "题2", "options": ["A", "B"], "answer": "A", "explanation": "x"},
            {"stem": "题3", "options": ["A", "B"], "answer": "A", "explanation": "y"},
        ]
    }
    with pytest.raises(ValidationFailure) as exc:
        validate_resource("quiz", payload)
    assert "解析" in exc.value.reason


def test_validate_mindmap_requires_tree_with_children():
    """思维导图必须是带 children 的树。"""
    assert validate_resource(
        "mindmap", {"title": "根", "children": [{"title": "子", "children": []}]}
    )
    with pytest.raises(ValidationFailure):
        validate_resource("mindmap", {"title": "根", "children": []})
    with pytest.raises(ValidationFailure):
        validate_resource("mindmap", {"children": [{"title": "子"}]})


def test_validate_doc_requires_sections():
    """文档必须有非空 sections。"""
    assert validate_resource("doc", {"title": "t", "sections": [{"heading": "h", "body": "b"}]})
    with pytest.raises(ValidationFailure):
        validate_resource("doc", {"title": "t", "sections": []})


def test_validate_reading_requires_two_items():
    """阅读清单至少 2 条，且要有推荐理由/来源。"""
    ok = {
        "title": "t",
        "items": [
            {"title": "a", "why": "理由", "source": "知识库"},
            {"title": "b", "why": "理由", "source": "知识库"},
        ],
    }
    assert validate_resource("reading", ok)
    with pytest.raises(ValidationFailure):
        validate_resource("reading", {"title": "t", "items": [ok["items"][0]]})


def test_validate_animation_requires_scenes():
    """动画脚本至少 2 个场景。"""
    ok = {
        "title": "t",
        "scenes": [{"description": "a"}, {"description": "b"}],
    }
    assert validate_resource("animation", ok)
    with pytest.raises(ValidationFailure):
        validate_resource("animation", {"title": "t", "scenes": [{"description": "a"}]})


def test_validate_unknown_type_rejected():
    with pytest.raises(ValidationFailure):
        validate_resource("video", {"title": "t"})


# ---------------------------------------------------------------------------
# Agent 流程
# ---------------------------------------------------------------------------


def test_degraded_generation_uses_corpus_text(session: Session, corpus: dict, teacher):
    """无 LLM 时，quiz 内容必须来自知识库原文并带 notice 与 citations。"""
    result = resource_agent.run_resource_generation(
        session,
        user_id=teacher.id,
        course_uuid=corpus["course"].course_uuid,
        kp_id=corpus["point"].id,
        resource_type="quiz",
    )
    assert result["degraded"] is True
    assert result["resource"]["status"] == "draft"
    assert len(result["citations"]) >= 1
    content = result["resource"]["content"]
    assert content["notice"] == resource_agent.DEGRADED_NOTICE
    assert len(content["questions"]) >= 3
    # 答案必须是原文片段，而不是凭空生成
    corpus_text = "".join(doc.content for doc in corpus["documents"])
    assert any(question["answer"][:15] in corpus_text for question in content["questions"])


def test_degraded_generation_writes_quiz_items(session: Session, corpus: dict, teacher):
    """降级生成的 quiz 也要写入题库，供后续批改。"""
    result = resource_agent.run_resource_generation(
        session,
        user_id=teacher.id,
        course_uuid=corpus["course"].course_uuid,
        kp_id=corpus["point"].id,
        resource_type="quiz",
    )
    resource_id = result["resource"]["id"]
    items = session.exec(select(QuizItem).where(QuizItem.resource_id == resource_id)).all()
    assert len(items) >= 3
    assert all(item.answer for item in items)
    assert all(item.explanation for item in items)


def test_all_five_resource_types_generate(session: Session, corpus: dict, teacher):
    """五类资源都能在降级模式下生成并落库。"""
    produced = []
    for resource_type in ("doc", "mindmap", "quiz", "reading", "animation"):
        result = resource_agent.run_resource_generation(
            session,
            user_id=teacher.id,
            course_uuid=corpus["course"].course_uuid,
            kp_id=corpus["point"].id,
            resource_type=resource_type,
        )
        assert result["degraded"] is True, resource_type
        assert result["resource"]["citations"], resource_type
        produced.append(result["resource"]["id"])
    rows = session.exec(select(LearningResource).where(LearningResource.id.in_(produced))).all()
    assert len(rows) == 5


def test_generation_refuses_without_evidence(session: Session, course, point, teacher):
    """知识库为空时必须拒绝生成，不落库、不调用 LLM。"""
    result = resource_agent.run_resource_generation(
        session,
        user_id=teacher.id,
        course_uuid=course.course_uuid,
        kp_id=point.id,
        resource_type="doc",
    )
    assert result["refused"] is True
    assert result["reason"]
    assert session.exec(select(LearningResource)).all() == []


def test_generation_rejects_unknown_kp(session: Session, corpus: dict, teacher):
    """知识点不属于课程时抛 ValueError（路由层会转 422）。"""
    with pytest.raises(ValueError):
        resource_agent.run_resource_generation(
            session,
            user_id=teacher.id,
            course_uuid=corpus["course"].course_uuid,
            kp_id=999999,
            resource_type="doc",
        )


def test_llm_output_is_validated_and_saved(
    session: Session, corpus: dict, teacher, monkeypatch: pytest.MonkeyPatch
):
    """LLM 返回合法 quiz 时按原内容落库，status 仍为 draft（待审核）。"""
    payload = """{"title":"机械臂组成测验","instructions":"选择正确项","questions":[
      {"stem":"机械臂末端执行器的作用？","question_type":"single_choice","options":["抓取工件","提供动力"],"answer":"A","explanation":"用于抓取或操作工件。"},
      {"stem":"基座是否是组成部分？","question_type":"true_false","options":[],"answer":"true","explanation":"基座提供支撑。"},
      {"stem":"简述关节驱动方式","question_type":"short_answer","options":[],"answer":"伺服电机加减速器","explanation":"见资料。","rubric":["伺服电机","减速器"]}
    ]}"""

    async def _fake(session, **kwargs):  # noqa: ANN001, ARG001
        return LLMResult(text=payload, model="fake", prompt_tokens=100, completion_tokens=200)

    monkeypatch.setattr("app.services.llm.gateway.generate", _fake)
    result = resource_agent.run_resource_generation(
        session,
        user_id=teacher.id,
        course_uuid=corpus["course"].course_uuid,
        kp_id=corpus["point"].id,
        resource_type="quiz",
    )
    assert result["degraded"] is False
    assert result["resource"]["status"] == "draft"
    assert result["resource"]["title"] == "机械臂组成测验"
    assert len(result["resource"]["content"]["questions"]) == 3


def test_invalid_llm_output_is_retried_then_marked_draft(
    session: Session, corpus: dict, teacher, monkeypatch: pytest.MonkeyPatch
):
    """两次都返回不合规结构时，资源以 draft + validation_error 落库。"""
    calls = {"n": 0}

    async def _bad(session, **kwargs):  # noqa: ANN001, ARG001
        calls["n"] += 1
        return LLMResult(text='{"title":"t","questions":[]}', model="fake")

    monkeypatch.setattr("app.services.llm.gateway.generate", _bad)
    result = resource_agent.run_resource_generation(
        session,
        user_id=teacher.id,
        course_uuid=corpus["course"].course_uuid,
        kp_id=corpus["point"].id,
        resource_type="quiz",
    )
    assert calls["n"] == 2, "结构不合格应重试一次"
    assert result["resource"]["status"] == "draft"
    assert result["resource"]["validation_error"]
    assert "3 题" in result["resource"]["validation_error"]


def test_retry_with_valid_output_succeeds(
    session: Session, corpus: dict, teacher, monkeypatch: pytest.MonkeyPatch
):
    """第一次不合格、第二次合格时采用第二次结果，不写 validation_error。"""
    calls = {"n": 0}
    good = """{"title":"重试成功","sections":[{"heading":"一","body":"机械臂由基座、连杆、关节与末端执行器组成。"}]}"""

    async def _flaky(session, **kwargs):  # noqa: ANN001, ARG001
        calls["n"] += 1
        return LLMResult(text='{"title":"坏了"}' if calls["n"] == 1 else good, model="fake")

    monkeypatch.setattr("app.services.llm.gateway.generate", _flaky)
    result = resource_agent.run_resource_generation(
        session,
        user_id=teacher.id,
        course_uuid=corpus["course"].course_uuid,
        kp_id=corpus["point"].id,
        resource_type="doc",
    )
    assert calls["n"] == 2
    assert result["resource"]["validation_error"] is None
    assert result["resource"]["title"] == "重试成功"


def test_trace_contains_required_events(session: Session, corpus: dict, teacher):
    """trace 必须包含 agent_start / retrieval / llm_call / validation / agent_end 或 degraded。"""
    result = resource_agent.run_resource_generation(
        session,
        user_id=teacher.id,
        course_uuid=corpus["course"].course_uuid,
        kp_id=corpus["point"].id,
        resource_type="mindmap",
    )
    kinds = [event["type"] for event in result["trace"]]
    assert kinds[0] == "agent_start"
    assert "retrieval" in kinds
    assert "llm_call" in kinds
    assert "degraded" in kinds
    assert kinds[-1] == "agent_end"
    assert all("elapsed_ms" in event and "summary" in event for event in result["trace"])

def test_degraded_titles_are_meaningful():
    """降级模板的小标题不能是纯序号 / OCR 残片。

    实测踩到的真实缺陷：分块开头是 `.`、`3.`、`@ #` 或半句被切断的公式时，
    不能把首句直接当标题，否则测验题干会出现「请说明「.」的主要内容」、
    导图节点是一串乱码。``meaningful_title`` 要求至少 6 个汉字，否则回退到
    知识点标题。
    """
    from app.services.agents.resource import meaningful_title

    assert meaningful_title(".", "齿轮传动的失效形式") == "齿轮传动的失效形式"
    assert meaningful_title("3.", "齿轮传动的失效形式") == "齿轮传动的失效形式"
    assert meaningful_title("@ # $", "齿轮传动") == "齿轮传动"
    assert meaningful_title("", "轴承寿命") == "轴承寿命"
    # 正常文本原样保留
    assert meaningful_title("齿轮传动的失效主要是轮齿的失效。", "x").startswith("齿轮传动的失效")

"""批改与掌握度测试：客观题判定、主观题降级评分、EMA 更新、薄弱点。"""

from __future__ import annotations

import pytest
from sqlmodel import Session, select

from app.models import QuizAttempt, QuizItem, MasteryRecord
from app.services.agents import assess as assess_agent
from app.services.llm.gateway import LLMResult


def _make_quiz(session: Session, corpus: dict, teacher) -> dict:
    """用真实 Agent 生成一份测验（降级模式，题目来自知识库原文）。"""
    from app.services.agents import resource as resource_agent

    result = resource_agent.run_resource_generation(
        session,
        user_id=teacher.id,
        course_uuid=corpus["course"].course_uuid,
        kp_id=corpus["point"].id,
        resource_type="quiz",
    )
    items = session.exec(
        select(QuizItem).where(QuizItem.resource_id == result["resource"]["id"])
    ).all()
    return {"resource": result["resource"], "items": list(items)}


# ---------------------------------------------------------------------------
# 客观题判定（纯函数）
# ---------------------------------------------------------------------------


def test_true_false_accepts_synonyms_and_rejects_garbage():
    """判断题认「对/正确/是」与「错/否/错误」，其它输入判错并给出可读反馈。"""
    item = QuizItem(question_type="true_false", stem="齿轮传动能改变转速", options=[], answer="对")
    for truthy in ("对", "正确", "是", "true", "T"):
        correct, _ = assess_agent.grade_objective(item, truthy)
        assert correct is True, truthy
    for falsy in ("错", "否", "错误", "false"):
        correct, feedback = assess_agent.grade_objective(item, falsy)
        assert correct is False
        assert "正确答案" in feedback
    correct, feedback = assess_agent.grade_objective(item, "也许")
    assert correct is False
    assert "不是有效判断值" in feedback


def test_single_choice_accepts_letter_and_text(session: Session, corpus: dict, teacher):
    item = QuizItem(
        question_type="single_choice",
        stem="末端执行器作用",
        options=["抓取工件", "提供动力"],
        answer="A",
    )
    correct, _ = assess_agent.grade_objective(item, "A")
    assert correct is True
    correct, _ = assess_agent.grade_objective(item, "抓取工件")
    assert correct is True
    correct, _ = assess_agent.grade_objective(item, "B")
    assert correct is False



def test_multi_choice_requires_exact_set():
    item = QuizItem(
        question_type="multi_choice",
        stem="哪些属于机械臂组成",
        options=["基座", "连杆", "操作系统"],
        answer="A,B",
    )
    assert assess_agent.grade_objective(item, "基座,连杆")[0] is True
    assert assess_agent.grade_objective(item, "A,B")[0] is True
    assert assess_agent.grade_objective(item, "A")[0] is False
    assert assess_agent.grade_objective(item, "A,B,C")[0] is False


def test_keyword_overlap_scores_by_rubric():
    item = QuizItem(
        question_type="short_answer",
        stem="关节驱动",
        answer="伺服电机配合减速器",
        rubric=["伺服电机", "减速器", "编码器"],
    )
    high = assess_agent.keyword_overlap("伺服电机加减速器驱动，编码器反馈", item)
    low = assess_agent.keyword_overlap("不知道", item)
    assert high > low
    assert 0 <= low <= 1 and 0 <= high <= 1


def test_apply_mastery_score_uses_ema(session, student, point):
    """首次取本次分数；之后按 α=0.4 滑动。"""
    first = assess_agent.apply_mastery_score(
        session, user_id=int(student.id), kp_id=int(point.id), score=0.5
    )
    session.commit()
    assert first["after"] == 0.5
    assert first["attempts"] == 1

    second = assess_agent.apply_mastery_score(
        session, user_id=int(student.id), kp_id=int(point.id), score=1.0
    )
    session.commit()
    assert second["before"] == 0.5
    assert second["after"] == round((1 - 0.4) * 0.5 + 0.4 * 1.0, 4)
    assert second["attempts"] == 2
    assert second["last_score"] == 1.0


def test_apply_mastery_score_clamps_range(session, student, point):
    result = assess_agent.apply_mastery_score(
        session, user_id=int(student.id), kp_id=int(point.id), score=5.0
    )
    assert result["after"] == 1.0


# ---------------------------------------------------------------------------
# 批改流程
# ---------------------------------------------------------------------------


def test_assessment_updates_mastery_and_returns_weak_points(
    session: Session, corpus: dict, teacher, student
):
    """提交作答 → 批改 → 掌握度落库 → 薄弱点返回。"""
    quiz = _make_quiz(session, corpus, teacher)
    items = quiz["items"]
    answers = [
        {"quiz_item_id": items[0].id, "answer": items[0].answer},
        {"quiz_item_id": items[1].id, "answer": "完全错误的答案"},
        {"quiz_item_id": items[2].id, "answer": "随便写点"},
    ]
    result = assess_agent.run_assessment(
        session,
        user_id=student.id,
        course_uuid=corpus["course"].course_uuid,
        resource_id=quiz["resource"]["id"],
        answers=answers,
    )
    assert result["attempt_id"]
    assert 0.0 <= result["score"] <= 1.0
    assert len(result["details"]) == 3
    # 逐题结果带解析与反馈
    assert all(detail.get("explanation") for detail in result["details"])
    assert all("feedback" in detail for detail in result["details"])

    attempt = session.get(QuizAttempt, result["attempt_id"])
    assert attempt is not None
    assert attempt.user_id == student.id
    assert len(attempt.details) == 3

    mastery = session.exec(
        select(MasteryRecord).where(MasteryRecord.user_id == student.id)
    ).all()
    assert mastery, "掌握度必须落库"
    assert all(0.0 <= row.mastery <= 1.0 for row in mastery)


def test_second_attempt_moves_mastery_toward_score(
    session: Session, corpus: dict, teacher, student
):
    """第二次全对后掌握度上升，attempts 累加。"""
    quiz = _make_quiz(session, corpus, teacher)
    items = quiz["items"]

    assess_agent.run_assessment(
        session,
        user_id=student.id,
        course_uuid=corpus["course"].course_uuid,
        resource_id=quiz["resource"]["id"],
        answers=[{"quiz_item_id": item.id, "answer": "错误"} for item in items],
    )
    before = session.exec(
        select(MasteryRecord).where(MasteryRecord.user_id == student.id)
    ).first()
    before_value = before.mastery

    result = assess_agent.run_assessment(
        session,
        user_id=student.id,
        course_uuid=corpus["course"].course_uuid,
        resource_id=quiz["resource"]["id"],
        answers=[{"quiz_item_id": item.id, "answer": item.answer} for item in items],
    )
    after = session.exec(
        select(MasteryRecord).where(MasteryRecord.user_id == student.id)
    ).first()
    assert after.mastery >= before_value
    assert after.attempts == 2
    assert result["mastery"][0]["after"] >= result["mastery"][0]["before"]


def test_subjective_grading_falls_back_to_keywords(
    session: Session, corpus: dict, teacher, student, monkeypatch: pytest.MonkeyPatch
):
    """无 LLM 时主观题按关键词覆盖率评分，标 degraded。"""
    from app.services.llm.gateway import DegradedResult

    content = {
        "title": "简答题",
        "questions": [
            {
                "stem": "第一个问题？",
                "question_type": "short_answer",
                "options": [],
                "answer": "伺服电机配合减速器",
                "explanation": "要点见资料",
                "rubric": ["伺服电机", "减速器"],
            },
            {
                "stem": "第二个问题？",
                "question_type": "short_answer",
                "options": [],
                "answer": "编码器反馈",
                "explanation": "要点见资料",
                "rubric": ["编码器"],
            },
        ],
    }
    from app.models import LearningResource

    resource = LearningResource(
        course_uuid=corpus["course"].course_uuid,
        kp_id=corpus["point"].id,
        owner_user_id=teacher.id,
        resource_type="quiz",
        title="简答题",
        content=content,
        citations=[{"index": 1, "chunk_id": 1, "document_id": 1, "kp_id": 1, "title": "t", "excerpt": "x"}],
        status="approved",
    )
    session.add(resource)
    session.commit()
    session.refresh(resource)
    items = []
    for question in content["questions"]:
        item = QuizItem(
            resource_id=resource.id,
            kp_id=corpus["point"].id,
            question_type="short_answer",
            stem=question["stem"],
            answer=question["answer"],
            explanation=question["explanation"],
            rubric=question["rubric"],
        )
        session.add(item)
        items.append(item)
    session.commit()
    for item in items:
        session.refresh(item)

    async def _fake(session, **kwargs):  # noqa: ANN001, ARG001
        return DegradedResult(reason="未配置")

    monkeypatch.setattr("app.services.llm.gateway.generate", _fake)
    result = assess_agent.run_assessment(
        session,
        user_id=student.id,
        course_uuid=corpus["course"].course_uuid,
        resource_id=resource.id,
        answers=[
            {"quiz_item_id": items[0].id, "answer": "伺服电机加减速器"},
            {"quiz_item_id": items[1].id, "answer": "不知道"},
        ],
    )
    assert result["degraded"] is True
    assert result["details"][0]["score"] > result["details"][1]["score"]
    assert "关键词覆盖率" in result["details"][0]["feedback"]


def test_subjective_grading_uses_llm_when_available(
    session: Session, corpus: dict, teacher, student, monkeypatch: pytest.MonkeyPatch
):
    """LLM 可用时采用其评分（0.8），而不是关键词估算。"""
    from app.models import LearningResource

    resource = LearningResource(
        course_uuid=corpus["course"].course_uuid,
        kp_id=corpus["point"].id,
        owner_user_id=teacher.id,
        resource_type="quiz",
        title="简答",
        content={"title": "简答", "questions": []},
        citations=[{"index": 1, "chunk_id": 1, "document_id": 1, "kp_id": 1, "title": "t", "excerpt": "x"}],
        status="approved",
    )
    session.add(resource)
    session.commit()
    session.refresh(resource)
    item = QuizItem(
        resource_id=resource.id,
        kp_id=corpus["point"].id,
        question_type="short_answer",
        stem="关节驱动方式",
        answer="伺服电机加减速器",
        explanation="见资料",
        rubric=["伺服电机", "减速器"],
    )
    session.add(item)
    session.commit()
    session.refresh(item)

    async def _fake(session, **kwargs):  # noqa: ANN001, ARG001
        return LLMResult(
            text='{"score_ratio": 0.8, "matched_points": ["伺服电机"], "missing_points": ["减速器"], "feedback": "基本正确"}',
            model="fake",
        )

    monkeypatch.setattr("app.services.llm.gateway.generate", _fake)
    result = assess_agent.run_assessment(
        session,
        user_id=student.id,
        course_uuid=corpus["course"].course_uuid,
        resource_id=resource.id,
        answers=[{"quiz_item_id": item.id, "answer": "伺服电机驱动"}],
    )
    assert result["degraded"] is False
    assert result["details"][0]["score"] == 0.8
    assert "基本正确" in result["details"][0]["feedback"]


def test_unknown_quiz_item_is_reported(session: Session, corpus: dict, teacher, student):
    """提交不存在的题目 id 时，该题被判错并说明，其余题正常批改。"""
    quiz = _make_quiz(session, corpus, teacher)
    items = quiz["items"]
    result = assess_agent.run_assessment(
        session,
        user_id=student.id,
        course_uuid=corpus["course"].course_uuid,
        resource_id=quiz["resource"]["id"],
        answers=[
            {"quiz_item_id": 999999, "answer": "x"},
            {"quiz_item_id": items[0].id, "answer": items[0].answer},
        ],
    )
    assert result["details"][0]["correct"] is False
    assert "不存在" in result["details"][0]["feedback"]


def test_list_mastery_marks_weak(session: Session, corpus: dict, teacher, student):
    """掌握度低于阈值标 weak=True。"""
    session.add(
        MasteryRecord(
            user_id=student.id,
            kp_id=corpus["point"].id,
            mastery=0.2,
            attempts=3,
            last_score=0.1,
        )
    )
    session.commit()
    rows = assess_agent.list_mastery(session, user_id=student.id)
    assert len(rows) == 1
    assert rows[0]["weak"] is True
    assert rows[0]["kp_title"] == corpus["point"].title

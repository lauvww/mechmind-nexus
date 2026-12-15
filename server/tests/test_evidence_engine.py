"""Evidence Engine 测试：确定性证据管理 + 可选 LLM 语义评估 + 六状态 + 失败降级。

LLM 全部使用 mock（不调用真实远程模型），基础检索使用真实本地 Granite/Cross-Encoder。
"""

from __future__ import annotations

import json

import pytest
from sqlmodel import Session

from app.services.knowledge import evidence, retrieval, scope
from app.services.llm.gateway import DegradedResult, LLMResult
from tests.conftest import add_document


def _mock_llm(monkeypatch: pytest.MonkeyPatch, payload: dict | str):
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)

    async def fake_generate(session, **kwargs):  # noqa: ANN001, ARG001
        return LLMResult(text=text, model="mock-evidence")

    monkeypatch.setattr("app.services.llm.gateway.generate", fake_generate)


def _response(session: Session, corpus: dict, question: str | None = None):
    return retrieval.retrieve(
        session,
        scope.for_course(corpus["course"].course_uuid),
        question or "机械臂由哪些部分组成，关节如何驱动？",
        top_k=5,
    )


def test_no_candidates_is_insufficient_deterministic(session: Session, course):
    response = retrieval.retrieve(session, scope.for_course(course.course_uuid), "机械臂由哪些部分组成")
    report = evidence.evaluate_evidence(session, "机械臂由哪些部分组成", response)
    assert report.status == "INSUFFICIENT"
    assert report.evidence == []
    assert report.citations == []
    assert report.llm_used is False
    assert report.usable is False


def test_llm_unavailable_returns_uncertain_not_sufficient(
    session: Session, corpus: dict, monkeypatch: pytest.MonkeyPatch
):
    async def unavailable(session, **kwargs):  # noqa: ANN001, ARG001
        return DegradedResult("no provider")

    monkeypatch.setattr("app.services.llm.gateway.generate", unavailable)
    response = _response(session, corpus)
    assert response.candidates
    report = evidence.evaluate_evidence(
        session, "机械臂由哪些部分组成，关节如何驱动？", response, use_llm=True
    )
    assert report.status == "UNCERTAIN"
    assert report.llm_used is False
    assert report.llm_degraded is True
    assert report.claims == []
    assert report.evidence and report.citations
    assert all(citation["evidence_id"] for citation in report.citations)


def test_llm_disabled_and_timeout_return_uncertain(
    session: Session, corpus: dict, monkeypatch: pytest.MonkeyPatch
):
    response = _response(session, corpus)
    disabled = evidence.evaluate_evidence(
        session, "机械臂由哪些部分组成", response, use_llm=False
    )
    assert disabled.status == "UNCERTAIN"
    assert disabled.degraded_reason == "evidence_llm_disabled"

    monkeypatch.setattr(
        evidence, "_call_llm", lambda *args, **kwargs: (None, "evidence_llm_timeout")
    )
    timed_out = evidence.evaluate_evidence(
        session, "机械臂由哪些部分组成", response, use_llm=True
    )
    assert timed_out.status == "UNCERTAIN"
    assert timed_out.llm_degraded is True
    assert timed_out.degraded_reason == "evidence_llm_timeout"


def test_llm_invalid_output_falls_back_to_uncertain(
    session: Session, corpus: dict, monkeypatch: pytest.MonkeyPatch
):
    response = _response(session, corpus)
    for bad in ("not json at all", {"status": "MADE_UP"}, {"status": "SUFFICIENT", "claims": "x"}):
        _mock_llm(monkeypatch, bad)
        report = evidence.evaluate_evidence(
            session, "机械臂由哪些部分组成", response, use_llm=True
        )
        assert report.status == "UNCERTAIN", bad
        assert report.llm_used is False
        assert report.llm_degraded is True


def _payload(status: str, **extra) -> dict:
    base = {
        "status": status,
        "requirements": ["机械臂组成", "关节驱动"],
        "claims": [
            {
                "claim_id": "C1",
                "claim": "机械臂由基座、连杆、关节与末端执行器组成",
                "support_status": "SUPPORTED",
                "evidence_ids": ["E1"],
                "rationale": "证据 E1 明确列出四部分",
                "conditions": ["机械臂结构"],
            }
        ],
        "conflicts": [],
        "unsupported_aspects": [],
        "input_missing": [],
        "reason": "依据候选证据判断",
    }
    base.update(extra)
    return base


@pytest.mark.parametrize(
    "status,payload",
    [
        ("SUFFICIENT", _payload("SUFFICIENT")),
        (
            "PARTIAL",
            _payload(
                "PARTIAL",
                claims=[
                    {
                        "claim_id": "C1",
                        "claim": "机械臂由基座、连杆、关节与末端执行器组成",
                        "support_status": "SUPPORTED",
                        "evidence_ids": ["E1"],
                        "rationale": "证据 E1 支持组成",
                        "conditions": [],
                    }
                ],
                unsupported_aspects=["关节驱动参数整定方法"],
            ),
        ),
        (
            "INSUFFICIENT",
            _payload(
                "INSUFFICIENT",
                claims=[
                    {
                        "claim_id": "C1",
                        "claim": "资料未覆盖该问题",
                        "support_status": "UNSUPPORTED",
                        "evidence_ids": [],
                        "rationale": "候选证据没有相关内容",
                        "conditions": [],
                    }
                ],
            ),
        ),
        (
            "CONFLICT",
            _payload(
                "CONFLICT",
                conflicts=[
                    {"evidence_ids": ["E1", "E2"], "description": "两条证据对同一结论表述冲突"}
                ],
            ),
        ),
        (
            "INPUT_INSUFFICIENT",
            _payload("INPUT_INSUFFICIENT", input_missing=["需要先给出负载与转速"]),
        ),
        ("UNCERTAIN", _payload("UNCERTAIN")),
    ],
)
def test_six_evidence_states_with_mock_llm(
    session: Session, corpus: dict, monkeypatch: pytest.MonkeyPatch, status: str, payload: dict
):
    response = _response(session, corpus)
    assert len(response.candidates) >= 2 or status != "CONFLICT"
    # 如果冲突样例需要两条证据但检索只返回 1 条，补入第二条候选再评估
    if status == "CONFLICT" and len(response.candidates) < 2:
        add_document(
            session,
            corpus["course"],
            title="关节驱动说明2",
            text="关节驱动采用伺服电机与谐波减速器，编码器反馈角度。",
        )
        response = _response(session, corpus)
    assert len(response.candidates) >= 2
    _mock_llm(monkeypatch, payload)
    report = evidence.evaluate_evidence(
        session, "机械臂由哪些部分组成，关节如何驱动？", response, use_llm=True
    )
    assert report.status == status
    assert report.llm_used is True
    assert report.claims
    assert report.requirements
    for claim in report.claims:
        if claim["support_status"] in ("SUPPORTED", "PARTIAL"):
            assert claim["evidence_ids"]
        for eid in claim["evidence_ids"]:
            assert eid in report.evidence_ids
            assert eid in {c["evidence_id"] for c in report.citations}
    # 序列化保持所有字段
    data = report.to_dict()
    assert data["status"] == status
    assert "claims" in data and "evidence" in data and "citations" in data


def test_fabricated_evidence_ids_are_rejected(
    session: Session, corpus: dict, monkeypatch: pytest.MonkeyPatch
):
    response = _response(session, corpus)
    payload = _payload(
        "SUFFICIENT",
        claims=[
            {
                "claim_id": "C1",
                "claim": "编造结论",
                "support_status": "SUPPORTED",
                "evidence_ids": ["E1", "E999"],
                "rationale": "引用不存在的证据",
                "conditions": [],
            }
        ],
        conflicts=[{"evidence_ids": ["E404"], "description": "虚构冲突"}],
    )
    _mock_llm(monkeypatch, payload)
    report = evidence.evaluate_evidence(
        session, "机械臂由哪些部分组成", response, use_llm=True
    )
    assert report.validation_errors
    assert any("E999" in error for error in report.validation_errors)
    assert all("E999" not in c["evidence_ids"] for c in report.claims)
    assert all("E404" not in c["evidence_ids"] for c in report.conflicts)
    assert evidence.validate_evidence_ids(report, set(report.evidence_ids)) == []
    # 去掉非法引用后仍保留合法 E1；状态不能因非法引用被当作充分依据
    assert report.claims[0]["evidence_ids"] == ["E1"]


def test_sufficient_with_only_invalid_evidence_is_downgraded(
    session: Session, corpus: dict, monkeypatch: pytest.MonkeyPatch
):
    response = _response(session, corpus)
    payload = _payload(
        "SUFFICIENT",
        claims=[
            {
                "claim_id": "C1",
                "claim": "无证据结论",
                "support_status": "SUPPORTED",
                "evidence_ids": ["E999"],
                "rationale": "编造",
                "conditions": [],
            }
        ],
    )
    _mock_llm(monkeypatch, payload)
    report = evidence.evaluate_evidence(
        session, "机械臂由哪些部分组成", response, use_llm=True
    )
    assert report.claims[0]["support_status"] == "UNKNOWN"
    assert report.claims[0]["evidence_ids"] == []
    assert report.status in ("PARTIAL", "UNCERTAIN")
    assert report.status != "SUFFICIENT"


def test_status_consistency_guards(session: Session, corpus: dict, monkeypatch: pytest.MonkeyPatch):
    response = _response(session, corpus)
    # SUFFICIENT 但 claim 只有 PARTIAL → 降为 PARTIAL
    payload = _payload(
        "SUFFICIENT",
        claims=[
            {
                "claim_id": "C1",
                "claim": "部分支持",
                "support_status": "PARTIAL",
                "evidence_ids": ["E1"],
                "rationale": "只支持部分",
                "conditions": [],
            }
        ],
    )
    _mock_llm(monkeypatch, payload)
    report = evidence.evaluate_evidence(session, "机械臂组成", response, use_llm=True)
    assert report.status == "PARTIAL"
    assert report.validation_errors

    # SUFFICIENT 但无 claim → UNCERTAIN
    payload = _payload("SUFFICIENT", claims=[])
    _mock_llm(monkeypatch, payload)
    report = evidence.evaluate_evidence(session, "机械臂组成", response, use_llm=True)
    assert report.status == "UNCERTAIN"

    # 有 input_missing 却声称 SUFFICIENT → INPUT_INSUFFICIENT
    payload = _payload("SUFFICIENT", input_missing=["缺少负载参数"])
    _mock_llm(monkeypatch, payload)
    report = evidence.evaluate_evidence(session, "机械臂组成", response, use_llm=True)
    assert report.status == "INPUT_INSUFFICIENT"


def test_ownership_verification_rejects_out_of_scope_candidate(
    session: Session, corpus: dict, other_course
):
    other_chunk = add_document(
        session,
        other_course,
        title="他课内容",
        text="液压泵选型需要确定压力与流量。",
    )
    candidate = retrieval.Candidate(
        chunk_id=int(other_chunk.id),
        kp_ids=(),
        kp_id=None,
        title=other_chunk.title,
        text=other_chunk.content,
        score=0.9,
        content_type=other_chunk.content_type,
    )
    response = retrieval.RetrievalResponse(
        query="液压泵",
        scope=scope.for_course(corpus["course"].course_uuid),
        candidates=[candidate],
    )
    report = evidence.evaluate_evidence(session, "液压泵", response, use_llm=False)
    assert report.status == "INSUFFICIENT"
    assert report.evidence == []
    assert any("不属于当前检索范围" in err for err in report.validation_errors)


def test_evidence_pack_dedup_and_parent_context(session: Session, corpus: dict):
    response = _response(session, corpus)
    items, errors = evidence.build_evidence_pack(session, response)
    assert not errors
    assert len(items) == len({item.chunk_id for item in items})
    assert [item.evidence_id for item in items] == [f"E{i}" for i in range(1, len(items) + 1)]
    for item in items:
        assert item.parent_content
        assert item.text
        assert item.neighbor_context is not None
        assert item.course_uuid == corpus["course"].course_uuid
        assert item.kp_ids
        assert item.parent_recovered is True
        assert item.heading_paths or item.neighbor_context.get("heading_path") is not None


def test_validate_evidence_ids_helper():
    report = {
        "claims": [{"claim_id": "C1", "evidence_ids": ["E1", "E9"]}],
        "conflicts": [{"evidence_ids": ["E8"]}],
    }
    errors = evidence.validate_evidence_ids(report, {"E1"})
    assert len(errors) == 2
    assert any("E9" in err for err in errors)
    assert any("E8" in err for err in errors)

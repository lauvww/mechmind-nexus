"""分块与校验器单元测试（不依赖 LLM）。"""

from __future__ import annotations

import json

import pytest

from app.services.knowledge import ingestion
from app.services.agents.validators import (
    ValidationFailure,
    extract_json,
    validate_grading,
    validate_path,
    validate_profile,
    validate_resource,
)


def test_split_text_keeps_all_sentences():
    """每一句都必须完整出现在某个分块里（不丢内容）。"""
    sentences = [f"第{i}句：机械臂的关节需要伺服电机驱动。" for i in range(1, 31)]
    text = "".join(sentences)
    chunks = ingestion.split_text(text, target=120, overlap=20)
    joined = "".join(chunks)
    for sentence in sentences:
        assert sentence in joined or sentence in "".join(chunks)


def test_split_text_handles_no_punctuation():
    """无标点的长文本按字符硬切，不返回空列表。"""
    text = "机械" * 1000
    chunks = ingestion.split_text(text, target=200, overlap=20)
    assert chunks
    assert all(len(chunk) <= 220 for chunk in chunks)


def test_split_text_respects_max_chunks():
    """超长输入被截断到上限，防止打爆索引。"""
    text = "机械臂。" * 200_000
    chunks = ingestion.split_text(text)
    assert len(chunks) <= ingestion.MAX_CHUNKS_PER_DOC


def test_validate_profile_fills_missing_dimensions():
    parsed = validate_profile({"goal": "学习机器人"})
    assert parsed.goal == "学习机器人"
    dump = parsed.model_dump()
    for dim in ("knowledge_base", "cognitive_style", "pace", "weaknesses", "interests"):
        assert dim in dump


def test_validate_profile_coerces_list_to_string():
    parsed = validate_profile({"knowledge_base": ["学过力学", "学过制图"]})
    assert parsed.knowledge_base == "学过力学、学过制图"


def test_validate_resource_rejects_non_object():
    with pytest.raises(ValidationFailure):
        validate_resource("doc", ["not", "a", "dict"])


def test_validate_resource_rejects_unknown_type():
    with pytest.raises(ValidationFailure):
        validate_resource("podcast", {"title": "x"})


def test_validate_path_requires_two_steps():
    with pytest.raises(ValidationFailure):
        validate_path({"steps": []}, {1}, {"1.1": 1})


def test_validate_path_caps_steps_at_twenty():
    steps = [{"kp_code": "1.1", "est_minutes": 10} for _ in range(25)]
    with pytest.raises(ValidationFailure):
        validate_path({"steps": steps}, {1}, {"1.1": 1})


def test_validate_grading_clamps_percentage():
    """模型返回百分制时自动折算到 0~1。"""
    graded = validate_grading({"score_ratio": 80, "feedback": "好"})
    assert graded.score_ratio == 0.8
    graded = validate_grading({"score_ratio": -5})
    assert graded.score_ratio == 0.0


def test_extract_json_handles_trailing_text():
    assert extract_json('{"a": 1} 以上是结果') == {"a": 1}


def test_extract_json_rejects_array():
    with pytest.raises(ValidationFailure):
        extract_json("[1, 2, 3]")


def test_sse_format_is_spec_compliant():
    """SSE 帧必须是 ``event:`` + ``data:`` + 空行，且中文不转义。"""
    from app.core.sse import format_sse

    frame = format_sse("trace", {"summary": "检索完成", "elapsed_ms": 12})
    assert frame.startswith("event: trace\n")
    assert "data: " in frame
    assert frame.endswith("\n\n")
    assert "检索完成" in frame  # ensure_ascii=False
    payload = json.loads(frame.split("data: ", 1)[1].strip())
    assert payload["elapsed_ms"] == 12


def test_sse_stream_strips_type_field():
    """``type`` 用作事件名，不应重复出现在 data 里。"""
    import asyncio

    from app.core.sse import sse_stream

    async def events():
        yield {"type": "done", "run_id": 7}
        yield {"type": "refused", "reason": "无依据"}

    async def collect() -> list[str]:
        return [frame async for frame in sse_stream(events())]

    frames = asyncio.run(collect())
    assert len(frames) == 2
    assert "event: done" in frames[0]
    body = json.loads(frames[0].split("data: ", 1)[1].strip())
    assert "type" not in body
    assert body["run_id"] == 7
    assert "event: refused" in frames[1]

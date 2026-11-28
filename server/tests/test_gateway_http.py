"""网关的**真实 HTTP 往返**测试。

前面的用例用 monkeypatch 替换 ``_post_chat``，只验证了上层逻辑；
本文件启动一个真实的本地 HTTP 服务（OpenAI 兼容协议），
让 ``gateway.generate`` 走完整的 httpx 请求/响应链路，验证：

- URL 拼接（``base_url`` + ``/chat/completions``）、Bearer 头、JSON 体；
- 非流式响应解析与 usage → TokenUsage / cost 计算；
- 流式 SSE 增量解析（``data:`` 行、``[DONE]`` 终止）；
- 服务端返回 4xx 时的异常与重试。

这不是"假数据"：被测代码路径与生产完全一致，只是把上游换成了本地实现的
协议对端，用来在没有真实 key 的机器上验证协议正确性。
"""

from __future__ import annotations

import json
import socket
import threading
import time
from typing import Any, Iterator

import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlmodel import Session, select

from app.models import LLMProvider, TokenUsage
from app.services.llm import gateway
from app.services.llm.async_bridge import run_async
from app.services.llm.security import encrypt_secret


def _free_port() -> int:
    """向系统要一个空闲端口。"""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def build_mock_app() -> FastAPI:
    """构造一个最小 OpenAI 兼容服务，记录收到的请求头与请求体。"""
    mock = FastAPI()
    received: dict[str, Any] = {"requests": []}

    @mock.post("/v1/chat/completions")
    async def chat(request: Request):  # noqa: ANN202
        body = await request.json()
        received["requests"].append(
            {"headers": dict(request.headers), "body": body}
        )
        if body.get("stream"):
            async def events() -> Iterator[bytes]:
                reasoning = {
                    "choices": [{"delta": {"reasoning_content": "先确认机械臂的组成。"}}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 1},
                }
                yield f"data: {json.dumps(reasoning, ensure_ascii=False)}\n\n".encode()
                for piece in ("机械臂", "由基座", "与连杆组成[1]"):
                    payload = {
                        "choices": [{"delta": {"content": piece}}],
                        "usage": {"prompt_tokens": 5, "completion_tokens": 2},
                    }
                    yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()
                yield b"data: [DONE]\n\n"

            return StreamingResponse(events(), media_type="text/event-stream")

        return JSONResponse(
            {
                "id": "chatcmpl-mock",
                "model": body.get("model", "mock"),
                "choices": [{"message": {"role": "assistant", "content": "机械臂由四部分组成，包括基座与连杆[1]。"}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 30},
            }
        )

    @mock.post("/v1/sse-always/chat/completions")
    async def sse_always(request: Request):  # noqa: ANN202
        """即使请求 stream=false 也返回 SSE（部分网关的真实行为）。"""
        body = await request.json()
        received["requests"].append({"headers": dict(request.headers), "body": body})

        async def events() -> Iterator[bytes]:
            for piece in ("服务端强制", "SSE", "也能解析[1]"):
                payload = {
                    "model": "mock-sse",
                    "choices": [{"delta": {"content": piece}}],
                    "usage": {"prompt_tokens": 11, "completion_tokens": 7},
                }
                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()
            yield b"data: [DONE]\n\n"

        return StreamingResponse(events(), media_type="text/event-stream")

    @mock.post("/v1/error/chat/completions")
    async def boom() -> JSONResponse:
        return JSONResponse({"error": "server exploded"}, status_code=500)

    @mock.post("/v1/quiz/chat/completions")
    async def quiz(request: Request):  # noqa: ANN202
        """返回一份结构合法的测验 JSON（模拟一个听话的模型）。"""
        content = json.dumps(
            {
                "title": "机械臂组成测验",
                "instructions": "选择正确项",
                "questions": [
                    {
                        "stem": "机械臂由哪些部分组成？",
                        "question_type": "single_choice",
                        "options": ["基座、连杆、关节、末端执行器", "仅基座"],
                        "answer": "A",
                        "explanation": "资料原文列出了四个组成部分。",
                    },
                    {
                        "stem": "基座提供整体回转自由度。",
                        "question_type": "true_false",
                        "options": [],
                        "answer": "true",
                        "explanation": "基座提供支撑与回转自由度。",
                    },
                    {
                        "stem": "简述末端执行器的作用。",
                        "question_type": "short_answer",
                        "options": [],
                        "answer": "用于抓取、焊接或喷涂工件",
                        "explanation": "见资料原文。",
                        "rubric": ["抓取", "焊接"],
                    },
                ],
            },
            ensure_ascii=False,
        )
        return JSONResponse(
            {
                "model": "mock-quiz",
                "choices": [{"message": {"role": "assistant", "content": content}}],
                "usage": {"prompt_tokens": 300, "completion_tokens": 150},
            }
        )

    mock.state.received = received
    return mock


@pytest.fixture(scope="module")
def mock_server() -> Iterator[tuple[str, FastAPI]]:
    """在后台线程启动 uvicorn，返回 (base_url, app)。"""
    application = build_mock_app()
    port = _free_port()
    config = uvicorn.Config(application, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    deadline = time.time() + 15
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started, "本地 mock 服务未能启动"

    yield f"http://127.0.0.1:{port}/v1", application

    server.should_exit = True
    thread.join(timeout=5)


def _provider(session: Session, base_url: str) -> LLMProvider:
    provider = LLMProvider(
        name="本地协议对端",
        base_url=base_url,
        api_key_encrypted=encrypt_secret("sk-local-test"),
        model_standard="mock-standard",
        input_price_per_mtok=1.0,
        output_price_per_mtok=2.0,
    )
    session.add(provider)
    session.commit()
    session.refresh(provider)
    return provider


def test_real_http_call_sends_expected_request(
    session: Session, mock_server: tuple[str, FastAPI]
):
    """真实 HTTP：URL、Bearer 头、消息体必须符合 OpenAI 协议。"""
    base_url, application = mock_server
    _provider(session, base_url)

    result = run_async(
        gateway.generate(
            session,
            user_id=1,
            messages=[{"role": "user", "content": "机械臂由哪些部分组成？"}],
            model_tier="standard",
            temperature=0.3,
        )
    )
    assert result.degraded is False
    assert result.text == "机械臂由四部分组成，包括基座与连杆[1]。"

    request = application.state.received["requests"][-1]
    assert request["headers"]["authorization"] == "Bearer sk-local-test"
    assert request["body"]["model"] == "mock-standard"
    assert request["body"]["temperature"] == 0.3
    assert request["body"]["messages"][0]["content"] == "机械臂由哪些部分组成？"


def test_non_stream_request_accepts_forced_sse_response(
    session: Session, mock_server: tuple[str, FastAPI]
):
    """请求 stream=false 但上游返回 SSE 时，非流式调用必须聚合而不是报错。"""
    base_url, application = mock_server
    _provider(session, f"{base_url}/sse-always")

    result = run_async(
        gateway.generate(
            session,
            user_id=1,
            messages=[{"role": "user", "content": "ping"}],
            model_tier="standard",
        )
    )
    assert result.degraded is False
    assert result.text == "服务端强制SSE也能解析[1]"
    assert result.prompt_tokens == 11
    assert result.completion_tokens == 7

    request = application.state.received["requests"][-1]
    assert request["body"]["stream"] is False


def test_real_http_usage_and_cost_persisted(
    session: Session, mock_server: tuple[str, FastAPI]
):
    """真实 HTTP 响应里的 usage 必须落库并换算成本。"""
    base_url, _ = mock_server
    _provider(session, base_url)

    result = run_async(
        gateway.generate(session, user_id=1, messages=[{"role": "user", "content": "hi"}])
    )
    assert result.prompt_tokens == 120
    assert result.completion_tokens == 30
    # 120/1e6*1 + 30/1e6*2 = 0.00012 + 0.00006
    assert result.cost_usd == pytest.approx(0.00018)

    usage = session.exec(select(TokenUsage)).all()
    assert usage
    assert usage[-1].prompt_tokens == 120


def test_real_http_streaming(session: Session, mock_server: tuple[str, FastAPI]):
    """真实 HTTP 流式：逐段解析 data: 行并拼接完整文本。"""
    base_url, _ = mock_server
    _provider(session, base_url)

    async def collect() -> tuple[list[str], bool]:
        pieces: list[str] = []
        degraded = False
        async for chunk in gateway.generate_stream(
            session,
            user_id=1,
            messages=[{"role": "user", "content": "机械臂"}],
            model_tier="standard",
        ):
            if chunk["type"] == "delta":
                pieces.append(chunk["text"])
            elif chunk["type"] == "degraded":
                degraded = True
        return pieces, degraded

    pieces, degraded = run_async(collect())
    assert degraded is False
    assert "".join(pieces) == "机械臂由基座与连杆组成[1]"


def test_real_http_streaming_passes_reasoning_events(
    session: Session, mock_server: tuple[str, FastAPI]
):
    """推理模型的 reasoning_content 必须作为独立事件实时下发。"""
    base_url, _ = mock_server
    _provider(session, base_url)

    async def collect() -> tuple[list[str], list[str]]:
        reasoning: list[str] = []
        pieces: list[str] = []
        async for chunk in gateway.generate_stream(
            session,
            user_id=1,
            messages=[{"role": "user", "content": "机械臂"}],
            model_tier="standard",
        ):
            if chunk["type"] == "reasoning":
                reasoning.append(chunk["text"])
            elif chunk["type"] == "delta":
                pieces.append(chunk["text"])
        return reasoning, pieces

    reasoning, pieces = run_async(collect())
    assert "".join(reasoning) == "先确认机械臂的组成。"
    assert "".join(pieces) == "机械臂由基座与连杆组成[1]"


def test_real_http_server_error_triggers_retry_then_degrade(
    session: Session, mock_server: tuple[str, FastAPI], monkeypatch: pytest.MonkeyPatch
):
    """上游 500 时重试后降级，且不把异常抛给调用方。"""
    base_url, _ = mock_server
    # base_url 指向一个必然 500 的路径
    provider = LLMProvider(
        name="会失败的对端",
        base_url=f"{base_url}/error",
        api_key_encrypted=encrypt_secret("k"),
        model_standard="m",
    )
    session.add(provider)
    session.commit()

    monkeypatch.setattr(gateway, "RETRY_BACKOFF_SECONDS", 0.0)
    result = run_async(
        gateway.generate(session, user_id=1, messages=[{"role": "user", "content": "hi"}])
    )
    assert result.degraded is True
    assert "重试 2 次" in result.reason


def test_real_http_connectivity_check(
    session: Session, mock_server: tuple[str, FastAPI]
):
    """连通性测试对真实对端应返回 True 并写 last_check_ok。"""
    base_url, _ = mock_server
    provider = _provider(session, base_url)

    ok = run_async(gateway.test_connectivity(session, provider))
    assert ok is True
    session.refresh(provider)
    assert provider.last_check_ok is True
    assert provider.last_check_error is None
    assert provider.last_check_at is not None


def test_embedding_endpoint_returns_none_when_missing(
    session: Session, mock_server: tuple[str, FastAPI]
):
    """对端没有 /embeddings（404）时，embed_texts 返回 None，由上层静默回退纯 BM25。

    注意：这里断言的是"返回 None"而不是"抛异常"——该函数的设计契约就是
    失败不抛错，避免一次嵌入故障打断整个检索。
    """
    base_url, _ = mock_server
    provider = gateway.ProviderConfig(
        name="x", base_url=base_url, api_key="k", embedding_model="mock-embed"
    )

    assert run_async(gateway.embed_texts(provider, ["机械臂"])) is None


def test_embedding_success_path(session: Session, mock_server: tuple[str, FastAPI]):
    """对端提供 /embeddings 时应解析成向量列表（按 index 排序）。"""
    base_url, application = mock_server

    # 动态给 mock 应用补一个 embeddings 端点
    from fastapi import FastAPI

    assert isinstance(application, FastAPI)

    @application.post("/v1/embeddings")
    async def embeddings(payload: dict):  # noqa: ANN202
        items = [
            {"index": index, "embedding": [float(index), 1.0]}
            for index in reversed(range(len(payload.get("input", []))))
        ]
        return {"data": items, "model": "mock-embed"}

    provider = gateway.ProviderConfig(
        name="x", base_url=base_url, api_key="k", embedding_model="mock-embed"
    )
    vectors = run_async(gateway.embed_texts(provider, ["第一段", "第二段"]))
    assert vectors == [[0.0, 1.0], [1.0, 1.0]]


def test_end_to_end_resource_generation_with_real_llm_protocol(
    client, teacher_headers, corpus, session: Session, mock_server
):
    """端到端：真实 HTTP LLM → Agent → 结构校验 → 落库。

    前面的用例都在测"降级"路径；这一条让 gateway 真的发 HTTP 请求，
    由本地协议对端返回一份合法 quiz JSON，验证完整链路能产出
    ``degraded=False`` 且通过校验的资源。
    """
    base_url, _ = mock_server
    provider = LLMProvider(
        name="协议对端",
        base_url=f"{base_url}/quiz",
        api_key_encrypted=encrypt_secret("sk-test"),
        model_standard="mock-quiz",
        is_default=True,
        is_enabled=True,
    )
    session.add(provider)
    session.commit()

    response = client.post(
        "/api/v1/mechmind/resources/generate",
        json={
            "course_uuid": corpus["course"].course_uuid,
            "kp_id": corpus["point"].id,
            "resource_type": "quiz",
        },
        headers=teacher_headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["degraded"] is False, body
    assert body["resource"]["validation_error"] is None
    assert body["resource"]["title"] == "机械臂组成测验"
    assert len(body["resource"]["content"]["questions"]) == 3
    assert body["citations"], "即使走真实 LLM 也必须带引用"

    # LLM 用量必须真实落库（不是 0）
    usage = session.exec(select(TokenUsage)).all()
    assert any(row.prompt_tokens == 300 for row in usage)


def test_end_to_end_assistant_answer_with_real_llm_protocol(
    client, student_headers, corpus, session: Session, mock_server
):
    """端到端答疑：真实 HTTP 请求 + 引用绑定 + 非降级答案。

    走流式接口：学习助手只有这一条答疑路径（同步接口已随旧 tutor 模块删除）。
    """
    base_url, _ = mock_server
    provider = LLMProvider(
        name="协议对端2",
        base_url=base_url,
        api_key_encrypted=encrypt_secret("sk-test"),
        model_standard="mock-standard",
        is_default=True,
        is_enabled=True,
    )
    session.add(provider)
    session.commit()

    response = client.post(
        "/api/v1/mechmind/assistant/ask/stream",
        json={"question": "机械臂由哪些部分组成？"},
        headers=student_headers,
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    text = response.text
    assert "event: delta" in text
    # 流式接口把三段增量拼成完整句子（mock 对端按 "机械臂"/"由基座"/"与连杆组成[1]" 推送）
    assert "与连杆组成[1]" in text
    assert "event: citations" in text

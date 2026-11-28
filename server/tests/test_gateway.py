"""网关与加密测试：供应商解析优先级、失败重试后降级、密钥掩码/解密。

这些用例用 httpx 的 MockTransport 或 monkeypatch 模拟网络，
但供应商解析、重试、用量落库、加密全部走真实代码。
"""

from __future__ import annotations

import pytest
from sqlmodel import Session, select

from app.models import LLMProvider, TokenUsage
from app.services.llm import gateway
from app.services.llm.security import SecretDecryptError, decrypt_secret, encrypt_secret, mask_secret


# ---------------------------------------------------------------------------
# 加密
# ---------------------------------------------------------------------------


def test_encrypt_decrypt_roundtrip():
    cipher = encrypt_secret("sk-abc-123")
    assert cipher != "sk-abc-123"
    assert decrypt_secret(cipher) == "sk-abc-123"


def test_encrypt_empty_returns_empty():
    assert encrypt_secret("") == ""
    assert decrypt_secret("") == ""


def test_same_plaintext_produces_different_ciphertext():
    """Fernet 自带随机 IV，同一明文两次加密结果不同。"""
    assert encrypt_secret("same") != encrypt_secret("same")


def test_decrypt_garbage_raises():
    with pytest.raises(SecretDecryptError):
        decrypt_secret("not-a-valid-token")


def test_mask_never_reveals_content():
    assert mask_secret("") == ""
    assert "sk" not in mask_secret("sk-secret")


# ---------------------------------------------------------------------------
# 供应商解析
# ---------------------------------------------------------------------------


def test_no_provider_raises(session: Session):
    with pytest.raises(gateway.NoProviderConfigured):
        gateway.resolve_provider(session)


def test_resolve_prefers_default_then_id(session: Session):
    plain = LLMProvider(
        name="普通",
        base_url="https://a.example.com/v1",
        api_key_encrypted=encrypt_secret("k1"),
        model_standard="m1",
    )
    other = LLMProvider(
        name="普通2",
        base_url="https://b.example.com/v1",
        api_key_encrypted=encrypt_secret("k2"),
        model_standard="m2",
    )
    default = LLMProvider(
        name="默认",
        base_url="https://c.example.com/v1",
        api_key_encrypted=encrypt_secret("k3"),
        model_standard="m3",
        is_default=True,
    )
    session.add(plain)
    session.add(other)
    session.add(default)
    session.commit()

    provider = gateway.resolve_provider(session)
    assert provider.name == "默认"
    assert provider.api_key == "k3"


def test_disabled_provider_is_skipped(session: Session):
    session.add(
        LLMProvider(
            name="停用",
            base_url="https://a.example.com/v1",
            api_key_encrypted=encrypt_secret("k"),
            is_enabled=False,
        )
    )
    session.add(
        LLMProvider(
            name="启用",
            base_url="https://b.example.com/v1",
            api_key_encrypted=encrypt_secret("k2"),
        )
    )
    session.commit()
    assert gateway.resolve_provider(session).name == "启用"


def test_provider_without_key_is_skipped(session: Session):
    session.add(LLMProvider(name="无key", base_url="https://a.example.com/v1", api_key_encrypted=""))
    session.commit()
    with pytest.raises(gateway.NoProviderConfigured):
        gateway.resolve_provider(session)


def test_env_fallback_used_when_no_db_provider(session: Session, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "app.services.llm.gateway.settings",
        type(
            "S",
            (),
            {
                "llm_base_url": "https://env.example.com/v1",
                "llm_api_key": "env-key",
                "llm_model_fast": "f",
                "llm_model_standard": "s",
                "llm_model_pro": "p",
                "llm_embedding_model": "e",
                "llm_trust_env_proxy": False,
            },
        )(),
    )
    provider = gateway.resolve_provider(session)
    assert provider.source == "env"
    assert provider.api_key == "env-key"
    assert provider.model_for("pro") == "p"


def test_model_for_falls_back(session: Session):
    provider = gateway.ProviderConfig(
        name="x", base_url="https://x/v1", api_key="k", model_standard="std"
    )
    assert provider.model_for("pro") == "std"
    assert provider.model_for("fast") == "std"


# ---------------------------------------------------------------------------
# 调用与降级
# ---------------------------------------------------------------------------


def test_generate_returns_degraded_without_provider(session: Session):
    """没有供应商时必须返回 DegradedResult，不抛异常。"""
    from app.services.llm.async_bridge import run_async

    result = run_async(
        gateway.generate(session, user_id=1, messages=[{"role": "user", "content": "hi"}])
    )
    assert result.degraded is True
    assert "未配置" in result.reason


def test_generate_retries_then_degrades(session: Session, monkeypatch: pytest.MonkeyPatch):
    """网络失败重试 2 次后降级，且调用次数为 3。"""
    from app.services.llm.async_bridge import run_async

    session.add(
        LLMProvider(
            name="坏供应商",
            base_url="http://127.0.0.1:9/v1",
            api_key_encrypted=encrypt_secret("k"),
            model_standard="m",
        )
    )
    session.commit()

    calls = {"n": 0}

    async def _boom(provider, payload, timeout):  # noqa: ANN001, ARG001
        calls["n"] += 1
        raise gateway.LLMCallError("模拟网络错误")

    monkeypatch.setattr(gateway, "_post_chat", _boom)
    monkeypatch.setattr(gateway, "RETRY_BACKOFF_SECONDS", 0.0)

    result = run_async(
        gateway.generate(session, user_id=1, messages=[{"role": "user", "content": "hi"}])
    )
    assert result.degraded is True
    assert calls["n"] == 3
    assert "重试 2 次" in result.reason


def test_generate_records_usage_and_agent_run(
    session: Session, monkeypatch: pytest.MonkeyPatch
):
    """成功调用后写 TokenUsage 并累加 AgentRun 用量。"""
    from app.services.agents.runtime import start_run
    from app.services.llm.async_bridge import run_async

    session.add(
        LLMProvider(
            name="好供应商",
            base_url="https://good.example.com/v1",
            api_key_encrypted=encrypt_secret("k"),
            model_standard="m",
            input_price_per_mtok=1.0,
            output_price_per_mtok=2.0,
        )
    )
    session.commit()
    run = start_run(session, user_id=1, agent_type="test")

    async def _ok(provider, payload, timeout):  # noqa: ANN001, ARG001
        return {
            "model": "m",
            "choices": [{"message": {"content": "答案"}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 2000},
        }

    monkeypatch.setattr(gateway, "_post_chat", _ok)
    result = run_async(
        gateway.generate(
            session,
            user_id=1,
            messages=[{"role": "user", "content": "hi"}],
            agent_run=run,
        )
    )
    assert result.text == "答案"
    # 成本 = 1000/1e6*1 + 2000/1e6*2 = 0.001 + 0.004
    assert result.cost_usd == pytest.approx(0.005)

    usage = session.exec(select(TokenUsage)).all()
    assert len(usage) == 1
    session.refresh(run)
    assert run.prompt_tokens == 1000
    assert run.completion_tokens == 2000
    assert run.cost_usd == pytest.approx(0.005)


def test_generate_json_schema_sets_response_format(
    session: Session, monkeypatch: pytest.MonkeyPatch
):
    """传了 json_schema 就必须带 response_format=json_object。"""
    from app.services.llm.async_bridge import run_async

    session.add(
        LLMProvider(
            name="p",
            base_url="https://p.example.com/v1",
            api_key_encrypted=encrypt_secret("k"),
            model_standard="m",
        )
    )
    session.commit()
    captured: dict = {}

    async def _ok(provider, payload, timeout):  # noqa: ANN001, ARG001
        captured.update(payload)
        return {"choices": [{"message": {"content": "{}"}}], "usage": {}}

    monkeypatch.setattr(gateway, "_post_chat", _ok)
    run_async(
        gateway.generate(
            session,
            user_id=1,
            messages=[{"role": "user", "content": "hi"}],
            json_schema={"type": "object"},
        )
    )
    assert captured["response_format"] == {"type": "json_object"}


def test_connectivity_failure_is_recorded(session: Session):
    """连通性测试失败时写 last_check_ok=False 与错误信息。"""
    from app.services.llm.async_bridge import run_async

    provider = LLMProvider(
        name="坏",
        base_url="http://127.0.0.1:9/v1",
        api_key_encrypted=encrypt_secret("k"),
        model_standard="m",
    )
    session.add(provider)
    session.commit()
    session.refresh(provider)

    ok = run_async(gateway.test_connectivity(session, provider))
    assert ok is False
    session.refresh(provider)
    assert provider.last_check_ok is False
    assert provider.last_check_error
    assert provider.last_check_at is not None


def test_compute_cost_rounding():
    provider = gateway.ProviderConfig(
        name="x",
        base_url="https://x/v1",
        api_key="k",
        input_price_per_mtok=0.5,
        output_price_per_mtok=1.5,
    )
    assert gateway.compute_cost(provider, 1_000_000, 1_000_000) == 2.0
    assert gateway.compute_cost(provider, 0, 0) == 0.0


def test_estimate_tokens_handles_cjk_and_ascii():
    """CJK 约 1 字 1 token；英文约 4 字符 1 token。"""
    assert gateway.estimate_tokens("机械臂") == 3
    assert gateway.estimate_tokens("") == 0
    assert 1 <= gateway.estimate_tokens("flexspline") <= 4
    # 混合文本应落在两者之间的合理区间
    mixed = gateway.estimate_tokens("机械臂 uses a flexspline")
    assert 3 <= mixed <= 12


def test_streaming_without_usage_is_estimated_not_zero(
    session: Session, monkeypatch: pytest.MonkeyPatch
):
    """上游不返回 usage 时，流式调用也必须记录估算用量（不能是 0）。"""
    from app.services.llm.async_bridge import run_async

    session.add(
        LLMProvider(
            name="不报用量的对端",
            base_url="https://nousage.example.com/v1",
            api_key_encrypted=encrypt_secret("k"),
            model_standard="m",
        )
    )
    session.commit()

    class _FakeResponse:
        status_code = 200

        async def aiter_lines(self):  # noqa: D401
            for piece in ("机械臂由四部分组成", "。"):
                payload = {"choices": [{"delta": {"content": piece}}]}
                yield f"data: {__import__('json').dumps(payload, ensure_ascii=False)}"
            yield "data: [DONE]"

    class _FakeStream:
        async def __aenter__(self):
            return _FakeResponse()

        async def __aexit__(self, *args):
            return False

    class _FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, *args, **kwargs):
            return _FakeStream()

    monkeypatch.setattr(gateway, "_client", lambda timeout: _FakeClient())

    async def collect():
        async for _chunk in gateway.generate_stream(
            session, user_id=1, messages=[{"role": "user", "content": "机械臂由哪些部分组成"}]
        ):
            pass

    run_async(collect())
    usage = session.exec(select(TokenUsage)).all()
    assert usage, "必须写入用量记录"
    assert usage[-1].prompt_tokens > 0
    assert usage[-1].completion_tokens > 0

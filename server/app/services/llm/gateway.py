"""机理智枢：统一 LLM 网关（OpenAI 兼容 /chat/completions）。

职责：
1. **供应商解析**：读 ``mm_llm_provider`` 表取默认启用记录；没有则回退
   ``.env``（``MECHMIND_LLM_*``）；两者都没有则返回降级结果。
2. **统一生成**：``generate`` / ``generate_stream`` 只暴露"消息 + 模型档位"，
   屏蔽具体厂商；支持 ``json_schema``（用 ``response_format=json_object`` 约束）。
3. **计量落库**：解析响应里的 ``usage``，写 ``mm_token_usage``，
   并累加到对应的 ``mm_agent_run``。
4. **降级**：无供应商、或调用重试 2 次仍失败时返回 :class:`DegradedResult`，
   由调用方走确定性模板——绝不把失败伪装成成功。

注意：本模块不记录任何明文密钥；``api_key_encrypted`` 只在内存中解密使用。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, AsyncIterator, Optional

import httpx
from sqlmodel import Session, select

from app.config import settings
from app.models import AgentRun, LLMProvider, TokenUsage
from app.models.user import utcnow
from app.services.llm.security import SecretDecryptError, decrypt_secret

logger = logging.getLogger(__name__)

# 重试策略：首发 + 2 次重试，与赛题"重试 2 次仍失败则降级"一致。
MAX_RETRIES = 2
RETRY_BACKOFF_SECONDS = 0.8
DEFAULT_TIMEOUT = 60.0
STREAM_TIMEOUT = 120.0

# 模型档位 → 供应商记录里的字段名
TIER_FIELDS = {
    "fast": "model_fast",
    "standard": "model_standard",
    "pro": "model_pro",
}

# .env 回退时若未配置具体模型，按此顺序尝试的默认模型名
_ENV_DEFAULT_MODELS = {
    "fast": "gpt-4o-mini",
    "standard": "gpt-4o-mini",
    "pro": "gpt-4o",
}

# OpenAI 官方默认 base_url；其余兼容服务必须显式配置。


class NoProviderConfigured(RuntimeError):
    """数据库与环境变量都没有可用的 LLM 供应商配置。"""


class LLMCallError(RuntimeError):
    """调用 LLM 失败；HTTP 错误尽量带结构化状态码，供重试判定使用。

    ``retryable`` 为 ``None`` 时按 ``status_code`` 推断（4xx 不重试）；
    明确的响应格式错误应传 ``retryable=False``，不要靠错误文案匹配。
    """

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        *,
        retryable: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


@dataclass(slots=True)
class ProviderConfig:
    """解析后的供应商配置（内存态，含解密后的 key）。

    ``provider_id`` 为 None 表示来自环境变量的回退配置。
    """

    name: str
    base_url: str
    api_key: str
    model_fast: str = ""
    model_standard: str = ""
    model_pro: str = ""
    embedding_model: str = ""
    provider_id: Optional[int] = None
    source: str = "db"  # db | env
    input_price_per_mtok: float = 0.0
    output_price_per_mtok: float = 0.0

    def model_for(self, tier: str) -> str:
        """按档位取模型名，缺失时逐级回退到 standard / fast。"""
        key = TIER_FIELDS.get(tier, "model_standard")
        value = getattr(self, key, "") or ""
        if value:
            return value
        for fallback in ("model_standard", "model_fast", "model_pro"):
            candidate = getattr(self, fallback, "") or ""
            if candidate:
                return candidate
        return _ENV_DEFAULT_MODELS.get(tier, _ENV_DEFAULT_MODELS["standard"])


@dataclass(slots=True)
class LLMResult:
    """一次生成的结果（含用量与成本）。"""

    text: str
    model: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    degraded: bool = False
    reason: str = ""
    provider_id: Optional[int] = None


class DegradedResult(LLMResult):
    """降级结果：``degraded=True`` 且必须携带原因，调用方据此走模板。"""

    def __init__(self, reason: str, model: str = "", provider_id: Optional[int] = None) -> None:
        super().__init__(
            text="",
            model=model,
            degraded=True,
            reason=reason,
            provider_id=provider_id,
        )


# ---------------------------------------------------------------------------
# 供应商解析
# ---------------------------------------------------------------------------


def _env_provider() -> Optional[ProviderConfig]:
    """把 ``.env`` 里的 ``MECHMIND_LLM_*`` 转换成供应商配置。

    仅在 base_url 与 api_key 同时存在时视为可用；本地服务（localhost）
    允许空 key，方便接 Ollama。
    """
    base_url = (settings.llm_base_url or "").strip()
    api_key = (settings.llm_api_key or "").strip()
    is_local = "127.0.0.1" in base_url or "localhost" in base_url
    if not base_url or (not api_key and not is_local):
        return None
    return ProviderConfig(
        name="env",
        base_url=base_url.rstrip("/"),
        api_key=api_key,
        model_fast=(settings.llm_model_fast or "").strip(),
        model_standard=(settings.llm_model_standard or "").strip(),
        model_pro=(settings.llm_model_pro or "").strip(),
        embedding_model=(settings.llm_embedding_model or "").strip(),
        provider_id=None,
        source="env",
    )


def resolve_providers(session: Session) -> list[ProviderConfig]:
    """按优先级返回**全部**可用供应商（用于失败切换）。

    顺序：启用且默认的数据库记录 → 其它启用记录（按 id 升序）→ 环境变量。
    早期 ``resolve_provider`` 只返回第一条，管理员在界面上配了多个供应商，
    实际只有第一个被使用；第一个 key 过期就全站降级，环境变量里的可用配置
    永远不会被尝试。
    """
    providers: list[ProviderConfig] = []
    rows = list(
        session.exec(
            select(LLMProvider)
            .where(LLMProvider.is_enabled == True)  # noqa: E712
            .order_by(LLMProvider.is_default.desc(), LLMProvider.id.asc())  # type: ignore[attr-defined]
        ).all()
    )

    for row in rows:
        try:
            api_key = decrypt_secret(row.api_key_encrypted)
        except SecretDecryptError:
            logger.warning("供应商 %s 的密钥无法解密，跳过", row.id)
            continue
        if not api_key and "localhost" not in row.base_url and "127.0.0.1" not in row.base_url:
            logger.warning("供应商 %s 未配置 API Key，跳过", row.id)
            continue
        if not row.base_url:
            logger.warning("供应商 %s 未配置 base_url，跳过", row.id)
            continue
        providers.append(
            ProviderConfig(
                name=row.name,
                base_url=row.base_url.rstrip("/"),
                api_key=api_key,
                model_fast=row.model_fast,
                model_standard=row.model_standard,
                model_pro=row.model_pro,
                embedding_model=row.embedding_model,
                provider_id=row.id,
                source="db",
                input_price_per_mtok=float(row.input_price_per_mtok or 0.0),
                output_price_per_mtok=float(row.output_price_per_mtok or 0.0),
            )
        )

    env = _env_provider()
    if env is not None:
        providers.append(env)
    if not providers:
        raise NoProviderConfigured(
            "未配置 LLM 供应商：请在管理端录入，或设置 MECHMIND_LLM_BASE_URL/MECHMIND_LLM_API_KEY"
        )
    return providers


def resolve_provider(session: Session) -> ProviderConfig:
    """返回优先级最高的供应商（保留给单供应商场景/测试）。"""
    return resolve_providers(session)[0]


def compute_cost(provider: ProviderConfig, prompt_tokens: int, completion_tokens: int) -> float:
    """按供应商录入的百万 token 单价估算成本（美元）。"""
    cost = (
        prompt_tokens / 1_000_000 * provider.input_price_per_mtok
        + completion_tokens / 1_000_000 * provider.output_price_per_mtok
    )
    return round(cost, 8)


# ---------------------------------------------------------------------------
# 计量落库
# ---------------------------------------------------------------------------


def _record_usage(
    session: Session,
    *,
    user_id: int,
    provider: ProviderConfig,
    model: str,
    result: LLMResult,
    agent_run: Optional[AgentRun],
) -> None:
    """写一条 ``TokenUsage``，并把用量累加进 ``AgentRun``（若有）。"""
    usage = TokenUsage(
        user_id=user_id,
        provider_id=provider.provider_id,
        model=model,
        agent_run_id=agent_run.id if agent_run and agent_run.id else None,
        prompt_tokens=result.prompt_tokens,
        completion_tokens=result.completion_tokens,
        cost_usd=result.cost_usd,
        created_at=utcnow(),
    )
    session.add(usage)

    if agent_run is not None:
        agent_run.prompt_tokens = (agent_run.prompt_tokens or 0) + result.prompt_tokens
        agent_run.completion_tokens = (agent_run.completion_tokens or 0) + result.completion_tokens
        agent_run.cost_usd = round((agent_run.cost_usd or 0.0) + result.cost_usd, 8)
        session.add(agent_run)

    session.commit()


# ---------------------------------------------------------------------------
# HTTP 调用
# ---------------------------------------------------------------------------


def _chat_payload(
    provider: ProviderConfig,
    messages: list[dict[str, str]],
    model: str,
    *,
    json_schema: Optional[dict[str, Any]] = None,
    temperature: float = 0.3,
    max_tokens: Optional[int] = None,
) -> dict[str, Any]:
    """构造 OpenAI 兼容的请求体。"""
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "stream": False,
    }
    if max_tokens:
        payload["max_tokens"] = max_tokens
    if json_schema is not None:
        # 兼容性优先：只用最通用的 json_object 模式，schema 通过提示词传达，
        # 响应再由 pydantic 严格校验（校验失败会重试或降级）。
        payload["response_format"] = {"type": "json_object"}
    return payload


def _headers(provider: ProviderConfig) -> dict[str, str]:
    """构造请求头（有 key 时带 Bearer）。"""
    headers = {"Content-Type": "application/json"}
    if provider.api_key:
        headers["Authorization"] = f"Bearer {provider.api_key}"
    return headers


def _client(timeout: float) -> httpx.AsyncClient:
    """构造 httpx 客户端。

    ``trust_env=False`` 是有意的：容器里常见的 ``ALL_PROXY=socks5://...``
    会让 httpx 尝试加载 socksio，未安装时直接抛 ImportError，把"网络不通"
    伪装成代码异常。需要走代理的部署把 ``MECHMIND_LLM_TRUST_ENV_PROXY=true``
    打开（并安装 httpx[socks]）即可。
    """
    return httpx.AsyncClient(timeout=timeout, trust_env=settings.llm_trust_env_proxy)


def _parse_sse_response(text: str) -> Optional[dict[str, Any]]:
    """把服务端强制返回的 SSE 流聚合成一条非流式响应。

    部分 OpenAI 兼容网关（如 Sivan 的 step 渠道）即使请求 ``stream: false``
    也返回 ``text/event-stream``。此时逐条解析 ``data:``，把 delta 文本拼起来，
    再组装成调用方期望的 ``choices[0].message.content`` 结构。
    不是 SSE 时返回 None，由调用方按普通 JSON 处理。
    """
    if not text.lstrip().startswith("data:"):
        return None

    parts: list[str] = []
    usage: dict[str, Any] = {}
    model = ""
    finish_reason: Optional[str] = None
    saw_event = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line.startswith("data:"):
            continue
        data_str = line[5:].strip()
        if not data_str:
            continue
        if data_str == "[DONE]":
            break
        try:
            chunk = json.loads(data_str)
        except json.JSONDecodeError:
            continue
        saw_event = True
        model = chunk.get("model") or model
        if chunk.get("usage"):
            usage = chunk["usage"]
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            message = choice.get("message") or {}
            text_part = delta.get("content")
            if isinstance(text_part, str) and text_part:
                parts.append(text_part)
            full_part = message.get("content")
            if isinstance(full_part, str) and full_part and not parts:
                parts.append(full_part)
            if choice.get("finish_reason"):
                finish_reason = choice["finish_reason"]

    if not saw_event:
        return None
    return {
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "".join(parts)},
                "finish_reason": finish_reason,
            }
        ],
        "usage": usage,
    }


async def _post_chat(
    provider: ProviderConfig, payload: dict[str, Any], timeout: float
) -> dict[str, Any]:
    """发一次非流式请求，返回解析后的 JSON（失败抛异常）。"""
    url = f"{provider.base_url}/chat/completions"
    async with _client(timeout) as client:
        response = await client.post(url, headers=_headers(provider), json=payload)
    if response.status_code >= 400:
        body = response.text[:500]
        raise LLMCallError(f"LLM 返回 {response.status_code}: {body}", status_code=response.status_code)
    try:
        return response.json()
    except ValueError:
        aggregated = _parse_sse_response(response.text)
        if aggregated is not None:
            return aggregated
        raise LLMCallError("LLM 返回非 JSON 响应", retryable=False)


def _extract_text(data: dict[str, Any]) -> str:
    """从 OpenAI 兼容响应里取第一条消息内容。

    上游 200 也可能返回畸形结构（``choices`` 不是列表、首项不是对象、
    ``message`` 不是对象）。这些情况统一转成 ``LLMCallError``，由网关按
    供应商降级处理，不能让 ``AttributeError``/``TypeError`` 冒成 500。
    """
    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices:
        raise LLMCallError("LLM 响应缺少 choices", retryable=False)
    first = choices[0]
    if not isinstance(first, dict):
        raise LLMCallError("LLM 响应缺少 choices", retryable=False)
    message = first.get("message")
    if not isinstance(message, dict):
        raise LLMCallError("LLM 响应缺少 choices", retryable=False)
    content = message.get("content")
    if isinstance(content, list):
        # 少数兼容实现返回分段内容数组
        parts = [part.get("text", "") for part in content if isinstance(part, dict)]
        content = "".join(str(part) for part in parts)
    if not isinstance(content, str) or not content.strip():
        raise LLMCallError("LLM 返回空内容")
    return content.strip()


def _extract_usage(data: dict[str, Any]) -> tuple[int, int]:
    """取 usage 里的 prompt/completion token 数，缺失时记 0。"""
    usage = data.get("usage") if isinstance(data, dict) else None
    if not isinstance(usage, dict):
        return 0, 0
    return int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)


def estimate_tokens(text: str) -> int:
    """按字符量粗略估算 token 数。

    仅在**上游没有返回 usage** 时使用（部分 OpenAI 兼容实现即使传了
    ``stream_options.include_usage`` 也不回传用量）。不同模型的 tokenizer
    差异很大，这里采用工程上的经验值：
    - 中文/日文等 CJK 字符：约 1 字 = 1 token；
    - 其它字符（英文、数字、标点）：约 4 字符 = 1 token。

    估算值会照常写入 ``TokenUsage``，并在日志里标注 estimated，
    避免把"上游没报用量"误当成"没有消耗"。
    """
    if not text:
        return 0
    cjk = sum(1 for char in text if "\u4e00" <= char <= "\u9fff" or "\u3040" <= char <= "\u30ff")
    other = len(text) - cjk
    return cjk + max(1, round(other / 4)) if other else cjk


# ---------------------------------------------------------------------------
# 对外 API
# ---------------------------------------------------------------------------


async def generate(
    session: Session,
    *,
    user_id: int,
    messages: list[dict[str, str]],
    model_tier: str = "standard",
    json_schema: Optional[dict[str, Any]] = None,
    temperature: float = 0.3,
    max_tokens: Optional[int] = None,
    agent_run: Optional[AgentRun] = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> LLMResult:
    """统一非流式生成。

    失败（含无供应商）不会抛异常给业务层，而是返回 ``DegradedResult``；
    调用方必须检查 ``degraded`` 并走确定性模板。
    """
    try:
        providers = resolve_providers(session)
    except NoProviderConfigured as exc:
        return DegradedResult(reason=str(exc))

    last_error: Optional[Exception] = None
    for provider in providers:
        model = provider.model_for(model_tier)
        payload = _chat_payload(
            provider,
            messages,
            model,
            json_schema=json_schema,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        result_or_error = await _try_provider(
            session,
            provider=provider,
            payload=payload,
            model=model,
            messages=messages,
            user_id=user_id,
            agent_run=agent_run,
            timeout=timeout,
        )
        if isinstance(result_or_error, LLMResult):
            return result_or_error
        last_error = result_or_error
        logger.warning("供应商 %s 失败，尝试下一个：%s", provider.name, last_error)

    return DegradedResult(
        reason=(
            f"LLM 调用失败（已尝试 {len(providers)} 个供应商，"
            f"每个重试 {MAX_RETRIES} 次）：{last_error}"
        ),
        provider_id=None,
    )


async def _try_provider(
    session: Session,
    *,
    provider: ProviderConfig,
    payload: dict[str, Any],
    model: str,
    messages: list[dict[str, str]],
    user_id: int,
    agent_run: Optional[AgentRun],
    timeout: float,
) -> "LLMResult | Exception":
    """在单个供应商上重试；成功返回 ``LLMResult``，失败返回最后一个异常。"""
    last_error: Optional[Exception] = None
    for attempt in range(MAX_RETRIES + 1):
        try:
            data = await _post_chat(provider, payload, timeout)
            text = _extract_text(data)
            prompt_tokens, completion_tokens = _extract_usage(data)
            if prompt_tokens == 0 and completion_tokens == 0:
                prompt_tokens = estimate_tokens("".join(m.get("content", "") for m in messages))
                completion_tokens = estimate_tokens(text)
                logger.info(
                    "上游未返回 usage，已按内容估算：prompt≈%d completion≈%d",
                    prompt_tokens,
                    completion_tokens,
                )
            result = LLMResult(
                text=text,
                model=data.get("model") or model,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=compute_cost(provider, prompt_tokens, completion_tokens),
                provider_id=provider.provider_id,
            )
            _record_usage(
                session,
                user_id=user_id,
                provider=provider,
                model=result.model,
                result=result,
                agent_run=agent_run,
            )
            return result
        except (httpx.HTTPError, LLMCallError, ValueError, ImportError, OSError) as exc:
            last_error = exc
            if _is_non_retryable(exc):
                # 401/403/404/422 重试没有意义，直接换下一个供应商，
                # 避免每次鉴权失败都白等 2.5 秒
                logger.warning("供应商 %s 返回不可重试错误，切换到下一个：%s", provider.name, exc)
                return exc
            logger.warning("LLM 调用失败（第 %s/%s 次）：%s", attempt + 1, MAX_RETRIES + 1, exc)
            if attempt < MAX_RETRIES:
                await asyncio.sleep(RETRY_BACKOFF_SECONDS * (attempt + 1))
    return last_error or LLMCallError("未知错误")


def _is_non_retryable(error: Exception) -> bool:
    """4xx（除 408/429）与明确的结构/格式错误不重试。"""
    if isinstance(error, LLMCallError):
        if error.retryable is not None:
            return not error.retryable
        if error.status_code is not None:
            return error.status_code in {400, 401, 403, 404, 422}
    return False


async def generate_stream(
    session: Session,
    *,
    user_id: int,
    messages: list[dict[str, str]],
    model_tier: str = "standard",
    temperature: float = 0.3,
    agent_run: Optional[AgentRun] = None,
    timeout: float = STREAM_TIMEOUT,
) -> AsyncIterator[dict[str, Any]]:
    """统一流式生成。

    产出事件字典：
    - ``{"type": "reasoning", "text": "..."}`` 推理模型的思考过程（可选用）；
    - ``{"type": "delta", "text": "..."}`` 增量文本；
    - ``{"type": "done", "result": LLMResult}`` 正常结束；
    - ``{"type": "degraded", "result": DegradedResult}`` 失败或无供应商。

    与非流式 ``generate`` 一致地逐个供应商尝试；区别在于**已经下发过 delta 后
    不再切换**（切换会让前端收到两段拼接的答案），此时直接降级。
    """
    try:
        providers = resolve_providers(session)
    except NoProviderConfigured as exc:
        yield {"type": "degraded", "result": DegradedResult(reason=str(exc))}
        return

    last_error: Optional[Exception] = None
    for provider in providers:
        model = provider.model_for(model_tier)
        payload = _chat_payload(provider, messages, model, temperature=temperature)
        payload["stream"] = True
        payload["stream_options"] = {"include_usage": True}
        # 只有运维显式配置时才要求思考过程；不支持该参数的上游不要设置，
        # 否则会直接 400。Sivan 的 deepseek-v4.1-flash 需要 medium 才会返回
        # reasoning_content，默认请求只返回正文。
        if settings.llm_reasoning_effort:
            payload["reasoning_effort"] = settings.llm_reasoning_effort
        url = f"{provider.base_url}/chat/completions"

        parts: list[str] = []
        reasoning_emitted = False
        prompt_tokens = 0
        completion_tokens = 0
        try:
            async with _client(timeout) as client:
                async with client.stream("POST", url, headers=_headers(provider), json=payload) as response:
                    if response.status_code >= 400:
                        body = (await response.aread()).decode("utf-8", "ignore")[:500]
                        raise LLMCallError(f"LLM 返回 {response.status_code}: {body}", status_code=response.status_code)
                    async for raw_line in response.aiter_lines():
                        line = raw_line.strip()
                        if not line or not line.startswith("data:"):
                            continue
                        data_str = line[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data_str)
                        except json.JSONDecodeError:
                            continue
                        usage = chunk.get("usage") or {}
                        if usage:
                            prompt_tokens = int(usage.get("prompt_tokens") or prompt_tokens)
                            completion_tokens = int(usage.get("completion_tokens") or completion_tokens)
                        for choice in chunk.get("choices") or []:
                            delta = choice.get("delta") or {}
                            # 推理模型会先吐 reasoning_content（部分实现叫 reasoning），
                            # 再吐最终答案。两者分开下发，前端才能实时展示"思考过程"。
                            reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                            if isinstance(reasoning, str) and reasoning:
                                reasoning_emitted = True
                                yield {"type": "reasoning", "text": reasoning}
                            text = delta.get("content")
                            if isinstance(text, str) and text:
                                parts.append(text)
                                yield {"type": "delta", "text": text}
        except (httpx.HTTPError, LLMCallError, ValueError, ImportError, OSError) as exc:
            logger.warning("LLM 流式调用失败（provider=%s）：%s", provider.name, exc)
            last_error = exc
            if parts or reasoning_emitted:
                # 已经吐过任何内容（正文或思考），换供应商会让前端收到两段拼接，只能降级
                yield {
                    "type": "degraded",
                    "result": DegradedResult(
                        reason=f"LLM 流式调用中断：{exc}",
                        model=model,
                        provider_id=provider.provider_id,
                    ),
                }
                return
            continue

        text = "".join(parts)
        if (prompt_tokens == 0 and completion_tokens == 0) and text.strip():
            # 上游未回传 usage：按内容估算，并明确记录日志
            prompt_tokens = estimate_tokens("".join(m.get("content", "") for m in messages))
            completion_tokens = estimate_tokens(text)
            logger.info(
                "上游未返回 usage，已按内容估算：prompt≈%d completion≈%d",
                prompt_tokens,
                completion_tokens,
            )
        if not text.strip():
            last_error = LLMCallError("LLM 流式返回空内容")
            if reasoning_emitted:
                # 思考过程已经发给前端，换供应商会重复一段 reasoning。
                yield {
                    "type": "degraded",
                    "result": DegradedResult(
                        reason="LLM 流式返回空内容（已下发思考过程，不再切换供应商）",
                        model=model,
                        provider_id=provider.provider_id,
                    ),
                }
                return
            logger.warning("LLM 流式返回空内容（provider=%s），尝试下一个", provider.name)
            continue

        result = LLMResult(
            text=text,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_usd=compute_cost(provider, prompt_tokens, completion_tokens),
            provider_id=provider.provider_id,
        )
        _record_usage(
            session,
            user_id=user_id,
            provider=provider,
            model=model,
            result=result,
            agent_run=agent_run,
        )
        yield {"type": "done", "result": result}
        return

    yield {
        "type": "degraded",
        "result": DegradedResult(
            reason=f"LLM 流式调用失败：{last_error or '没有可用供应商'}",
            model=provider.model_for(model_tier) if providers else "",
            provider_id=providers[0].provider_id if providers else None,
        ),
    }


async def test_connectivity(session: Session, provider_row: LLMProvider) -> bool:
    """真实发一次最小请求，把结果写回 ``last_check_*`` 并返回是否成功。"""
    started = time.monotonic()
    ok = False
    error: Optional[str] = None
    model = provider_row.model_standard or provider_row.model_fast or _ENV_DEFAULT_MODELS["standard"]
    try:
        api_key = decrypt_secret(provider_row.api_key_encrypted)
        provider = ProviderConfig(
            name=provider_row.name,
            base_url=provider_row.base_url.rstrip("/"),
            api_key=api_key,
            model_fast=provider_row.model_fast,
            model_standard=provider_row.model_standard,
            model_pro=provider_row.model_pro,
            provider_id=provider_row.id,
        )
        payload = _chat_payload(
            provider,
            [{"role": "user", "content": "ping"}],
            model,
            temperature=0.0,
            max_tokens=8,
        )
        data = await _post_chat(provider, payload, timeout=20.0)
        ok = bool(data.get("choices"))
        if not ok:
            error = "响应缺少 choices"
    except (SecretDecryptError, httpx.HTTPError, LLMCallError, ValueError) as exc:
        error = str(exc)[:900]

    provider_row.last_check_at = utcnow()
    provider_row.last_check_ok = ok
    provider_row.last_check_error = None if ok else (error or "未知错误")
    provider_row.updated_at = utcnow()
    session.add(provider_row)
    session.commit()
    logger.info(
        "供应商 %s 连通性测试：%s（耗时 %.2fs）",
        provider_row.id,
        "成功" if ok else "失败",
        time.monotonic() - started,
    )
    return ok


async def embed_texts(provider: ProviderConfig, texts: list[str]) -> Optional[list[list[float]]]:
    """调用 OpenAI 兼容 ``/embeddings``；失败返回 None（由调用方回退）。"""
    if not texts:
        return []
    url = f"{provider.base_url}/embeddings"
    headers = {"Content-Type": "application/json"}
    if provider.api_key:
        headers["Authorization"] = f"Bearer {provider.api_key}"
    payload = {"model": provider.embedding_model, "input": texts}
    try:
        async with _client(20.0) as client:
            response = await client.post(url, headers=headers, json=payload)
        if response.status_code >= 400:
            logger.debug("嵌入接口返回 %s，回退纯词法检索", response.status_code)
            return None
        data = response.json()
        items = sorted(data.get("data") or [], key=lambda item: item.get("index", 0))
        vectors = [item.get("embedding") for item in items]
        if any(not isinstance(vec, list) for vec in vectors):
            return None
        return vectors
    except (httpx.HTTPError, ValueError, KeyError, ImportError, OSError) as exc:
        logger.debug("向量重排失败，回退纯词法检索：%s", exc)
        return None


__all__ = [
    "DegradedResult",
    "LLMCallError",
    "LLMResult",
    "NoProviderConfigured",
    "ProviderConfig",
    "compute_cost",
    "embed_texts",
    "estimate_tokens",
    "generate",
    "generate_stream",
    "resolve_provider",
    "test_connectivity",
]

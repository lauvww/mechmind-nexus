use std::env;
use std::sync::Arc;
use std::time::Duration;

use axum::extract::State;
use axum::routing::{get, patch, post};
use axum::{Json, Router};
use futures_util::StreamExt;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sqlx::SqlitePool;
use tokio::sync::mpsc;

use crate::app::AppState;
use crate::auth::tokens::AuthUser;
use crate::config::{Config, LLM_KEY_ENV_PREFIX};
use crate::error::{ApiError, ApiJson, ApiResult};

#[derive(Clone, Debug, Serialize, sqlx::FromRow)]
pub struct ProviderRow {
    pub id: i64,
    pub name: String,
    pub base_url: String,
    pub key_env: String,
    pub model_standard: String,
    pub model_pro: String,
    pub priority: i64,
    pub is_enabled: bool,
    pub is_default: bool,
    pub input_price_per_million: f64,
    pub output_price_per_million: f64,
    pub created_at: String,
    pub updated_at: String,
}

#[derive(Clone, Debug)]
pub struct ProviderConfig {
    pub id: i64,
    pub name: String,
    pub base_url: String,
    pub key: String,
    pub model: String,
    pub model_pro: String,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ChatMessage {
    pub role: String,
    pub content: String,
}

#[derive(Clone, Debug, Default, Serialize)]
pub struct LlmUsage {
    pub prompt_tokens: i64,
    pub completion_tokens: i64,
}

#[derive(Clone, Debug, Serialize)]
pub struct LlmResponse {
    pub content: String,
    pub reasoning: String,
    pub model: String,
    pub provider_id: i64,
    pub usage: LlmUsage,
}

#[derive(Clone, Debug)]
pub enum LlmStreamEvent {
    Delta {
        content: String,
        reasoning: String,
    },
    Done {
        model: String,
        provider_id: i64,
        usage: LlmUsage,
    },
}

pub struct LlmClient {
    pub config: Arc<Config>,
    pub http: reqwest::Client,
}

fn is_retryable_status(status: reqwest::StatusCode) -> bool {
    status == reqwest::StatusCode::TOO_MANY_REQUESTS
        || status == reqwest::StatusCode::REQUEST_TIMEOUT
        || status.is_server_error()
}

/// Parse an SSE chat completion stream into the concatenated content,
/// reasoning and usage (used when a gateway forces SSE for non-stream calls).
fn parse_sse_complete(body: &str) -> ApiResult<(String, String, LlmUsage)> {
    let mut content = String::new();
    let mut reasoning = String::new();
    let mut usage = LlmUsage::default();
    for line in body.lines() {
        let line = line.trim();
        let Some(data) = line.strip_prefix("data:") else {
            continue;
        };
        let data = data.trim();
        if data.is_empty() || data == "[DONE]" {
            continue;
        }
        let Ok(value) = serde_json::from_str::<Value>(data) else {
            continue;
        };
        if let Some(error) = value.get("error") {
            return Err(ApiError::service_unavailable(format!(
                "LLM 返回错误：{error}"
            )));
        }
        if let Some(u) = value.get("usage") {
            if let Some(v) = u.get("prompt_tokens").and_then(|v| v.as_i64()) {
                usage.prompt_tokens = v;
            }
            if let Some(v) = u.get("completion_tokens").and_then(|v| v.as_i64()) {
                usage.completion_tokens = v;
            }
        }
        if let Some(delta) = value.pointer("/choices/0/delta") {
            if let Some(text) = delta.get("content").and_then(|v| v.as_str()) {
                content.push_str(text);
            }
            let r = delta
                .get("reasoning_content")
                .or_else(|| delta.get("reasoning"))
                .and_then(|v| v.as_str())
                .unwrap_or("");
            reasoning.push_str(r);
        }
        if let Some(message) = value.pointer("/choices/0/message") {
            if let Some(text) = message.get("content").and_then(|v| v.as_str()) {
                content.push_str(text);
            }
            let r = message
                .get("reasoning_content")
                .or_else(|| message.get("reasoning"))
                .and_then(|v| v.as_str())
                .unwrap_or("");
            reasoning.push_str(r);
        }
    }
    Ok((content, reasoning, usage))
}

impl LlmClient {
    pub fn new(config: Arc<Config>) -> Self {
        let http = reqwest::Client::builder()
            .timeout(Duration::from_secs(config.llm_timeout_seconds.max(5)))
            .build()
            .unwrap_or_else(|_| reqwest::Client::new());
        Self { config, http }
    }

    /// All usable enabled providers in preference order (default first, then priority).
    async fn enabled_providers(&self, pool: &SqlitePool) -> ApiResult<Vec<ProviderRow>> {
        let rows: Vec<ProviderRow> = sqlx::query_as(
            "SELECT id, name, base_url, key_env, model_standard, model_pro, priority, CAST(is_enabled AS INTEGER) != 0 AS is_enabled, CAST(is_default AS INTEGER) != 0 AS is_default, input_price_per_million, output_price_per_million, created_at, updated_at \
             FROM llm_providers WHERE is_enabled = 1 ORDER BY is_default DESC, priority DESC, id ASC",
        )
        .fetch_all(pool)
        .await?;
        Ok(rows)
    }

    fn provider_config(&self, row: &ProviderRow, prefer_pro: bool) -> ApiResult<ProviderConfig> {
        let key = self.read_key(&row.key_env)?;
        let model = if prefer_pro && !row.model_pro.trim().is_empty() {
            row.model_pro.clone()
        } else {
            row.model_standard.clone()
        };
        if model.trim().is_empty() {
            return Err(ApiError::service_unavailable("LLM 供应商未配置可用模型"));
        }
        Ok(ProviderConfig {
            id: row.id,
            name: row.name.clone(),
            base_url: row.base_url.trim_end_matches('/').to_string(),
            key,
            model,
            model_pro: row.model_pro.clone(),
        })
    }

    pub async fn resolve_provider(
        &self,
        pool: &SqlitePool,
        prefer_pro: bool,
    ) -> ApiResult<ProviderConfig> {
        let rows = self.enabled_providers(pool).await?;
        let Some(first) = rows.first() else {
            return Err(ApiError::service_unavailable(
                "未配置可用的大语言模型供应商",
            ));
        };
        self.provider_config(first, prefer_pro)
    }

    /// Send one request to a specific provider (used by the admin "test" action).
    pub async fn send_chat(
        &self,
        provider: &ProviderConfig,
        messages: &[ChatMessage],
        stream: bool,
        max_tokens: Option<u32>,
    ) -> ApiResult<reqwest::Response> {
        let url = format!("{}/chat/completions", provider.base_url);
        let mut body = json!({
            "model": provider.model,
            "messages": messages,
            "stream": stream,
        });
        if let Some(max_tokens) = max_tokens {
            body["max_tokens"] = json!(max_tokens);
        }
        self.http
            .post(&url)
            .bearer_auth(&provider.key)
            .json(&body)
            .timeout(Duration::from_secs(self.config.llm_timeout_seconds.max(5)))
            .send()
            .await
            .map_err(|e| ApiError::service_unavailable(format!("LLM 请求失败：{e}")))
    }

    /// Try providers in preference order: each provider is attempted with its
    /// own retry budget; the next provider is tried when the current one fails
    /// with a retryable error or is not usable (missing key/model).
    async fn send_chat_failover(
        &self,
        pool: &SqlitePool,
        messages: &[ChatMessage],
        stream: bool,
        max_tokens: Option<u32>,
        prefer_pro: bool,
    ) -> ApiResult<(ProviderConfig, reqwest::Response)> {
        let rows = self.enabled_providers(pool).await?;
        if rows.is_empty() {
            return Err(ApiError::service_unavailable(
                "未配置可用的大语言模型供应商",
            ));
        }
        let attempts = self.config.llm_max_retries.saturating_add(1);
        let mut last_error: Option<String> = None;
        let mut tried = 0usize;
        for row in &rows {
            let provider = match self.provider_config(row, prefer_pro) {
                Ok(provider) => provider,
                Err(err) => {
                    last_error = Some(format!("{}：{}", row.name, err.message));
                    continue;
                }
            };
            tried += 1;
            let url = format!("{}/chat/completions", provider.base_url);
            let mut body = json!({
                "model": provider.model,
                "messages": messages,
                "stream": stream,
            });
            if let Some(max_tokens) = max_tokens {
                body["max_tokens"] = json!(max_tokens);
            }
            for attempt in 0..attempts {
                let request = self
                    .http
                    .post(&url)
                    .bearer_auth(&provider.key)
                    .json(&body)
                    .timeout(Duration::from_secs(self.config.llm_timeout_seconds.max(5)));
                match request.send().await {
                    Ok(resp) => {
                        let status = resp.status();
                        if status.is_success() {
                            return Ok((provider, resp));
                        }
                        let retryable = is_retryable_status(status);
                        let text = resp.text().await.unwrap_or_default();
                        let brief = text.chars().take(300).collect::<String>();
                        last_error = Some(format!(
                            "{}：LLM 请求失败（HTTP {status}）：{brief}",
                            provider.name
                        ));
                        if !retryable {
                            break;
                        }
                    }
                    Err(err) => {
                        let retryable = err.is_timeout() || err.is_connect() || err.is_request();
                        last_error = Some(format!("{}：LLM 请求失败：{err}", provider.name));
                        if !retryable {
                            break;
                        }
                    }
                }
                if attempt + 1 < attempts {
                    tokio::time::sleep(Duration::from_millis(300 * (attempt as u64 + 1))).await;
                }
            }
        }
        let suffix = if tried > 1 {
            format!("（已尝试 {tried} 个供应商）")
        } else {
            String::new()
        };
        Err(ApiError::service_unavailable(format!(
            "{}{suffix}",
            last_error.unwrap_or_else(|| "LLM 服务不可用".into())
        )))
    }

    pub fn read_key(&self, key_env: &str) -> ApiResult<String> {
        if !key_env.starts_with(LLM_KEY_ENV_PREFIX) || key_env.len() <= LLM_KEY_ENV_PREFIX.len() {
            return Err(ApiError::unprocessable(format!(
                "key_env 必须以 {LLM_KEY_ENV_PREFIX} 开头"
            )));
        }
        let key = env::var(key_env)
            .ok()
            .filter(|v| !v.trim().is_empty())
            .ok_or_else(|| {
                ApiError::service_unavailable(format!("环境变量 {key_env} 未设置 API Key"))
            })?;
        Ok(key)
    }

    pub async fn complete(
        &self,
        pool: &SqlitePool,
        messages: &[ChatMessage],
        max_tokens: Option<u32>,
    ) -> ApiResult<LlmResponse> {
        let (provider, resp) = self
            .send_chat_failover(pool, messages, false, max_tokens, false)
            .await?;
        // Some OpenAI-compatible gateways always answer with SSE even when
        // `stream: false`; accept both JSON and SSE bodies for non-stream calls.
        let content_type = resp
            .headers()
            .get(reqwest::header::CONTENT_TYPE)
            .and_then(|v| v.to_str().ok())
            .unwrap_or("")
            .to_ascii_lowercase();
        let body = resp
            .text()
            .await
            .map_err(|e| ApiError::service_unavailable(format!("读取 LLM 响应失败：{e}")))?;
        let trimmed = body.trim_start();
        let (content, reasoning, usage) =
            if content_type.contains("text/event-stream") || trimmed.starts_with("data:") {
                parse_sse_complete(&body)?
            } else {
                let payload: Value = serde_json::from_str(&body).map_err(|e| {
                    ApiError::service_unavailable(format!("LLM 响应不是合法 JSON：{e}"))
                })?;
                if let Some(error) = payload.get("error") {
                    return Err(ApiError::service_unavailable(format!(
                        "LLM 返回错误：{}",
                        error
                    )));
                }
                let choice = payload.pointer("/choices/0/message").ok_or_else(|| {
                    ApiError::service_unavailable("LLM 响应缺少 choices[0].message")
                })?;
                let content = choice
                    .get("content")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string();
                let reasoning = choice
                    .get("reasoning_content")
                    .or_else(|| choice.get("reasoning"))
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string();
                let usage = LlmUsage {
                    prompt_tokens: payload
                        .pointer("/usage/prompt_tokens")
                        .and_then(|v| v.as_i64())
                        .unwrap_or(0),
                    completion_tokens: payload
                        .pointer("/usage/completion_tokens")
                        .and_then(|v| v.as_i64())
                        .unwrap_or(0),
                };
                (content, reasoning, usage)
            };
        if content.trim().is_empty() {
            return Err(ApiError::service_unavailable("LLM 返回空内容"));
        }
        Ok(LlmResponse {
            content,
            reasoning,
            model: provider.model.clone(),
            provider_id: provider.id,
            usage,
        })
    }

    /// Spawn a streaming task. Retries only before any token has been emitted.
    pub async fn stream_chat(
        &self,
        pool: &SqlitePool,
        messages: Vec<ChatMessage>,
        max_tokens: Option<u32>,
    ) -> ApiResult<mpsc::Receiver<ApiResult<LlmStreamEvent>>> {
        let http = self.http.clone();
        let timeout_seconds = self.config.llm_timeout_seconds.max(5);
        let attempts = self.config.llm_max_retries.saturating_add(1);
        let rows = self.enabled_providers(pool).await?;
        if rows.is_empty() {
            return Err(ApiError::service_unavailable(
                "未配置可用的大语言模型供应商",
            ));
        }
        let mut providers: Vec<ProviderConfig> = Vec::new();
        let mut config_errors: Vec<String> = Vec::new();
        for row in &rows {
            match self.provider_config(row, false) {
                Ok(provider) => providers.push(provider),
                Err(err) => config_errors.push(format!("{}：{}", row.name, err.message)),
            }
        }
        if providers.is_empty() {
            return Err(ApiError::service_unavailable(config_errors.join("；")));
        }
        let (tx, rx) = mpsc::channel::<ApiResult<LlmStreamEvent>>(64);
        tokio::spawn(async move {
            let mut response: Option<(ProviderConfig, reqwest::Response)> = None;
            let mut last_error = String::new();
            'providers: for provider in &providers {
                let url = format!("{}/chat/completions", provider.base_url);
                let mut body = json!({
                    "model": provider.model,
                    "messages": messages,
                    "stream": true,
                });
                if let Some(m) = max_tokens {
                    body["max_tokens"] = json!(m);
                }
                for attempt in 0..attempts {
                    let req = http
                        .post(&url)
                        .bearer_auth(&provider.key)
                        .json(&body)
                        .timeout(Duration::from_secs(timeout_seconds));
                    match req.send().await {
                        Ok(resp) => {
                            let status = resp.status();
                            if status.is_success() {
                                response = Some((provider.clone(), resp));
                                break 'providers;
                            }
                            let retryable = is_retryable_status(status);
                            let text = resp.text().await.unwrap_or_default();
                            last_error = format!(
                                "{}：LLM 请求失败（HTTP {status}）：{}",
                                provider.name,
                                text.chars().take(300).collect::<String>()
                            );
                            if !retryable {
                                break;
                            }
                        }
                        Err(err) => {
                            let retryable =
                                err.is_timeout() || err.is_connect() || err.is_request();
                            last_error = format!("{}：LLM 请求失败：{err}", provider.name);
                            if !retryable {
                                break;
                            }
                        }
                    }
                    if attempt + 1 < attempts {
                        tokio::time::sleep(Duration::from_millis(300 * (attempt as u64 + 1))).await;
                    }
                }
            }
            let Some((provider, resp)) = response else {
                let _ = tx
                    .send(Err(ApiError::service_unavailable(last_error)))
                    .await;
                return;
            };
            let content_type = resp
                .headers()
                .get(reqwest::header::CONTENT_TYPE)
                .and_then(|v| v.to_str().ok())
                .unwrap_or("")
                .to_ascii_lowercase();
            if !content_type.contains("text/event-stream") {
                // A standard JSON response is accepted as a single complete answer, but SSE parsing is never mixed in.
                let payload: Value = match resp.json().await {
                    Ok(v) => v,
                    Err(e) => {
                        let _ = tx
                            .send(Err(ApiError::service_unavailable(format!(
                                "LLM 响应解析失败：{e}"
                            ))))
                            .await;
                        return;
                    }
                };
                if let Some(error) = payload.get("error") {
                    let _ = tx
                        .send(Err(ApiError::service_unavailable(format!(
                            "LLM 返回错误：{error}"
                        ))))
                        .await;
                    return;
                }
                let content = payload
                    .pointer("/choices/0/message/content")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string();
                let reasoning = payload
                    .pointer("/choices/0/message/reasoning_content")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string();
                if !content.is_empty() || !reasoning.is_empty() {
                    if tx
                        .send(Ok(LlmStreamEvent::Delta { content, reasoning }))
                        .await
                        .is_err()
                    {
                        return;
                    }
                }
                let usage = LlmUsage {
                    prompt_tokens: payload
                        .pointer("/usage/prompt_tokens")
                        .and_then(|v| v.as_i64())
                        .unwrap_or(0),
                    completion_tokens: payload
                        .pointer("/usage/completion_tokens")
                        .and_then(|v| v.as_i64())
                        .unwrap_or(0),
                };
                let _ = tx
                    .send(Ok(LlmStreamEvent::Done {
                        model: provider.model.clone(),
                        provider_id: provider.id,
                        usage,
                    }))
                    .await;
                return;
            }
            let mut stream = resp.bytes_stream();
            let mut buffer = String::new();
            let mut usage = LlmUsage::default();
            let mut done_sent = false;
            while let Some(chunk) = stream.next().await {
                let bytes = match chunk {
                    Ok(b) => b,
                    Err(e) => {
                        let _ = tx
                            .send(Err(ApiError::service_unavailable(format!(
                                "LLM 流读取失败：{e}"
                            ))))
                            .await;
                        return;
                    }
                };
                buffer.push_str(&String::from_utf8_lossy(&bytes));
                while let Some(pos) = buffer.find('\n') {
                    let line = buffer[..pos].trim().to_string();
                    buffer.drain(..=pos);
                    let Some(data) = line.strip_prefix("data:") else {
                        continue;
                    };
                    let data = data.trim();
                    if data.is_empty() {
                        continue;
                    }
                    if data == "[DONE]" {
                        if tx
                            .send(Ok(LlmStreamEvent::Done {
                                model: provider.model.clone(),
                                provider_id: provider.id,
                                usage: usage.clone(),
                            }))
                            .await
                            .is_err()
                        {
                            return;
                        }
                        done_sent = true;
                        continue;
                    }
                    let Ok(value) = serde_json::from_str::<Value>(data) else {
                        continue;
                    };
                    if let Some(error) = value.get("error") {
                        let _ = tx
                            .send(Err(ApiError::service_unavailable(format!(
                                "LLM 流返回错误：{error}"
                            ))))
                            .await;
                        return;
                    }
                    if let Some(u) = value.get("usage") {
                        if let Some(v) = u.get("prompt_tokens").and_then(|v| v.as_i64()) {
                            usage.prompt_tokens = v;
                        }
                        if let Some(v) = u.get("completion_tokens").and_then(|v| v.as_i64()) {
                            usage.completion_tokens = v;
                        }
                    }
                    let delta = value.pointer("/choices/0/delta");
                    if let Some(delta) = delta {
                        let content = delta
                            .get("content")
                            .and_then(|v| v.as_str())
                            .unwrap_or("")
                            .to_string();
                        let reasoning = delta
                            .get("reasoning_content")
                            .or_else(|| delta.get("reasoning"))
                            .and_then(|v| v.as_str())
                            .unwrap_or("")
                            .to_string();
                        if !content.is_empty() || !reasoning.is_empty() {
                            if tx
                                .send(Ok(LlmStreamEvent::Delta { content, reasoning }))
                                .await
                                .is_err()
                            {
                                // Receiver dropped: stop reading and let the upstream response cancel.
                                return;
                            }
                        }
                    }
                }
            }
            if !done_sent {
                let _ = tx
                    .send(Ok(LlmStreamEvent::Done {
                        model: provider.model.clone(),
                        provider_id: provider.id,
                        usage,
                    }))
                    .await;
            }
        });
        Ok(rx)
    }
}

// ---------------------------------------------------------------------------
// Admin provider endpoints
// ---------------------------------------------------------------------------

pub fn admin_router() -> Router<AppState> {
    Router::new()
        .route(
            "/admin/llm/providers",
            get(list_providers).post(create_provider),
        )
        .route(
            "/admin/llm/providers/{id}",
            patch(update_provider).delete(delete_provider),
        )
        .route("/admin/llm/providers/{id}/test", post(test_provider))
        .route("/admin/llm/status", get(provider_status))
        .route("/admin/llm/usage", get(usage_report))
}

fn provider_payload(row: ProviderRow) -> Value {
    let key_set = env::var(&row.key_env)
        .ok()
        .map(|v| !v.trim().is_empty())
        .unwrap_or(false);
    json!({
        "id": row.id,
        "name": row.name,
        "base_url": row.base_url,
        "key_env": row.key_env,
        "api_key_set": key_set,
        "api_key_masked": if key_set { format!("环境变量 {}", row.key_env) } else { "未设置".to_string() },
        "model_standard": row.model_standard,
        "model_pro": row.model_pro,
        "priority": row.priority,
        "input_price_per_mtok": row.input_price_per_million,
        "output_price_per_mtok": row.output_price_per_million,
        "is_enabled": row.is_enabled,
        "is_default": row.is_default,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    })
}

async fn fetch_provider(pool: &SqlitePool, id: i64) -> ApiResult<ProviderRow> {
    sqlx::query_as::<_, ProviderRow>(
        "SELECT id, name, base_url, key_env, model_standard, model_pro, priority, CAST(is_enabled AS INTEGER) != 0 AS is_enabled, CAST(is_default AS INTEGER) != 0 AS is_default, input_price_per_million, output_price_per_million, created_at, updated_at FROM llm_providers WHERE id = ?",
    )
    .bind(id)
    .fetch_optional(pool)
    .await?
    .ok_or_else(|| ApiError::not_found("LLM 供应商不存在"))
}

async fn list_providers(State(state): State<AppState>, user: AuthUser) -> ApiResult<Json<Value>> {
    user.require_admin()?;
    let rows: Vec<ProviderRow> = sqlx::query_as(
        "SELECT id, name, base_url, key_env, model_standard, model_pro, priority, CAST(is_enabled AS INTEGER) != 0 AS is_enabled, CAST(is_default AS INTEGER) != 0 AS is_default, input_price_per_million, output_price_per_million, created_at, updated_at FROM llm_providers ORDER BY is_default DESC, priority DESC, id",
    )
    .fetch_all(&state.db)
    .await?;
    let providers: Vec<Value> = rows.into_iter().map(provider_payload).collect();
    Ok(Json(
        json!({"count": providers.len(), "providers": providers}),
    ))
}

#[derive(Deserialize)]
struct ProviderInput {
    name: String,
    base_url: String,
    key_env: Option<String>,
    model_standard: Option<String>,
    model_pro: Option<String>,
    priority: Option<i64>,
    input_price_per_mtok: Option<f64>,
    output_price_per_mtok: Option<f64>,
    is_enabled: Option<bool>,
    is_default: Option<bool>,
}

fn validate_key_env(key_env: &str) -> ApiResult<()> {
    if !key_env.starts_with(LLM_KEY_ENV_PREFIX) || key_env.len() <= LLM_KEY_ENV_PREFIX.len() {
        return Err(ApiError::unprocessable(format!(
            "key_env 必须以 {LLM_KEY_ENV_PREFIX} 开头"
        )));
    }
    if !key_env
        .chars()
        .all(|c| c.is_ascii_uppercase() || c.is_ascii_digit() || c == '_')
    {
        return Err(ApiError::unprocessable(
            "key_env 只能包含大写字母、数字和下划线",
        ));
    }
    Ok(())
}

async fn create_provider(
    State(state): State<AppState>,
    user: AuthUser,
    ApiJson(input): ApiJson<ProviderInput>,
) -> ApiResult<Json<Value>> {
    user.require_admin()?;
    if input.name.trim().is_empty() || !input.base_url.starts_with("http") {
        return Err(ApiError::unprocessable("供应商名称和 base_url 必填"));
    }
    let key_env = input.key_env.unwrap_or_default();
    validate_key_env(&key_env)?;
    let model = input.model_standard.unwrap_or_default();
    if model.trim().is_empty() {
        return Err(ApiError::unprocessable("model_standard 必填"));
    }
    let now = crate::db::now_iso();
    let mut tx = state.db.begin().await?;
    if input.is_default.unwrap_or(false) {
        sqlx::query("UPDATE llm_providers SET is_default = 0")
            .execute(&mut *tx)
            .await?;
    }
    let res = sqlx::query(
        "INSERT INTO llm_providers(name, base_url, key_env, model_standard, model_pro, priority, is_enabled, is_default, input_price_per_million, output_price_per_million, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
    )
    .bind(input.name.trim())
    .bind(input.base_url.trim_end_matches('/'))
    .bind(&key_env)
    .bind(model.trim())
    .bind(input.model_pro.unwrap_or_default().trim())
    .bind(input.priority.unwrap_or(0))
    .bind(input.is_enabled.unwrap_or(true) as i64)
    .bind(input.is_default.unwrap_or(false) as i64)
    .bind(input.input_price_per_mtok.unwrap_or(0.0))
    .bind(input.output_price_per_mtok.unwrap_or(0.0))
    .bind(&now)
    .bind(&now)
    .execute(&mut *tx)
    .await?;
    tx.commit().await?;
    let row = fetch_provider(&state.db, res.last_insert_rowid()).await?;
    Ok(Json(provider_payload(row)))
}

async fn update_provider(
    State(state): State<AppState>,
    user: AuthUser,
    axum::extract::Path(id): axum::extract::Path<i64>,
    ApiJson(input): ApiJson<ProviderInput>,
) -> ApiResult<Json<Value>> {
    user.require_admin()?;
    let _ = fetch_provider(&state.db, id).await?;
    let mut tx = state.db.begin().await?;
    if input.is_default == Some(true) {
        sqlx::query("UPDATE llm_providers SET is_default = 0 WHERE id <> ?")
            .bind(id)
            .execute(&mut *tx)
            .await?;
    }
    if let Some(key_env) = input.key_env.as_deref() {
        validate_key_env(key_env)?;
        sqlx::query("UPDATE llm_providers SET key_env = ? WHERE id = ?")
            .bind(key_env)
            .bind(id)
            .execute(&mut *tx)
            .await?;
    }
    if !input.name.trim().is_empty() {
        sqlx::query("UPDATE llm_providers SET name = ? WHERE id = ?")
            .bind(input.name.trim())
            .bind(id)
            .execute(&mut *tx)
            .await?;
    }
    if input.base_url.starts_with("http") {
        sqlx::query("UPDATE llm_providers SET base_url = ? WHERE id = ?")
            .bind(input.base_url.trim_end_matches('/'))
            .bind(id)
            .execute(&mut *tx)
            .await?;
    }
    if let Some(v) = input.model_standard.as_deref() {
        if !v.trim().is_empty() {
            sqlx::query("UPDATE llm_providers SET model_standard = ? WHERE id = ?")
                .bind(v.trim())
                .bind(id)
                .execute(&mut *tx)
                .await?;
        }
    }
    if let Some(v) = input.model_pro.as_deref() {
        sqlx::query("UPDATE llm_providers SET model_pro = ? WHERE id = ?")
            .bind(v.trim())
            .bind(id)
            .execute(&mut *tx)
            .await?;
    }
    if let Some(v) = input.priority {
        sqlx::query("UPDATE llm_providers SET priority = ? WHERE id = ?")
            .bind(v)
            .bind(id)
            .execute(&mut *tx)
            .await?;
    }
    if let Some(v) = input.input_price_per_mtok {
        sqlx::query("UPDATE llm_providers SET input_price_per_million = ? WHERE id = ?")
            .bind(v)
            .bind(id)
            .execute(&mut *tx)
            .await?;
    }
    if let Some(v) = input.output_price_per_mtok {
        sqlx::query("UPDATE llm_providers SET output_price_per_million = ? WHERE id = ?")
            .bind(v)
            .bind(id)
            .execute(&mut *tx)
            .await?;
    }
    if let Some(v) = input.is_enabled {
        sqlx::query("UPDATE llm_providers SET is_enabled = ? WHERE id = ?")
            .bind(v as i64)
            .bind(id)
            .execute(&mut *tx)
            .await?;
    }
    if let Some(v) = input.is_default {
        sqlx::query("UPDATE llm_providers SET is_default = ? WHERE id = ?")
            .bind(v as i64)
            .bind(id)
            .execute(&mut *tx)
            .await?;
    }
    sqlx::query("UPDATE llm_providers SET updated_at = ? WHERE id = ?")
        .bind(crate::db::now_iso())
        .bind(id)
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(Json(provider_payload(fetch_provider(&state.db, id).await?)))
}

async fn delete_provider(
    State(state): State<AppState>,
    user: AuthUser,
    axum::extract::Path(id): axum::extract::Path<i64>,
) -> ApiResult<Json<Value>> {
    user.require_admin()?;
    let _ = fetch_provider(&state.db, id).await?;
    sqlx::query("DELETE FROM llm_providers WHERE id = ?")
        .bind(id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({"ok": true})))
}

async fn test_provider(
    State(state): State<AppState>,
    user: AuthUser,
    axum::extract::Path(id): axum::extract::Path<i64>,
) -> ApiResult<Json<Value>> {
    user.require_admin()?;
    let row = fetch_provider(&state.db, id).await?;
    let result = async {
        let key = state.llm.read_key(&row.key_env)?;
        let provider = ProviderConfig {
            id: row.id,
            name: row.name.clone(),
            base_url: row.base_url.trim_end_matches('/').to_string(),
            key,
            model: row.model_standard.clone(),
            model_pro: row.model_pro.clone(),
        };
        let resp = state
            .llm
            .send_chat(
                &provider,
                &[ChatMessage {
                    role: "user".into(),
                    content: "ping".into(),
                }],
                false,
                Some(16),
            )
            .await?;
        let status = resp.status();
        if !status.is_success() {
            return Err(ApiError::service_unavailable(format!(
                "测试失败：HTTP {status}"
            )));
        }
        let content_type = resp
            .headers()
            .get(reqwest::header::CONTENT_TYPE)
            .and_then(|v| v.to_str().ok())
            .unwrap_or("")
            .to_ascii_lowercase();
        let body = resp
            .text()
            .await
            .map_err(|e| ApiError::service_unavailable(format!("响应无效：{e}")))?;
        if content_type.contains("text/event-stream") || body.trim_start().starts_with("data:") {
            let _ = parse_sse_complete(&body)?;
        } else {
            let payload: Value = serde_json::from_str(&body)
                .map_err(|e| ApiError::service_unavailable(format!("响应无效：{e}")))?;
            if payload.get("error").is_some() {
                return Err(ApiError::service_unavailable("供应商返回错误"));
            }
        }
        Ok::<(), ApiError>(())
    }
    .await;
    Ok(Json(match result {
        Ok(_) => json!({"ok": true, "error": null, "checked_at": crate::db::now_iso()}),
        Err(e) => json!({"ok": false, "error": e.message, "checked_at": crate::db::now_iso()}),
    }))
}

async fn provider_status(State(state): State<AppState>, user: AuthUser) -> ApiResult<Json<Value>> {
    user.require_admin()?;
    match state.llm.resolve_provider(&state.db, false).await {
        Ok(p) => Ok(Json(json!({
            "configured": true,
            "source": "database",
            "name": p.name,
            "base_url": p.base_url,
            "models": {"standard": p.model, "pro": p.model_pro},
        }))),
        Err(e) => Ok(Json(json!({"configured": false, "reason": e.message}))),
    }
}

async fn usage_report(
    State(state): State<AppState>,
    user: AuthUser,
    axum::extract::Query(params): axum::extract::Query<std::collections::HashMap<String, String>>,
) -> ApiResult<Json<Value>> {
    user.require_admin()?;
    let days: i64 = params
        .get("days")
        .and_then(|v| v.parse().ok())
        .unwrap_or(30)
        .clamp(1, 365);
    let rows: Vec<(String, String, i64, i64)> = sqlx::query_as(
        "SELECT substr(created_at, 1, 10) AS day, model, SUM(prompt_tokens), SUM(completion_tokens) FROM token_usage WHERE created_at >= datetime('now', ?) GROUP BY day, model ORDER BY day DESC",
    )
    .bind(format!("-{days} days"))
    .fetch_all(&state.db)
    .await?;
    let mut totals = (0i64, 0i64, 0i64);
    let mut by_day: std::collections::BTreeMap<String, (i64, i64, i64)> =
        std::collections::BTreeMap::new();
    let mut by_model: std::collections::BTreeMap<String, (i64, i64, i64)> =
        std::collections::BTreeMap::new();
    for (day, model, p, c) in rows {
        totals.0 += p;
        totals.1 += c;
        totals.2 += 1;
        let d = by_day.entry(day).or_default();
        d.0 += p;
        d.1 += c;
        d.2 += 1;
        let m = by_model.entry(model).or_default();
        m.0 += p;
        m.1 += c;
        m.2 += 1;
    }
    Ok(Json(json!({
        "totals": {"calls": totals.2, "prompt_tokens": totals.0, "completion_tokens": totals.1, "tokens": totals.0 + totals.1, "cost_usd": 0.0},
        "by_day": by_day.into_iter().map(|(date, (p,c,n))| json!({"date": date, "prompt_tokens": p, "completion_tokens": c, "cost_usd": 0.0, "calls": n})).collect::<Vec<_>>(),
        "by_model": by_model.into_iter().map(|(model, (p,c,n))| json!({"model": model, "prompt_tokens": p, "completion_tokens": c, "cost_usd": 0.0, "calls": n})).collect::<Vec<_>>(),
    })))
}

pub async fn record_usage(
    pool: &SqlitePool,
    user_id: i64,
    run_id: Option<i64>,
    provider_id: Option<i64>,
    model: &str,
    usage: &LlmUsage,
) {
    if usage.prompt_tokens == 0 && usage.completion_tokens == 0 {
        return;
    }
    let _ = sqlx::query(
        "INSERT INTO token_usage(user_id, agent_run_id, provider_id, model, prompt_tokens, completion_tokens, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
    )
    .bind(user_id)
    .bind(run_id)
    .bind(provider_id)
    .bind(model)
    .bind(usage.prompt_tokens)
    .bind(usage.completion_tokens)
    .bind(crate::db::now_iso())
    .execute(pool)
    .await;
}

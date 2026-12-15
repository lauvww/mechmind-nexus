use axum::extract::State;
use axum::Json;
use serde_json::{json, Map, Value};
use sqlx::SqlitePool;

use crate::app::AppState;
use crate::auth::tokens::AuthUser;
use crate::db::now_iso;
use crate::error::ApiResult;
use crate::infra::llm::{record_usage, ChatMessage};
use crate::learning::assessment::extract_json_object;

pub(crate) const PROFILE_DIMENSIONS: [&str; 6] = [
    "knowledge_base",
    "cognitive_style",
    "pace",
    "goal",
    "weaknesses",
    "interests",
];

const PROFILE_SYSTEM_PROMPT: &str = "你是一名学习分析专家。任务：从「学生这句话」里提取**学生明确说过的关于自己的信息**，严格返回 JSON，不要输出任何额外文字。\nJSON 字段（全部必填）：\n{\n  \"knowledge_base\": \"学生自述已掌握的先修知识；没说就空字符串\",\n  \"cognitive_style\": \"学生自述偏好的讲解方式（视觉/文字/动手/逻辑推导）；没说就空字符串\",\n  \"pace\": \"学生自述可投入的学习节奏与时间；没说就空字符串\",\n  \"goal\": \"学生自述的学习目标；没说就空字符串\",\n  \"weaknesses\": [\"学生自述的薄弱环节\"],\n  \"interests\": [\"学生自述的兴趣方向\"],\n  \"confidence\": {\"knowledge_base\": 0.0, \"cognitive_style\": 0.0, \"pace\": 0.0, \"goal\": 0.0, \"weaknesses\": 0.0, \"interests\": 0.0}\n}\n规则：\n1. 只记录学生**明确说过的关于自己**的信息。学生问的知识内容不属于个人信息。\n2. 学生只是提问（例如「齿轮的失效形式有哪些」）→ 六个字段全部留空、置信度全 0。\n3. 不得由提问内容推断学生的水平、薄弱点或兴趣；不得判断他掌握了什么；不得因为学生问了某道题就推断其薄弱或已掌握。\n4. 置信度 0~1：明确直述 0.7~0.9；只说了一部分 0.4~0.6；没有信息必须 0。\n5. 不要臆测，不要为了填满字段而编造。";

const MAX_UPDATE_RETRIES: usize = 3;

pub(crate) struct ProfileData {
    pub dimensions: Value,
    pub confidence: Value,
    pub revision: i64,
    pub updated_at: String,
}

fn default_dimensions() -> Value {
    json!({
        "knowledge_base": "",
        "cognitive_style": "",
        "pace": "",
        "goal": "",
        "weaknesses": [],
        "interests": [],
    })
}

fn default_confidence() -> Value {
    json!({
        "knowledge_base": 0.0,
        "cognitive_style": 0.0,
        "pace": 0.0,
        "goal": 0.0,
        "weaknesses": 0.0,
        "interests": 0.0,
    })
}

fn ensure_dimensions_shape(value: &Value) -> Value {
    let mut out = default_dimensions();
    let Some(src) = value.as_object() else {
        return out;
    };
    for dim in PROFILE_DIMENSIONS {
        if let Some(v) = src.get(dim) {
            if matches!(dim, "weaknesses" | "interests") {
                if let Some(items) = v.as_array() {
                    out[dim] = json!(items
                        .iter()
                        .filter_map(|x| x.as_str())
                        .map(|s| s.trim().to_string())
                        .filter(|s| !s.is_empty())
                        .collect::<Vec<_>>());
                } else if let Some(s) = v.as_str() {
                    out[dim] = json!(s
                        .split(|c: char| matches!(c, '、' | ',' | '，' | ';' | '；' | '\n'))
                        .map(|x| x.trim().to_string())
                        .filter(|x| !x.is_empty())
                        .collect::<Vec<_>>());
                }
            } else if let Some(s) = v.as_str() {
                out[dim] = json!(s.trim());
            } else if let Some(items) = v.as_array() {
                out[dim] = json!(items
                    .iter()
                    .filter_map(|x| x.as_str())
                    .map(|s| s.trim())
                    .filter(|s| !s.is_empty())
                    .collect::<Vec<_>>()
                    .join("、"));
            } else if v.is_null() {
                // keep default
            } else {
                out[dim] = json!(v.to_string());
            }
        }
    }
    out
}

fn ensure_confidence_shape(value: &Value) -> Value {
    let mut out = default_confidence();
    let Some(src) = value.as_object() else {
        return out;
    };
    for dim in PROFILE_DIMENSIONS {
        if let Some(v) = src.get(dim) {
            let number = v
                .as_f64()
                .or_else(|| v.as_str().and_then(|s| s.trim().parse::<f64>().ok()))
                .unwrap_or(0.0);
            let number = if number.is_finite() {
                number.clamp(0.0, 1.0)
            } else {
                0.0
            };
            out[dim] = json!((number * 10000.0).round() / 10000.0);
        }
    }
    out
}

pub(crate) async fn load_profile(
    pool: &SqlitePool,
    user_id: i64,
) -> ApiResult<Option<ProfileData>> {
    let row: Option<(String, String, i64, String)> = sqlx::query_as(
        "SELECT dimensions_json, confidence_json, revision, updated_at FROM learning_profiles WHERE user_id = ?",
    )
    .bind(user_id)
    .fetch_optional(pool)
    .await?;
    let Some((dims_json, conf_json, revision, updated_at)) = row else {
        return Ok(None);
    };
    let dims = serde_json::from_str::<Value>(&dims_json).unwrap_or_else(|_| default_dimensions());
    let conf = serde_json::from_str::<Value>(&conf_json).unwrap_or_else(|_| default_confidence());
    Ok(Some(ProfileData {
        dimensions: ensure_dimensions_shape(&dims),
        confidence: ensure_confidence_shape(&conf),
        revision,
        updated_at,
    }))
}

pub(crate) async fn profile_hint(pool: &SqlitePool, user_id: i64) -> ApiResult<String> {
    let Some(record) = load_profile(pool, user_id).await? else {
        return Ok(String::new());
    };
    let dims = record.dimensions.as_object().cloned().unwrap_or_default();
    if dims.values().all(|v| match v {
        Value::String(s) => s.trim().is_empty(),
        Value::Array(items) => items.is_empty(),
        _ => true,
    }) {
        return Ok(String::new());
    }
    let labels = [
        ("knowledge_base", "知识基础"),
        ("cognitive_style", "认知风格"),
        ("pace", "学习节奏"),
        ("goal", "学习目标"),
        ("weaknesses", "薄弱环节"),
        ("interests", "兴趣方向"),
    ];
    let mut lines = Vec::new();
    for (key, label) in labels {
        let raw = record.dimensions.get(key);
        let text = match raw {
            Some(Value::Array(items)) => items
                .iter()
                .filter_map(|v| v.as_str())
                .collect::<Vec<_>>()
                .join("、"),
            Some(Value::String(s)) => s.clone(),
            _ => String::new(),
        };
        let text = if text.trim().is_empty() {
            "（未采集）".to_string()
        } else {
            text.trim().to_string()
        };
        let score = record
            .confidence
            .get(key)
            .and_then(|v| v.as_f64())
            .unwrap_or(0.0);
        let flag = if score < 0.5 { "（低置信）" } else { "" };
        lines.push(format!("- {label}：{text}{flag}"));
    }
    Ok(lines.join("\n"))
}

fn validate_profile(payload: &Value) -> Result<Value, String> {
    let Some(obj) = payload.as_object() else {
        return Err("画像 JSON 顶层必须是对象".to_string());
    };
    let stringify = |key: &str| -> String {
        match obj.get(key) {
            Some(Value::Array(items)) => items
                .iter()
                .filter_map(|v| v.as_str())
                .map(|s| s.trim())
                .filter(|s| !s.is_empty())
                .collect::<Vec<_>>()
                .join("、"),
            Some(Value::String(s)) => s.trim().to_string(),
            Some(Value::Null) | None => String::new(),
            Some(other) => other.to_string(),
        }
    };
    let listify = |key: &str| -> Vec<String> {
        match obj.get(key) {
            Some(Value::Array(items)) => items
                .iter()
                .map(|v| match v {
                    Value::String(s) => s.trim().to_string(),
                    other => other.to_string(),
                })
                .filter(|s| !s.is_empty())
                .collect(),
            Some(Value::String(s)) => s
                .split(|c: char| matches!(c, '、' | ',' | '，' | ';' | '；' | '\n'))
                .map(|x| x.trim().to_string())
                .filter(|x| !x.is_empty())
                .collect(),
            Some(Value::Null) | None => Vec::new(),
            Some(other) => vec![other.to_string()],
        }
    };
    let mut out = Map::new();
    out.insert("knowledge_base".into(), json!(stringify("knowledge_base")));
    out.insert(
        "cognitive_style".into(),
        json!(stringify("cognitive_style")),
    );
    out.insert("pace".into(), json!(stringify("pace")));
    out.insert("goal".into(), json!(stringify("goal")));
    out.insert("weaknesses".into(), json!(listify("weaknesses")));
    out.insert("interests".into(), json!(listify("interests")));
    let mut confidence = Map::new();
    let conf_src = obj.get("confidence").and_then(|v| v.as_object());
    for dim in PROFILE_DIMENSIONS {
        let value = conf_src
            .and_then(|c| c.get(dim))
            .and_then(|v| {
                v.as_f64()
                    .or_else(|| v.as_str().and_then(|s| s.trim().parse::<f64>().ok()))
            })
            .unwrap_or(0.0);
        let value = if value.is_finite() {
            value.clamp(0.0, 1.0)
        } else {
            0.0
        };
        confidence.insert(dim.to_string(), json!((value * 10000.0).round() / 10000.0));
    }
    out.insert("confidence".into(), Value::Object(confidence));
    Ok(Value::Object(out))
}

fn has_signal(parsed: &Value) -> bool {
    let Some(obj) = parsed.as_object() else {
        return false;
    };
    let Some(conf) = obj.get("confidence").and_then(|v| v.as_object()) else {
        return false;
    };
    for dim in PROFILE_DIMENSIONS {
        let c = conf.get(dim).and_then(|v| v.as_f64()).unwrap_or(0.0);
        if c <= 0.0 {
            continue;
        }
        let has_value = match obj.get(dim) {
            Some(Value::Array(items)) => items
                .iter()
                .any(|v| v.as_str().map(|s| !s.trim().is_empty()).unwrap_or(false)),
            Some(Value::String(s)) => !s.trim().is_empty(),
            _ => false,
        };
        if has_value {
            return true;
        }
    }
    false
}

fn merge_dimensions(old: &Value, new: &Value) -> Value {
    let mut out = ensure_dimensions_shape(old);
    let Some(src) = new.as_object() else {
        return out;
    };
    for dim in PROFILE_DIMENSIONS {
        let Some(value) = src.get(dim) else { continue };
        if matches!(dim, "weaknesses" | "interests") {
            let mut merged: Vec<String> = Vec::new();
            if let Some(items) = out.get(dim).and_then(|v| v.as_array()) {
                for item in items {
                    if let Some(s) = item.as_str() {
                        if !s.trim().is_empty() && !merged.iter().any(|x| x == s.trim()) {
                            merged.push(s.trim().to_string());
                        }
                    }
                }
            }
            if let Some(items) = value.as_array() {
                for item in items {
                    if let Some(s) = item.as_str() {
                        let s = s.trim();
                        if !s.is_empty() && !merged.iter().any(|x| x == s) {
                            merged.push(s.to_string());
                        }
                    }
                }
            }
            out[dim] = json!(merged);
        } else if let Some(s) = value.as_str() {
            let s = s.trim();
            if !s.is_empty() {
                out[dim] = json!(s);
            }
        } else if !value.is_null() {
            out[dim] = value.clone();
        }
    }
    out
}

fn merge_confidence(old: &Value, incoming: &Value) -> Value {
    let mut out = ensure_confidence_shape(old);
    let old_obj = out.as_object().cloned().unwrap_or_default();
    let mut merged = Map::new();
    for dim in PROFILE_DIMENSIONS {
        let previous = old_obj.get(dim).and_then(|v| v.as_f64()).unwrap_or(0.0);
        let value = incoming.get(dim).and_then(|v| v.as_f64()).unwrap_or(0.0);
        let max = previous.max(value).clamp(0.0, 1.0);
        merged.insert(dim.to_string(), json!((max * 10000.0).round() / 10000.0));
    }
    out = Value::Object(merged);
    out
}

async fn persist_increment(state: &AppState, user_id: i64, parsed: &Value) -> ApiResult<()> {
    let incoming_conf = parsed
        .get("confidence")
        .cloned()
        .unwrap_or_else(default_confidence);
    for _ in 0..MAX_UPDATE_RETRIES {
        let existing: Option<(String, String, i64)> = sqlx::query_as(
            "SELECT dimensions_json, confidence_json, revision FROM learning_profiles WHERE user_id = ?",
        )
        .bind(user_id)
        .fetch_optional(&state.db)
        .await?;
        let now = now_iso();
        if let Some((dims_json, conf_json, revision)) = existing {
            let old_dims =
                serde_json::from_str::<Value>(&dims_json).unwrap_or_else(|_| default_dimensions());
            let old_conf =
                serde_json::from_str::<Value>(&conf_json).unwrap_or_else(|_| default_confidence());
            let dims = merge_dimensions(&old_dims, parsed);
            let conf = merge_confidence(&old_conf, &incoming_conf);
            let dims_str = serde_json::to_string(&dims).unwrap_or_else(|_| "{}".into());
            let conf_str = serde_json::to_string(&conf).unwrap_or_else(|_| "{}".into());
            let res = sqlx::query(
                "UPDATE learning_profiles SET dimensions_json = ?, confidence_json = ?, revision = revision + 1, updated_at = ? \
                 WHERE user_id = ? AND revision = ?",
            )
            .bind(&dims_str)
            .bind(&conf_str)
            .bind(&now)
            .bind(user_id)
            .bind(revision)
            .execute(&state.db)
            .await?;
            if res.rows_affected() == 1 {
                return Ok(());
            }
        } else {
            let dims = merge_dimensions(&default_dimensions(), parsed);
            let conf = merge_confidence(&default_confidence(), &incoming_conf);
            let dims_str = serde_json::to_string(&dims).unwrap_or_else(|_| "{}".into());
            let conf_str = serde_json::to_string(&conf).unwrap_or_else(|_| "{}".into());
            let res = sqlx::query(
                "INSERT INTO learning_profiles(user_id, dimensions_json, confidence_json, revision, updated_at) \
                 VALUES (?, ?, ?, 1, ?) ON CONFLICT(user_id) DO NOTHING",
            )
            .bind(user_id)
            .bind(&dims_str)
            .bind(&conf_str)
            .bind(&now)
            .execute(&state.db)
            .await?;
            if res.rows_affected() == 1 {
                return Ok(());
            }
        }
    }
    tracing::warn!(user_id, "学习画像并发更新冲突，放弃本次增量");
    Ok(())
}

async fn extract_and_persist(state: AppState, user_id: i64, text: String) {
    let body = text.trim().to_string();
    if body.is_empty() {
        return;
    }
    let existing = match load_profile(&state.db, user_id).await {
        Ok(v) => v,
        Err(_) => None,
    };
    let mut messages = vec![ChatMessage {
        role: "system".into(),
        content: PROFILE_SYSTEM_PROMPT.to_string(),
    }];
    if let Some(record) = &existing {
        if let Ok(hint) = profile_hint(&state.db, user_id).await {
            if !hint.is_empty() {
                messages.push(ChatMessage {
                    role: "system".into(),
                    content: format!("当前已知情况（仅供对照，不要重复记录）：\n{hint}"),
                });
            }
        }
        let _ = record;
    }
    messages.push(ChatMessage {
        role: "user".into(),
        content: format!("学生这句话：{body}"),
    });
    let resp = match state.llm.complete(&state.db, &messages, Some(800)).await {
        Ok(resp) => resp,
        Err(err) => {
            tracing::info!(user_id, error = %err.message, "画像抽取跳过：LLM 不可用");
            return;
        }
    };
    record_usage(
        &state.db,
        user_id,
        None,
        Some(resp.provider_id),
        &resp.model,
        &resp.usage,
    )
    .await;
    let payload = match extract_json_object(&resp.content) {
        Ok(value) => value,
        Err(reason) => {
            tracing::info!(user_id, reason = %reason, "画像抽取跳过：结构不合法");
            return;
        }
    };
    let parsed = match validate_profile(&payload) {
        Ok(value) => value,
        Err(reason) => {
            tracing::info!(user_id, reason = %reason, "画像抽取跳过：校验失败");
            return;
        }
    };
    if !has_signal(&parsed) {
        return;
    }
    if let Err(err) = persist_increment(&state, user_id, &parsed).await {
        tracing::warn!(user_id, error = %err.message, "学习画像写入失败");
    }
}

pub(crate) fn spawn_profile_extraction(state: AppState, user_id: i64, question: String) {
    if question.trim().is_empty() {
        return;
    }
    tokio::spawn(async move {
        extract_and_persist(state, user_id, question).await;
    });
}

pub(crate) async fn get_profile_handler(
    State(state): State<AppState>,
    user: AuthUser,
) -> ApiResult<Json<Value>> {
    match load_profile(&state.db, user.id).await? {
        None => Ok(Json(json!({
            "exists": false,
            "dimensions": default_dimensions(),
            "confidence": default_confidence(),
            "updated_at": null,
        }))),
        Some(record) => Ok(Json(json!({
            "exists": true,
            "dimensions": record.dimensions,
            "confidence": record.confidence,
            "revision": record.revision,
            "updated_at": record.updated_at,
        }))),
    }
}

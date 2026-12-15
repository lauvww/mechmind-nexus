use axum::extract::{Path, Query, State};
use axum::routing::get;
use axum::{Json, Router};
use serde_json::{json, Value};

use crate::app::AppState;
use crate::auth::tokens::AuthUser;
use crate::error::{ApiError, ApiResult};

#[derive(Debug, sqlx::FromRow)]
struct RunRow {
    id: i64,
    user_id: i64,
    user_name: Option<String>,
    user_email: Option<String>,
    run_type: String,
    status: String,
    question: String,
    answer: String,
    reasoning: String,
    citations_json: String,
    error: String,
    model: String,
    provider_id: Option<i64>,
    elapsed_ms: i64,
    created_at: String,
    completed_at: Option<String>,
    prompt_tokens: i64,
    completion_tokens: i64,
}

fn parse_citations(raw: &str) -> Value {
    serde_json::from_str(raw).unwrap_or_else(|_| json!([]))
}

fn run_json(row: RunRow, detail: bool) -> Value {
    let citations = parse_citations(&row.citations_json);
    let count = citations.as_array().map(|a| a.len()).unwrap_or(0);
    let mut obj = json!({
        "id": row.id,
        "user_id": row.user_id,
        "user_name": row.user_name,
        "user_email": row.user_email,
        "agent_type": row.run_type,
        "course_uuid": Value::Null,
        "status": row.status,
        "prompt_tokens": row.prompt_tokens,
        "completion_tokens": row.completion_tokens,
        "cost_usd": 0.0,
        "error": if row.error.is_empty() { Value::Null } else { json!(row.error) },
        "started_at": row.created_at,
        "finished_at": row.completed_at,
        "citation_count": count,
        "trace_steps": 0,
        "model": row.model,
        "provider_id": row.provider_id,
        "elapsed_ms": row.elapsed_ms,
    });
    if detail {
        obj["input"] = json!({"question": row.question});
        obj["output"] = json!({"answer": row.answer, "reasoning": row.reasoning});
        obj["citations"] = citations;
        obj["trace"] = json!([]);
    }
    obj
}

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/runs", get(list_runs))
        .route("/runs/{run_id}", get(get_run))
}

async fn list_runs(
    State(state): State<AppState>,
    user: AuthUser,
    Query(params): Query<std::collections::HashMap<String, String>>,
) -> ApiResult<Json<Value>> {
    let limit = params
        .get("limit")
        .and_then(|v| v.parse::<i64>().ok())
        .unwrap_or(50)
        .clamp(1, 200);
    let offset = params
        .get("offset")
        .and_then(|v| v.parse::<i64>().ok())
        .unwrap_or(0)
        .max(0);
    let scope_all = params.get("scope").map(|v| v == "all").unwrap_or(false) && user.is_admin();
    let agent_type = params.get("agent_type").filter(|v| !v.is_empty()).cloned();
    let status = params.get("status").filter(|v| !v.is_empty()).cloned();
    let rows: Vec<RunRow> = sqlx::query_as(
        "SELECT r.id, r.user_id, u.username AS user_name, u.email AS user_email, r.run_type, r.status, r.question, r.answer, r.reasoning, r.citations_json, r.error, r.model, r.provider_id, r.elapsed_ms, r.created_at, r.completed_at, \
         COALESCE((SELECT SUM(t.prompt_tokens) FROM token_usage t WHERE t.agent_run_id = r.id), 0) AS prompt_tokens, \
         COALESCE((SELECT SUM(t.completion_tokens) FROM token_usage t WHERE t.agent_run_id = r.id), 0) AS completion_tokens \
         FROM agent_runs r LEFT JOIN users u ON u.id = r.user_id \
         WHERE (? = 1 OR r.user_id = ?) AND (? IS NULL OR r.run_type = ?) AND (? IS NULL OR r.status = ?) \
         ORDER BY r.id DESC LIMIT ? OFFSET ?",
    )
    .bind(if scope_all { 1 } else { 0 })
    .bind(user.id)
    .bind(agent_type.clone())
    .bind(agent_type)
    .bind(status.clone())
    .bind(status)
    .bind(limit)
    .bind(offset)
    .fetch_all(&state.db)
    .await?;
    let runs: Vec<Value> = rows.into_iter().map(|r| run_json(r, false)).collect();
    Ok(Json(json!({"count": runs.len(), "runs": runs})))
}

async fn get_run(
    State(state): State<AppState>,
    user: AuthUser,
    Path(run_id): Path<i64>,
) -> ApiResult<Json<Value>> {
    let row: Option<RunRow> = sqlx::query_as(
        "SELECT r.id, r.user_id, u.username AS user_name, u.email AS user_email, r.run_type, r.status, r.question, r.answer, r.reasoning, r.citations_json, r.error, r.model, r.provider_id, r.elapsed_ms, r.created_at, r.completed_at, \
         COALESCE((SELECT SUM(t.prompt_tokens) FROM token_usage t WHERE t.agent_run_id = r.id), 0) AS prompt_tokens, \
         COALESCE((SELECT SUM(t.completion_tokens) FROM token_usage t WHERE t.agent_run_id = r.id), 0) AS completion_tokens \
         FROM agent_runs r LEFT JOIN users u ON u.id = r.user_id WHERE r.id = ?",
    )
    .bind(run_id)
    .fetch_optional(&state.db)
    .await?;
    let Some(row) = row else {
        return Err(ApiError::not_found("运行记录不存在"));
    };
    if !user.is_admin() && row.user_id != user.id {
        return Err(ApiError::forbidden("无权查看该运行记录"));
    }
    Ok(Json(run_json(row, true)))
}

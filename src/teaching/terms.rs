use axum::extract::{Path, Query, State};
use axum::routing::{get, post};
use axum::{Json, Router};
use serde::{Deserialize, Serialize};

use crate::app::AppState;
use crate::auth::tokens::AuthUser;
use crate::error::{ApiError, ApiJson, ApiResult};
use crate::teaching::{double_option, now_iso, parse_date_field};

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/teaching/terms", get(list_terms).post(create_term))
        .route(
            "/teaching/terms/{term_id}",
            get(get_term).patch(update_term),
        )
        .route("/teaching/terms/{term_id}/archive", post(archive_term))
}

#[derive(Debug, Clone, sqlx::FromRow)]
pub struct TermRow {
    pub id: i64,
    pub name: String,
    pub start_date: String,
    pub end_date: String,
    pub status: String,
    pub created_at: String,
    pub updated_at: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct TermResponse {
    pub id: i64,
    pub academic_year: String,
    pub term_name: String,
    pub name: String,
    pub start_date: Option<String>,
    pub end_date: Option<String>,
    pub status: String,
    pub created_at: String,
    pub updated_at: String,
}

fn split_name(name: &str) -> (String, String) {
    let text = name.trim();
    if let Some((year, term)) = text.split_once(char::is_whitespace) {
        (year.trim().to_string(), term.trim().to_string())
    } else if let Some((year, term)) = text.split_once('|') {
        (year.trim().to_string(), term.trim().to_string())
    } else {
        (String::new(), text.to_string())
    }
}

fn join_name(academic_year: &str, term_name: &str) -> String {
    let year = academic_year.trim();
    let term = term_name.trim();
    match (year.is_empty(), term.is_empty()) {
        (true, true) => String::new(),
        (true, false) => term.to_string(),
        (false, true) => year.to_string(),
        (false, false) => format!("{year} {term}"),
    }
}

pub fn term_payload(row: &TermRow) -> TermResponse {
    let (academic_year, term_name) = split_name(&row.name);
    TermResponse {
        id: row.id,
        academic_year,
        term_name,
        name: row.name.clone(),
        start_date: if row.start_date.trim().is_empty() {
            None
        } else {
            Some(row.start_date.clone())
        },
        end_date: if row.end_date.trim().is_empty() {
            None
        } else {
            Some(row.end_date.clone())
        },
        status: row.status.clone(),
        created_at: row.created_at.clone(),
        updated_at: row.updated_at.clone(),
    }
}

pub async fn get_term_row(pool: &sqlx::SqlitePool, term_id: i64) -> ApiResult<TermRow> {
    sqlx::query_as::<_, TermRow>(
        "SELECT id, name, start_date, end_date, status, created_at, updated_at FROM academic_terms WHERE id = ?",
    )
    .bind(term_id)
    .fetch_optional(pool)
    .await?
    .ok_or_else(|| ApiError::not_found("学期不存在"))
}

pub async fn current_term_row(pool: &sqlx::SqlitePool) -> ApiResult<Option<TermRow>> {
    let row: Option<TermRow> = sqlx::query_as(
        "SELECT id, name, start_date, end_date, status, created_at, updated_at FROM academic_terms WHERE status = 'active' ORDER BY id DESC LIMIT 1",
    )
    .fetch_optional(pool)
    .await?;
    if row.is_some() {
        return Ok(row);
    }
    let fallback: Option<TermRow> = sqlx::query_as(
        "SELECT id, name, start_date, end_date, status, created_at, updated_at FROM academic_terms ORDER BY id DESC LIMIT 1",
    )
    .fetch_optional(pool)
    .await?;
    Ok(fallback)
}

fn validate_status(status: &str) -> ApiResult<String> {
    if matches!(status, "active" | "archived") {
        Ok(status.to_string())
    } else {
        Err(ApiError::unprocessable("学期状态必须是 active 或 archived"))
    }
}

#[derive(Debug, Deserialize)]
struct TermQuery {
    status: Option<String>,
}

async fn list_terms(
    State(state): State<AppState>,
    user: AuthUser,
    Query(params): Query<TermQuery>,
) -> ApiResult<Json<serde_json::Value>> {
    user.require_teacher()?;
    let rows: Vec<TermRow> = sqlx::query_as(
        "SELECT id, name, start_date, end_date, status, created_at, updated_at FROM academic_terms WHERE (? IS NULL OR status = ?) ORDER BY id DESC",
    )
    .bind(params.status.clone())
    .bind(params.status.clone())
    .fetch_all(&state.db)
    .await?;
    let terms: Vec<TermResponse> = rows.iter().map(term_payload).collect();
    Ok(Json(
        serde_json::json!({"count": terms.len(), "terms": terms}),
    ))
}

async fn get_term(
    State(state): State<AppState>,
    user: AuthUser,
    Path(term_id): Path<i64>,
) -> ApiResult<Json<TermResponse>> {
    user.require_teacher()?;
    let row = get_term_row(&state.db, term_id).await?;
    Ok(Json(term_payload(&row)))
}

#[derive(Debug, Deserialize)]
struct TermCreate {
    academic_year: Option<String>,
    term_name: Option<String>,
    name: Option<String>,
    start_date: Option<String>,
    end_date: Option<String>,
    status: Option<String>,
}

async fn create_term(
    State(state): State<AppState>,
    user: AuthUser,
    ApiJson(payload): ApiJson<TermCreate>,
) -> ApiResult<Json<TermResponse>> {
    user.require_admin()?;
    let (academic_year, term_name) = match (payload.academic_year, payload.term_name) {
        (Some(year), Some(term)) => (year.trim().to_string(), term.trim().to_string()),
        _ => {
            let raw = payload.name.unwrap_or_default();
            let (year, term) = split_name(&raw);
            (year, term)
        }
    };
    if academic_year.is_empty() || term_name.is_empty() {
        return Err(ApiError::unprocessable("学年和学期名称不能为空"));
    }
    let name = join_name(&academic_year, &term_name);
    let start_date = parse_date_field(payload.start_date.as_deref().unwrap_or(""), "开始日期")?;
    let end_date = parse_date_field(payload.end_date.as_deref().unwrap_or(""), "结束日期")?;
    if !start_date.is_empty() && !end_date.is_empty() && end_date < start_date {
        return Err(ApiError::unprocessable("结束日期不能早于开始日期"));
    }
    let status = validate_status(payload.status.as_deref().unwrap_or("active"))?;
    let now = now_iso();
    let res = sqlx::query(
        "INSERT INTO academic_terms(name, start_date, end_date, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
    )
    .bind(&name)
    .bind(&start_date)
    .bind(&end_date)
    .bind(&status)
    .bind(&now)
    .bind(&now)
    .execute(&state.db)
    .await
    .map_err(|e| {
        if e.to_string().contains("UNIQUE") {
            ApiError::conflict("该学年学期已存在")
        } else {
            ApiError::from(e)
        }
    })?;
    let row = get_term_row(&state.db, res.last_insert_rowid()).await?;
    Ok(Json(term_payload(&row)))
}

#[derive(Debug, Deserialize)]
struct TermUpdate {
    academic_year: Option<String>,
    term_name: Option<String>,
    name: Option<String>,
    #[serde(default, deserialize_with = "double_option")]
    start_date: Option<Option<String>>,
    #[serde(default, deserialize_with = "double_option")]
    end_date: Option<Option<String>>,
    status: Option<String>,
}

async fn update_term(
    State(state): State<AppState>,
    user: AuthUser,
    Path(term_id): Path<i64>,
    ApiJson(payload): ApiJson<TermUpdate>,
) -> ApiResult<Json<TermResponse>> {
    user.require_admin()?;
    let row = get_term_row(&state.db, term_id).await?;
    let (mut academic_year, mut term_name) = split_name(&row.name);
    if let Some(value) = payload.academic_year {
        let trimmed = value.trim();
        if trimmed.is_empty() {
            return Err(ApiError::unprocessable("academic_year 不能为空"));
        }
        academic_year = trimmed.to_string();
    }
    if let Some(value) = payload.term_name {
        let trimmed = value.trim();
        if trimmed.is_empty() {
            return Err(ApiError::unprocessable("term_name 不能为空"));
        }
        term_name = trimmed.to_string();
    }
    if let Some(value) = payload.name {
        let trimmed = value.trim();
        if trimmed.is_empty() {
            return Err(ApiError::unprocessable("name 不能为空"));
        }
        let (year, term) = split_name(trimmed);
        academic_year = year;
        term_name = term;
    }
    let name = join_name(&academic_year, &term_name);
    if name.is_empty() {
        return Err(ApiError::unprocessable("学年和学期名称不能为空"));
    }
    let mut start_date = row.start_date.clone();
    if let Some(value) = payload.start_date {
        start_date = parse_date_field(value.as_deref().unwrap_or(""), "开始日期")?;
    }
    let mut end_date = row.end_date.clone();
    if let Some(value) = payload.end_date {
        end_date = parse_date_field(value.as_deref().unwrap_or(""), "结束日期")?;
    }
    if !start_date.is_empty() && !end_date.is_empty() && end_date < start_date {
        return Err(ApiError::unprocessable("结束日期不能早于开始日期"));
    }
    let status = match payload.status {
        Some(value) => {
            if value.trim().is_empty() {
                return Err(ApiError::unprocessable("status 不能为空"));
            }
            validate_status(value.trim())?
        }
        None => row.status.clone(),
    };
    sqlx::query(
        "UPDATE academic_terms SET name = ?, start_date = ?, end_date = ?, status = ?, updated_at = ? WHERE id = ?",
    )
    .bind(&name)
    .bind(&start_date)
    .bind(&end_date)
    .bind(&status)
    .bind(now_iso())
    .bind(term_id)
    .execute(&state.db)
    .await?;
    let updated = get_term_row(&state.db, term_id).await?;
    Ok(Json(term_payload(&updated)))
}

async fn archive_term(
    State(state): State<AppState>,
    user: AuthUser,
    Path(term_id): Path<i64>,
) -> ApiResult<Json<TermResponse>> {
    user.require_admin()?;
    let _ = get_term_row(&state.db, term_id).await?;
    sqlx::query("UPDATE academic_terms SET status = 'archived', updated_at = ? WHERE id = ?")
        .bind(now_iso())
        .bind(term_id)
        .execute(&state.db)
        .await?;
    let updated = get_term_row(&state.db, term_id).await?;
    Ok(Json(term_payload(&updated)))
}

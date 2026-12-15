pub mod analytics;
pub mod cohorts;
pub mod offerings;
pub mod submissions;
pub mod tasks;
pub mod terms;

use axum::Router;
use chrono::{DateTime, NaiveDate, NaiveDateTime, SecondsFormat, Utc};
use serde::{Deserialize, Deserializer};

use crate::app::AppState;
use crate::error::{ApiError, ApiResult};

pub fn router() -> Router<AppState> {
    Router::new()
        .merge(terms::router())
        .merge(cohorts::router())
        .merge(offerings::router())
        .merge(tasks::router())
        .merge(submissions::router())
        .merge(analytics::router())
}

pub fn now_iso() -> String {
    crate::db::now_iso()
}

/// Deserialize an explicitly-nullable field so updates can distinguish
/// "field omitted" (`None`) from "field set to null" (`Some(None)`).
pub fn double_option<'de, D, T>(deserializer: D) -> Result<Option<Option<T>>, D::Error>
where
    D: Deserializer<'de>,
    T: Deserialize<'de>,
{
    Option::<T>::deserialize(deserializer).map(Some)
}

/// Parse an ISO date/time (RFC3339 or common local ISO forms) and normalize it
/// to UTC millisecond RFC3339, matching `db::now_iso()` so string ordering is valid.
pub fn normalize_datetime(value: &str) -> ApiResult<String> {
    let text = value.trim();
    if text.is_empty() {
        return Err(ApiError::unprocessable("时间格式无效"));
    }
    if let Ok(dt) = DateTime::parse_from_rfc3339(text) {
        return Ok(dt
            .with_timezone(&Utc)
            .to_rfc3339_opts(SecondsFormat::Millis, true));
    }
    for fmt in [
        "%Y-%m-%dT%H:%M:%S%.f",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S%.f",
        "%Y-%m-%d %H:%M:%S",
    ] {
        if let Ok(naive) = NaiveDateTime::parse_from_str(text, fmt) {
            let dt = DateTime::<Utc>::from_naive_utc_and_offset(naive, Utc);
            return Ok(dt.to_rfc3339_opts(SecondsFormat::Millis, true));
        }
    }
    if let Ok(date) = NaiveDate::parse_from_str(text, "%Y-%m-%d") {
        let naive = date.and_hms_opt(0, 0, 0).unwrap();
        let dt = DateTime::<Utc>::from_naive_utc_and_offset(naive, Utc);
        return Ok(dt.to_rfc3339_opts(SecondsFormat::Millis, true));
    }
    Err(ApiError::unprocessable("时间格式无效，请使用 ISO 时间格式"))
}

pub fn parse_opt_datetime(value: Option<&str>) -> ApiResult<Option<String>> {
    match value {
        None => Ok(None),
        Some(text) if text.trim().is_empty() => Ok(None),
        Some(text) => Ok(Some(normalize_datetime(text)?)),
    }
}

pub fn parse_date_field(value: &str, label: &str) -> ApiResult<String> {
    let text = value.trim();
    if text.is_empty() {
        return Ok(String::new());
    }
    if NaiveDate::parse_from_str(text, "%Y-%m-%d").is_err() {
        return Err(ApiError::unprocessable(format!(
            "{label}格式无效，请使用 YYYY-MM-DD"
        )));
    }
    Ok(text.to_string())
}

pub fn is_past(iso: &str) -> bool {
    if let Ok(dt) = DateTime::parse_from_rfc3339(iso) {
        Utc::now() > dt.with_timezone(&Utc)
    } else {
        iso < now_iso().as_str()
    }
}

pub fn is_future(iso: &str) -> bool {
    if let Ok(dt) = DateTime::parse_from_rfc3339(iso) {
        Utc::now() < dt.with_timezone(&Utc)
    } else {
        iso > now_iso().as_str()
    }
}

pub fn map_grading_status(status: &str) -> String {
    match status {
        "graded" => "graded".to_string(),
        "submitted" | "in_progress" => "pending".to_string(),
        other => other.to_string(),
    }
}

pub fn effective_final_score(
    status: &str,
    score: Option<f64>,
    teacher_score: Option<f64>,
) -> Option<f64> {
    if status != "graded" {
        return None;
    }
    teacher_score.or(score)
}

/// Force the transaction to acquire SQLite's write lock immediately, giving
/// `BEGIN IMMEDIATE`-style serialization for read-count-then-insert flows while
/// keeping a normal sqlx transaction for helpers such as attachment validation.
pub async fn lock_transaction_for_write(
    tx: &mut sqlx::Transaction<'_, sqlx::Sqlite>,
    user_id: i64,
) -> ApiResult<()> {
    sqlx::query("UPDATE users SET updated_at = updated_at WHERE id = ?")
        .bind(user_id)
        .execute(&mut **tx)
        .await?;
    Ok(())
}

pub async fn active_teacher_role(
    pool: &sqlx::SqlitePool,
    offering_id: i64,
    user_id: i64,
) -> ApiResult<Option<String>> {
    let row: Option<(String,)> = sqlx::query_as(
        "SELECT teaching_role FROM offering_teachers WHERE offering_id = ? AND teacher_id = ? AND is_active = 1 ORDER BY id DESC LIMIT 1",
    )
    .bind(offering_id)
    .bind(user_id)
    .fetch_optional(pool)
    .await?;
    Ok(row.map(|(role,)| role))
}

pub async fn is_active_offering_member(
    pool: &sqlx::SqlitePool,
    offering_id: i64,
    student_id: i64,
) -> ApiResult<bool> {
    let row: Option<(i64,)> = sqlx::query_as(
        "SELECT id FROM offering_members WHERE offering_id = ? AND student_id = ? AND status = 'active' LIMIT 1",
    )
    .bind(offering_id)
    .bind(student_id)
    .fetch_optional(pool)
    .await?;
    Ok(row.is_some())
}

#[derive(Debug, Clone)]
pub struct UserBrief {
    pub id: i64,
    pub username: String,
    pub email: String,
    pub role: String,
    pub is_active: i64,
    pub avatar: String,
}

pub async fn find_user_by_id(pool: &sqlx::SqlitePool, id: i64) -> ApiResult<Option<UserBrief>> {
    let row: Option<(i64, String, String, String, i64, String)> = sqlx::query_as(
        "SELECT id, username, email, role, is_active, avatar FROM users WHERE id = ?",
    )
    .bind(id)
    .fetch_optional(pool)
    .await?;
    Ok(
        row.map(|(id, username, email, role, is_active, avatar)| UserBrief {
            id,
            username,
            email,
            role,
            is_active,
            avatar,
        }),
    )
}

pub async fn find_user_by_email(
    pool: &sqlx::SqlitePool,
    email: &str,
) -> ApiResult<Option<UserBrief>> {
    let cleaned = email.trim();
    let row: Option<(i64, String, String, String, i64, String)> = sqlx::query_as(
        "SELECT id, username, email, role, is_active, avatar FROM users WHERE email = ? COLLATE NOCASE LIMIT 1",
    )
    .bind(cleaned)
    .fetch_optional(pool)
    .await?;
    Ok(
        row.map(|(id, username, email, role, is_active, avatar)| UserBrief {
            id,
            username,
            email,
            role,
            is_active,
            avatar,
        }),
    )
}

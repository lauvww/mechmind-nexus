use axum::extract::{Path, State};
use axum::Json;
use serde::Deserialize;
use serde_json::{json, Value};
use sqlx::SqlitePool;

use crate::app::AppState;
use crate::auth::tokens::AuthUser;
use crate::courses::{ensure_course_editor, ensure_course_visible, get_course_by_uuid, Course};
use crate::error::{ApiError, ApiJson, ApiResult};

#[derive(Debug, Clone, sqlx::FromRow, serde::Serialize)]
pub struct KnowledgePoint {
    pub id: i64,
    pub course_id: i64,
    pub code: String,
    pub title: String,
    pub chapter_no: i64,
    pub sort_order: i64,
    pub group_label: String,
    pub status: String,
    pub created_at: String,
    pub updated_at: String,
    #[sqlx(default)]
    pub chunk_count: Option<i64>,
}

pub async fn points_for_course(
    pool: &SqlitePool,
    course_id: i64,
) -> ApiResult<Vec<KnowledgePoint>> {
    let rows = sqlx::query_as::<_, KnowledgePoint>(
        "SELECT kp.id, kp.course_id, kp.code, kp.title, kp.chapter_no, kp.sort_order, kp.group_label, kp.status, kp.created_at, kp.updated_at, \
         (SELECT COUNT(*) FROM chunk_knowledge_points ckp WHERE ckp.kp_id = kp.id) AS chunk_count \
         FROM knowledge_points kp WHERE kp.course_id = ? ORDER BY kp.sort_order, kp.id",
    )
    .bind(course_id)
    .fetch_all(pool)
    .await?;
    Ok(rows)
}

pub async fn get_point(pool: &SqlitePool, point_id: i64) -> ApiResult<(KnowledgePoint, Course)> {
    let kp = sqlx::query_as::<_, KnowledgePoint>(
        "SELECT id, course_id, code, title, chapter_no, sort_order, group_label, status, created_at, updated_at, NULL AS chunk_count FROM knowledge_points WHERE id = ?",
    )
    .bind(point_id)
    .fetch_optional(pool)
    .await?
    .ok_or_else(|| ApiError::not_found("知识点不存在"))?;
    let course = sqlx::query_as::<_, Course>(
        "SELECT id, course_uuid, name, category, description, sort_order, status, owner_id, created_at, updated_at FROM courses WHERE id = ?",
    )
    .bind(kp.course_id)
    .fetch_one(pool)
    .await?;
    Ok((kp, course))
}

pub async fn list_points(
    State(state): State<AppState>,
    user: AuthUser,
    Path(course_uuid): Path<String>,
) -> ApiResult<Json<Value>> {
    let course = get_course_by_uuid(&state.db, &course_uuid).await?;
    ensure_course_visible(&state.db, &user, &course).await?;
    let mut rows = points_for_course(&state.db, course.id).await?;
    if user.role == "student" {
        rows.retain(|kp| kp.status == "published");
    }
    Ok(Json(json!({"count": rows.len(), "knowledge_points": rows})))
}

#[derive(Deserialize)]
pub(crate) struct PointInput {
    code: Option<String>,
    title: Option<String>,
    chapter_no: Option<i64>,
    sort_order: Option<i64>,
    group_label: Option<String>,
    status: Option<String>,
}

pub(crate) async fn create_point(
    State(state): State<AppState>,
    user: AuthUser,
    Path(course_uuid): Path<String>,
    ApiJson(input): ApiJson<PointInput>,
) -> ApiResult<Json<KnowledgePoint>> {
    let course = ensure_course_editor(&state.db, &user, &course_uuid).await?;
    let code = input.code.unwrap_or_default().trim().to_string();
    let title = input.title.unwrap_or_default().trim().to_string();
    if code.is_empty() || title.is_empty() {
        return Err(ApiError::unprocessable("知识点编码和标题不能为空"));
    }
    let status = input.status.unwrap_or_else(|| "published".into());
    if !matches!(status.as_str(), "draft" | "published" | "archived") {
        return Err(ApiError::unprocessable("知识点状态无效"));
    }
    let now = crate::db::now_iso();
    let res = sqlx::query(
        "INSERT INTO knowledge_points(course_id, code, title, chapter_no, sort_order, group_label, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
    )
    .bind(course.id)
    .bind(&code)
    .bind(&title)
    .bind(input.chapter_no.unwrap_or(0))
    .bind(input.sort_order.unwrap_or(0))
    .bind(input.group_label.unwrap_or_default())
    .bind(&status)
    .bind(&now)
    .bind(&now)
    .execute(&state.db)
    .await
    .map_err(|e| if e.to_string().contains("UNIQUE") { ApiError::conflict("知识点编码已存在") } else { ApiError::from(e) })?;
    let row = sqlx::query_as::<_, KnowledgePoint>("SELECT id, course_id, code, title, chapter_no, sort_order, group_label, status, created_at, updated_at, 0 AS chunk_count FROM knowledge_points WHERE id = ?")
        .bind(res.last_insert_rowid())
        .fetch_one(&state.db)
        .await?;
    Ok(Json(row))
}

pub(crate) async fn update_point(
    State(state): State<AppState>,
    user: AuthUser,
    Path(point_id): Path<i64>,
    ApiJson(input): ApiJson<PointInput>,
) -> ApiResult<Json<KnowledgePoint>> {
    let (kp, course) = get_point(&state.db, point_id).await?;
    if !crate::courses::can_edit_course(&state.db, &user, &course).await? {
        return Err(ApiError::forbidden("无权维护该知识点"));
    }
    if let Some(code) = input.code {
        if code.trim().is_empty() {
            return Err(ApiError::unprocessable("编码不能为空"));
        }
        sqlx::query("UPDATE knowledge_points SET code = ? WHERE id = ?")
            .bind(code.trim())
            .bind(kp.id)
            .execute(&state.db)
            .await
            .map_err(|e| {
                if e.to_string().contains("UNIQUE") {
                    ApiError::conflict("知识点编码已存在")
                } else {
                    ApiError::from(e)
                }
            })?;
    }
    if let Some(title) = input.title {
        if title.trim().is_empty() {
            return Err(ApiError::unprocessable("标题不能为空"));
        }
        sqlx::query("UPDATE knowledge_points SET title = ? WHERE id = ?")
            .bind(title.trim())
            .bind(kp.id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = input.chapter_no {
        sqlx::query("UPDATE knowledge_points SET chapter_no = ? WHERE id = ?")
            .bind(v)
            .bind(kp.id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = input.sort_order {
        sqlx::query("UPDATE knowledge_points SET sort_order = ? WHERE id = ?")
            .bind(v)
            .bind(kp.id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = input.group_label {
        sqlx::query("UPDATE knowledge_points SET group_label = ? WHERE id = ?")
            .bind(v)
            .bind(kp.id)
            .execute(&state.db)
            .await?;
    }
    if let Some(status) = input.status {
        if !matches!(status.as_str(), "draft" | "published" | "archived") {
            return Err(ApiError::unprocessable("知识点状态无效"));
        }
        sqlx::query("UPDATE knowledge_points SET status = ? WHERE id = ?")
            .bind(status)
            .bind(kp.id)
            .execute(&state.db)
            .await?;
    }
    sqlx::query("UPDATE knowledge_points SET updated_at = ? WHERE id = ?")
        .bind(crate::db::now_iso())
        .bind(kp.id)
        .execute(&state.db)
        .await?;
    let row = sqlx::query_as::<_, KnowledgePoint>("SELECT id, course_id, code, title, chapter_no, sort_order, group_label, status, created_at, updated_at, (SELECT COUNT(*) FROM chunk_knowledge_points WHERE kp_id = knowledge_points.id) AS chunk_count FROM knowledge_points WHERE id = ?")
        .bind(kp.id)
        .fetch_one(&state.db)
        .await?;
    Ok(Json(row))
}

pub(crate) async fn delete_point(
    State(state): State<AppState>,
    user: AuthUser,
    Path(point_id): Path<i64>,
) -> ApiResult<Json<Value>> {
    let (kp, course) = get_point(&state.db, point_id).await?;
    if !crate::courses::can_edit_course(&state.db, &user, &course).await? {
        return Err(ApiError::forbidden("无权维护该知识点"));
    }
    sqlx::query("DELETE FROM knowledge_points WHERE id = ?")
        .bind(kp.id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({"ok": true})))
}

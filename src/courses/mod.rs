pub mod points;
pub mod relations;

use axum::extract::{Path, Query, State};
use axum::routing::{delete, get, patch};
use axum::{Json, Router};
use serde::Deserialize;
use serde_json::{json, Value};
use sqlx::SqlitePool;
use uuid::Uuid;

use crate::app::AppState;
use crate::auth::tokens::AuthUser;
use crate::error::{ApiError, ApiJson, ApiResult};

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/courses", get(list_courses).post(create_course))
        .route(
            "/courses/{course_uuid}",
            get(get_course).patch(update_course).delete(delete_course),
        )
        .route("/courses/{course_uuid}/owner", patch(transfer_owner))
        .route(
            "/courses/{course_uuid}/knowledge-points",
            get(points::list_points).post(points::create_point),
        )
        .route(
            "/knowledge-points/{point_id}",
            patch(points::update_point).delete(points::delete_point),
        )
        .route(
            "/knowledge-points/{point_id}/relations",
            get(relations::list_relations).post(relations::create_relation),
        )
        .route(
            "/knowledge-point-relations/{relation_id}",
            delete(relations::delete_relation),
        )
}

#[derive(Debug, Clone, sqlx::FromRow, serde::Serialize)]
pub struct Course {
    pub id: i64,
    pub course_uuid: String,
    pub name: String,
    pub category: String,
    pub description: String,
    pub sort_order: i64,
    pub status: String,
    pub owner_id: Option<i64>,
    pub created_at: String,
    pub updated_at: String,
}

pub async fn can_edit_course(
    pool: &SqlitePool,
    user: &AuthUser,
    course: &Course,
) -> ApiResult<bool> {
    if user.is_admin() {
        return Ok(true);
    }
    if user.role != "teacher" {
        return Ok(false);
    }
    if course.owner_id == Some(user.id) {
        return Ok(true);
    }
    // 教学班主讲/任课教师可以管理自己教学班所用课程的知识点内容（不改变课程负责人）
    let (count,): (i64,) = sqlx::query_as(
        "SELECT COUNT(*) FROM offering_teachers ot JOIN offerings o ON o.id = ot.offering_id \
         WHERE ot.teacher_id = ? AND ot.is_active = 1 AND o.course_id = ? AND ot.teaching_role IN ('lead', 'instructor')",
    )
    .bind(user.id)
    .bind(course.id)
    .fetch_one(pool)
    .await?;
    Ok(count > 0)
}

pub async fn ensure_course_editor(
    pool: &SqlitePool,
    user: &AuthUser,
    course_uuid: &str,
) -> ApiResult<Course> {
    let course = get_course_by_uuid(pool, course_uuid).await?;
    if !can_edit_course(pool, user, &course).await? {
        return Err(ApiError::forbidden("无权维护该课程"));
    }
    Ok(course)
}

pub async fn get_course_by_uuid(pool: &SqlitePool, course_uuid: &str) -> ApiResult<Course> {
    sqlx::query_as::<_, Course>(
        "SELECT id, course_uuid, name, category, description, sort_order, status, owner_id, created_at, updated_at FROM courses WHERE course_uuid = ?",
    )
    .bind(course_uuid)
    .fetch_optional(pool)
    .await?
    .ok_or_else(|| ApiError::not_found("课程不存在"))
}

pub async fn ensure_course_visible(
    pool: &SqlitePool,
    user: &AuthUser,
    course: &Course,
) -> ApiResult<()> {
    if course.status == "published" || can_edit_course(pool, user, course).await? {
        Ok(())
    } else {
        Err(ApiError::not_found("课程不存在"))
    }
}

#[derive(Deserialize)]
struct CourseQuery {
    status: Option<String>,
    category: Option<String>,
    mine: Option<bool>,
}

async fn list_courses(
    State(state): State<AppState>,
    user: AuthUser,
    Query(params): Query<CourseQuery>,
) -> ApiResult<Json<Value>> {
    let rows: Vec<Course> = if user.is_admin() {
        let q = sqlx::query_as::<_, Course>(
            "SELECT id, course_uuid, name, category, description, sort_order, status, owner_id, created_at, updated_at FROM courses WHERE (? IS NULL OR status = ?) AND (? IS NULL OR category = ?) ORDER BY sort_order, id",
        )
        .bind(params.status.clone())
        .bind(params.status.clone())
        .bind(params.category.clone())
        .bind(params.category.clone());
        q.fetch_all(&state.db).await?
    } else if user.role == "student" {
        sqlx::query_as::<_, Course>(
            "SELECT id, course_uuid, name, category, description, sort_order, status, owner_id, created_at, updated_at FROM courses WHERE status = 'published' AND (? IS NULL OR category = ?) ORDER BY sort_order, id",
        )
        .bind(params.category.clone())
        .bind(params.category.clone())
        .fetch_all(&state.db)
        .await?
    } else if params.mine.unwrap_or(false) {
        sqlx::query_as::<_, Course>(
            "SELECT id, course_uuid, name, category, description, sort_order, status, owner_id, created_at, updated_at FROM courses WHERE owner_id = ? AND (? IS NULL OR status = ?) AND (? IS NULL OR category = ?) ORDER BY sort_order, id",
        )
        .bind(user.id)
        .bind(params.status.clone())
        .bind(params.status.clone())
        .bind(params.category.clone())
        .bind(params.category.clone())
        .fetch_all(&state.db)
        .await?
    } else {
        sqlx::query_as::<_, Course>(
            "SELECT id, course_uuid, name, category, description, sort_order, status, owner_id, created_at, updated_at FROM courses \
             WHERE (status = 'published' OR owner_id = ? OR id IN (SELECT o.course_id FROM offerings o JOIN offering_teachers ot ON ot.offering_id = o.id WHERE ot.teacher_id = ? AND ot.is_active = 1)) \
             AND (? IS NULL OR status = ?) AND (? IS NULL OR category = ?) ORDER BY sort_order, id",
        )
        .bind(user.id)
        .bind(user.id)
        .bind(params.status.clone())
        .bind(params.status.clone())
        .bind(params.category.clone())
        .bind(params.category.clone())
        .fetch_all(&state.db)
        .await?
    };
    Ok(Json(json!({"count": rows.len(), "courses": rows})))
}

async fn get_course(
    State(state): State<AppState>,
    user: AuthUser,
    Path(course_uuid): Path<String>,
) -> ApiResult<Json<Value>> {
    let course = get_course_by_uuid(&state.db, &course_uuid).await?;
    ensure_course_visible(&state.db, &user, &course).await?;
    let points = points::points_for_course(&state.db, course.id).await?;
    Ok(Json(json!({"course": course, "knowledge_points": points})))
}

#[derive(Deserialize)]
struct CourseInput {
    name: Option<String>,
    category: Option<String>,
    description: Option<String>,
    sort_order: Option<i64>,
    status: Option<String>,
}

async fn create_course(
    State(state): State<AppState>,
    user: AuthUser,
    ApiJson(input): ApiJson<CourseInput>,
) -> ApiResult<Json<Course>> {
    user.require_teacher()?;
    let name = input.name.unwrap_or_default().trim().to_string();
    if name.is_empty() {
        return Err(ApiError::unprocessable("课程名称不能为空"));
    }
    let status = input.status.unwrap_or_else(|| "draft".into());
    if !matches!(status.as_str(), "draft" | "published" | "archived") {
        return Err(ApiError::unprocessable("课程状态无效"));
    }
    let uuid = format!("course_{}", Uuid::new_v4().simple());
    let now = crate::db::now_iso();
    let res = sqlx::query(
        "INSERT INTO courses(course_uuid, name, category, description, sort_order, status, owner_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
    )
    .bind(&uuid)
    .bind(&name)
    .bind(input.category.unwrap_or_default())
    .bind(input.description.unwrap_or_default())
    .bind(input.sort_order.unwrap_or(0))
    .bind(&status)
    .bind(user.id)
    .bind(&now)
    .bind(&now)
    .execute(&state.db)
    .await?;
    let course = sqlx::query_as::<_, Course>("SELECT id, course_uuid, name, category, description, sort_order, status, owner_id, created_at, updated_at FROM courses WHERE id = ?")
        .bind(res.last_insert_rowid())
        .fetch_one(&state.db)
        .await?;
    Ok(Json(course))
}

async fn update_course(
    State(state): State<AppState>,
    user: AuthUser,
    Path(course_uuid): Path<String>,
    ApiJson(input): ApiJson<CourseInput>,
) -> ApiResult<Json<Course>> {
    let course = ensure_course_editor(&state.db, &user, &course_uuid).await?;
    if let Some(name) = input.name {
        let name = name.trim();
        if name.is_empty() {
            return Err(ApiError::unprocessable("课程名称不能为空"));
        }
        sqlx::query("UPDATE courses SET name = ? WHERE id = ?")
            .bind(name)
            .bind(course.id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = input.category {
        sqlx::query("UPDATE courses SET category = ? WHERE id = ?")
            .bind(v)
            .bind(course.id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = input.description {
        sqlx::query("UPDATE courses SET description = ? WHERE id = ?")
            .bind(v)
            .bind(course.id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = input.sort_order {
        sqlx::query("UPDATE courses SET sort_order = ? WHERE id = ?")
            .bind(v)
            .bind(course.id)
            .execute(&state.db)
            .await?;
    }
    if let Some(status) = input.status {
        if !matches!(status.as_str(), "draft" | "published" | "archived") {
            return Err(ApiError::unprocessable("课程状态无效"));
        }
        sqlx::query("UPDATE courses SET status = ? WHERE id = ?")
            .bind(&status)
            .bind(course.id)
            .execute(&state.db)
            .await?;
    }
    sqlx::query("UPDATE courses SET updated_at = ? WHERE id = ?")
        .bind(crate::db::now_iso())
        .bind(course.id)
        .execute(&state.db)
        .await?;
    let updated = get_course_by_uuid(&state.db, &course_uuid).await?;
    Ok(Json(updated))
}

async fn delete_course(
    State(state): State<AppState>,
    user: AuthUser,
    Path(course_uuid): Path<String>,
) -> ApiResult<Json<Value>> {
    let course = ensure_course_editor(&state.db, &user, &course_uuid).await?;
    if !user.is_admin() && course.owner_id != Some(user.id) {
        return Err(ApiError::forbidden("只有课程负责人或管理员可以删除课程"));
    }
    let (offers,): (i64,) = sqlx::query_as("SELECT COUNT(*) FROM offerings WHERE course_id = ?")
        .bind(course.id)
        .fetch_one(&state.db)
        .await?;
    if offers > 0 {
        return Err(ApiError::conflict("课程已被教学班使用，不能删除"));
    }
    sqlx::query("DELETE FROM courses WHERE id = ?")
        .bind(course.id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({"ok": true})))
}

async fn transfer_owner(
    State(state): State<AppState>,
    user: AuthUser,
    Path(course_uuid): Path<String>,
    ApiJson(payload): ApiJson<Value>,
) -> ApiResult<Json<Course>> {
    user.require_admin()?;
    let owner_id = payload
        .get("owner_id")
        .and_then(|v| v.as_i64())
        .ok_or_else(|| ApiError::unprocessable("owner_id 必填"))?;
    let course = get_course_by_uuid(&state.db, &course_uuid).await?;
    let (role,): (String,) = sqlx::query_as("SELECT role FROM users WHERE id = ?")
        .bind(owner_id)
        .fetch_optional(&state.db)
        .await?
        .ok_or_else(|| ApiError::not_found("用户不存在"))?;
    if role != "teacher" && role != "admin" {
        return Err(ApiError::unprocessable("课程负责人必须是教师或管理员"));
    }
    sqlx::query("UPDATE courses SET owner_id = ?, updated_at = ? WHERE id = ?")
        .bind(owner_id)
        .bind(crate::db::now_iso())
        .bind(course.id)
        .execute(&state.db)
        .await?;
    Ok(Json(get_course_by_uuid(&state.db, &course_uuid).await?))
}

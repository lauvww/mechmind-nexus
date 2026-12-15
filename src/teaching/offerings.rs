use std::collections::{HashMap, HashSet};

use axum::extract::{Path, Query, State};
use axum::http::StatusCode;
use axum::routing::{delete, get, patch, post};
use axum::{Json, Router};
use rand::Rng;
use serde::{Deserialize, Serialize};
use sqlx::{QueryBuilder, Sqlite};

use crate::app::AppState;
use crate::auth::tokens::AuthUser;
use crate::error::{ApiError, ApiJson, ApiResult};
use crate::teaching::terms::{current_term_row, get_term_row, term_payload, TermResponse, TermRow};
use crate::teaching::{
    active_teacher_role, find_user_by_email, find_user_by_id, now_iso, parse_date_field,
};

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/teaching/overview", get(teaching_overview))
        .route("/teaching/users", get(search_users))
        .route("/offerings", get(list_offerings).post(create_offering))
        .route("/offerings/join", post(join_offering))
        .route(
            "/offerings/{offering_id}",
            get(get_offering).patch(update_offering),
        )
        .route("/offerings/{offering_id}/archive", post(archive_offering))
        .route(
            "/offerings/{offering_id}/cohorts",
            get(list_offering_cohorts).post(link_offering_cohort),
        )
        .route(
            "/offerings/{offering_id}/cohorts/{cohort_id}",
            delete(unlink_offering_cohort),
        )
        .route(
            "/offerings/{offering_id}/cohorts/{cohort_id}/sync",
            post(sync_offering_cohort),
        )
        .route(
            "/offerings/{offering_id}/teachers",
            get(list_offering_teachers).post(assign_offering_teacher),
        )
        .route(
            "/offerings/{offering_id}/teachers/{teacher_id}",
            patch(update_offering_teacher).delete(remove_offering_teacher),
        )
        .route(
            "/offerings/{offering_id}/members",
            get(list_offering_members).post(add_offering_member),
        )
        .route(
            "/offerings/{offering_id}/members/{student_id}",
            delete(remove_offering_member),
        )
}

#[derive(Debug, Clone, sqlx::FromRow)]
pub struct OfferingRow {
    pub id: i64,
    pub term_id: i64,
    pub course_id: i64,
    pub name: String,
    pub enrollment_code: String,
    pub status: String,
    pub created_by: Option<i64>,
    pub created_at: String,
    pub updated_at: String,
}

#[derive(Debug, Clone, sqlx::FromRow)]
struct CourseRow {
    id: i64,
    course_uuid: String,
    name: String,
    category: String,
    status: String,
}

#[derive(Debug, Clone)]
pub enum OfferingAccess {
    Admin,
    Teacher(String),
    Student,
}

pub async fn get_offering_or_404(
    pool: &sqlx::SqlitePool,
    offering_id: i64,
) -> ApiResult<OfferingRow> {
    sqlx::query_as::<_, OfferingRow>(
        "SELECT id, term_id, course_id, name, enrollment_code, status, created_by, created_at, updated_at FROM offerings WHERE id = ?",
    )
    .bind(offering_id)
    .fetch_optional(pool)
    .await?
    .ok_or_else(|| ApiError::not_found("教学班不存在"))
}

pub async fn require_offering_teacher(
    pool: &sqlx::SqlitePool,
    user: &AuthUser,
    offering_id: i64,
) -> ApiResult<Option<String>> {
    if user.is_admin() {
        return Ok(None);
    }
    if user.role != "teacher" {
        return Err(ApiError::forbidden("只有受权教师或管理员可以执行该操作"));
    }
    match active_teacher_role(pool, offering_id, user.id).await? {
        Some(role) => Ok(Some(role)),
        None => Err(ApiError::forbidden("你不是该教学班的有效教师")),
    }
}

pub async fn require_offering_manager(
    pool: &sqlx::SqlitePool,
    user: &AuthUser,
    offering_id: i64,
) -> ApiResult<()> {
    if user.is_admin() {
        return Ok(());
    }
    if user.role != "teacher" {
        return Err(ApiError::forbidden("只有受权教师或管理员可以执行该操作"));
    }
    let role = active_teacher_role(pool, offering_id, user.id)
        .await?
        .ok_or_else(|| ApiError::forbidden("你不是该教学班的有效教师"))?;
    if !matches!(role.as_str(), "lead" | "instructor") {
        return Err(ApiError::forbidden("助教无权管理教学班成员或设置"));
    }
    Ok(())
}

pub async fn require_offering_view(
    pool: &sqlx::SqlitePool,
    user: &AuthUser,
    offering_id: i64,
) -> ApiResult<OfferingAccess> {
    if user.is_admin() {
        return Ok(OfferingAccess::Admin);
    }
    if user.role == "teacher" {
        let role = active_teacher_role(pool, offering_id, user.id)
            .await?
            .ok_or_else(|| ApiError::forbidden("无权查看该教学班"))?;
        return Ok(OfferingAccess::Teacher(role));
    }
    let member = crate::teaching::is_active_offering_member(pool, offering_id, user.id).await?;
    if member {
        Ok(OfferingAccess::Student)
    } else {
        Err(ApiError::forbidden("你未加入该教学班"))
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct TeacherResponse {
    pub id: i64,
    pub offering_id: i64,
    pub teacher_id: i64,
    pub username: String,
    pub email: String,
    pub teaching_role: String,
    pub assigned_at: String,
    pub ended_at: Option<String>,
    pub is_active: bool,
}

#[derive(Debug, Clone, sqlx::FromRow)]
struct TeacherRow {
    id: i64,
    offering_id: i64,
    teacher_id: i64,
    username: String,
    email: String,
    teaching_role: String,
    assigned_at: String,
    ended_at: Option<String>,
    is_active: i64,
}

fn teacher_payload(row: &TeacherRow) -> TeacherResponse {
    TeacherResponse {
        id: row.id,
        offering_id: row.offering_id,
        teacher_id: row.teacher_id,
        username: row.username.clone(),
        email: row.email.clone(),
        teaching_role: row.teaching_role.clone(),
        assigned_at: row.assigned_at.clone(),
        ended_at: row.ended_at.clone(),
        is_active: row.is_active != 0,
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct OfferingCohortResponse {
    pub id: i64,
    pub cohort_id: i64,
    pub name: String,
    pub cohort_code: String,
    pub major: String,
    pub grade: String,
    pub status: String,
    pub created_at: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct OfferingMemberResponse {
    pub id: i64,
    pub offering_id: i64,
    pub student_id: i64,
    pub username: String,
    pub email: String,
    pub role: String,
    pub avatar: String,
    pub enrollment_source: String,
    pub enrolled_at: String,
    pub withdrawn_at: Option<String>,
    pub status: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub reactivated: Option<bool>,
}

#[derive(Debug, Clone, Serialize)]
pub struct OfferingPermissions {
    pub can_manage: bool,
    pub can_teach: bool,
    pub can_grade: bool,
}

#[derive(Debug, Clone, Serialize)]
pub struct OfferingResponse {
    pub id: i64,
    pub course_id: i64,
    pub course_uuid: String,
    pub course_name: String,
    pub course_category: String,
    pub term_id: i64,
    pub term: Option<TermResponse>,
    pub section_name: String,
    pub name: String,
    pub description: String,
    pub status: String,
    pub start_date: Option<String>,
    pub end_date: Option<String>,
    pub created_by: Option<i64>,
    pub created_at: String,
    pub updated_at: String,
    pub member_count: i64,
    pub teachers: Vec<TeacherResponse>,
    pub teacher_names: Vec<String>,
    pub cohorts: Vec<OfferingCohortResponse>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub teacher_history: Option<Vec<TeacherResponse>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub task_count: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub enrollment_code: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub my_role: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub permissions: Option<OfferingPermissions>,
}

async fn fetch_course(pool: &sqlx::SqlitePool, course_id: i64) -> ApiResult<Option<CourseRow>> {
    let row: Option<(i64, String, String, String, String)> =
        sqlx::query_as("SELECT id, course_uuid, name, category, status FROM courses WHERE id = ?")
            .bind(course_id)
            .fetch_optional(pool)
            .await?;
    Ok(
        row.map(|(id, course_uuid, name, category, status)| CourseRow {
            id,
            course_uuid,
            name,
            category,
            status,
        }),
    )
}

async fn fetch_teachers(pool: &sqlx::SqlitePool, offering_id: i64) -> ApiResult<Vec<TeacherRow>> {
    Ok(sqlx::query_as::<_, TeacherRow>(
        "SELECT ot.id, ot.offering_id, ot.teacher_id, COALESCE(u.username, '') AS username, \
         COALESCE(u.email, '') AS email, ot.teaching_role, ot.assigned_at, ot.ended_at, ot.is_active \
         FROM offering_teachers ot LEFT JOIN users u ON u.id = ot.teacher_id \
         WHERE ot.offering_id = ? ORDER BY ot.id ASC",
    )
    .bind(offering_id)
    .fetch_all(pool)
    .await?)
}

async fn fetch_single_teacher(pool: &sqlx::SqlitePool, id: i64) -> ApiResult<TeacherRow> {
    sqlx::query_as::<_, TeacherRow>(
        "SELECT ot.id, ot.offering_id, ot.teacher_id, COALESCE(u.username, '') AS username, \
         COALESCE(u.email, '') AS email, ot.teaching_role, ot.assigned_at, ot.ended_at, ot.is_active \
         FROM offering_teachers ot LEFT JOIN users u ON u.id = ot.teacher_id WHERE ot.id = ?",
    )
    .bind(id)
    .fetch_optional(pool)
    .await?
    .ok_or_else(|| ApiError::not_found("教师分配记录不存在"))
}

async fn fetch_offering_cohorts(
    pool: &sqlx::SqlitePool,
    offering_id: i64,
) -> ApiResult<Vec<OfferingCohortResponse>> {
    let rows: Vec<(i64, i64, String, String, String, String, String, String)> = sqlx::query_as(
        "SELECT oc.cohort_id, c.id, c.name, c.cohort_code, c.major, c.grade, c.status, c.created_at \
         FROM offering_cohorts oc JOIN cohorts c ON c.id = oc.cohort_id \
         WHERE oc.offering_id = ? ORDER BY c.id ASC",
    )
    .bind(offering_id)
    .fetch_all(pool)
    .await?;
    Ok(rows
        .into_iter()
        .map(
            |(cohort_id, id, name, cohort_code, major, grade, status, created_at)| {
                OfferingCohortResponse {
                    id,
                    cohort_id,
                    name,
                    cohort_code,
                    major,
                    grade,
                    status,
                    created_at,
                }
            },
        )
        .collect())
}

fn derive_section_name(course_name: &str, offering_name: &str) -> String {
    if let Some(rest) = offering_name.strip_prefix(course_name) {
        let trimmed = rest.trim();
        if !trimmed.is_empty() {
            return trimmed.to_string();
        }
    }
    offering_name.to_string()
}

pub async fn offering_payload(
    pool: &sqlx::SqlitePool,
    row: &OfferingRow,
    viewer: &AuthUser,
    detail: bool,
) -> ApiResult<OfferingResponse> {
    let course = fetch_course(pool, row.course_id).await?;
    let term = sqlx::query_as::<_, TermRow>(
        "SELECT id, name, start_date, end_date, status, created_at, updated_at FROM academic_terms WHERE id = ?",
    )
    .bind(row.term_id)
    .fetch_optional(pool)
    .await?;
    let (member_count,): (i64,) = sqlx::query_as(
        "SELECT COUNT(*) FROM offering_members WHERE offering_id = ? AND status = 'active'",
    )
    .bind(row.id)
    .fetch_one(pool)
    .await?;
    let teacher_rows = fetch_teachers(pool, row.id).await?;
    let active_teachers: Vec<TeacherResponse> = teacher_rows
        .iter()
        .filter(|r| r.is_active != 0)
        .map(teacher_payload)
        .collect();
    let teacher_names: Vec<String> = active_teachers
        .iter()
        .map(|t| {
            if t.username.trim().is_empty() {
                t.email.clone()
            } else {
                t.username.clone()
            }
        })
        .collect();
    let cohorts = fetch_offering_cohorts(pool, row.id).await?;
    let course_name = course.as_ref().map(|c| c.name.clone()).unwrap_or_default();
    let term_response = term.as_ref().map(term_payload);
    let mut payload = OfferingResponse {
        id: row.id,
        course_id: row.course_id,
        course_uuid: course
            .as_ref()
            .map(|c| c.course_uuid.clone())
            .unwrap_or_default(),
        course_name: course_name.clone(),
        course_category: course
            .as_ref()
            .map(|c| c.category.clone())
            .unwrap_or_default(),
        term_id: row.term_id,
        term: term_response,
        section_name: derive_section_name(&course_name, &row.name),
        name: row.name.clone(),
        description: String::new(),
        status: row.status.clone(),
        start_date: term.as_ref().and_then(|t| {
            if t.start_date.trim().is_empty() {
                None
            } else {
                Some(t.start_date.clone())
            }
        }),
        end_date: term.as_ref().and_then(|t| {
            if t.end_date.trim().is_empty() {
                None
            } else {
                Some(t.end_date.clone())
            }
        }),
        created_by: row.created_by,
        created_at: row.created_at.clone(),
        updated_at: row.updated_at.clone(),
        member_count,
        teachers: active_teachers,
        teacher_names,
        cohorts,
        teacher_history: None,
        task_count: None,
        enrollment_code: None,
        my_role: None,
        permissions: None,
    };
    if detail {
        payload.teacher_history = Some(teacher_rows.iter().map(teacher_payload).collect());
        let (task_count,): (i64,) =
            sqlx::query_as("SELECT COUNT(*) FROM teaching_tasks WHERE offering_id = ?")
                .bind(row.id)
                .fetch_one(pool)
                .await?;
        payload.task_count = Some(task_count);
    }
    if viewer.is_admin() {
        payload.my_role = Some("admin".to_string());
        payload.permissions = Some(OfferingPermissions {
            can_manage: true,
            can_teach: true,
            can_grade: true,
        });
        payload.enrollment_code = Some(row.enrollment_code.clone());
    } else if viewer.role == "teacher" {
        let active_role = active_teacher_role(pool, row.id, viewer.id).await?;
        payload.my_role = Some(active_role.clone().unwrap_or_else(|| "viewer".to_string()));
        let can_manage = active_role
            .as_deref()
            .map(|r| matches!(r, "lead" | "instructor"))
            .unwrap_or(false);
        let can_teach = active_role.is_some();
        payload.permissions = Some(OfferingPermissions {
            can_manage,
            can_teach,
            can_grade: can_teach,
        });
        if active_role.is_some() {
            payload.enrollment_code = Some(row.enrollment_code.clone());
        }
    } else {
        payload.my_role = Some("student".to_string());
        payload.permissions = Some(OfferingPermissions {
            can_manage: false,
            can_teach: false,
            can_grade: false,
        });
    }
    Ok(payload)
}

fn generate_enrollment_code() -> String {
    let bytes: [u8; 3] = rand::thread_rng().gen();
    format!("ENR-{}", hex::encode(bytes).to_uppercase())
}

#[derive(Debug, Deserialize)]
struct OfferingCreate {
    course_uuid: Option<String>,
    course_id: Option<i64>,
    term_id: i64,
    section_name: Option<String>,
    name: Option<String>,
    enrollment_code: Option<String>,
    status: Option<String>,
    start_date: Option<String>,
    end_date: Option<String>,
}

fn validate_offering_status(value: &str) -> ApiResult<String> {
    if matches!(value, "active" | "archived") {
        Ok(value.to_string())
    } else {
        Err(ApiError::unprocessable(
            "教学班状态必须是 active 或 archived",
        ))
    }
}

async fn create_offering(
    State(state): State<AppState>,
    user: AuthUser,
    ApiJson(payload): ApiJson<OfferingCreate>,
) -> ApiResult<Json<OfferingResponse>> {
    user.require_teacher()?;
    let course = if let Some(uuid) = payload
        .course_uuid
        .as_deref()
        .filter(|v| !v.trim().is_empty())
    {
        let row: Option<(i64, String, String, String, String)> = sqlx::query_as(
            "SELECT id, course_uuid, name, category, status FROM courses WHERE course_uuid = ?",
        )
        .bind(uuid.trim())
        .fetch_optional(&state.db)
        .await?;
        match row {
            Some((id, course_uuid, name, category, status)) => CourseRow {
                id,
                course_uuid,
                name,
                category,
                status,
            },
            None => return Err(ApiError::not_found("课程不存在")),
        }
    } else if let Some(course_id) = payload.course_id {
        fetch_course(&state.db, course_id)
            .await?
            .ok_or_else(|| ApiError::not_found("课程不存在"))?
    } else {
        return Err(ApiError::unprocessable("请提供课程"));
    };
    if !user.is_admin() && course.status != "published" {
        return Err(ApiError::forbidden("教师只能为已发布课程创建教学班"));
    }
    let term = get_term_row(&state.db, payload.term_id).await?;
    if term.status != "active" {
        return Err(ApiError::conflict("该学期已归档，不能创建新教学班"));
    }
    let section_name = payload.section_name.unwrap_or_default().trim().to_string();
    if section_name.is_empty() {
        return Err(ApiError::unprocessable("教学班班次标识不能为空"));
    }
    if section_name.chars().count() > 64 {
        return Err(ApiError::unprocessable("教学班班次标识过长"));
    }
    let custom_name = payload.name.unwrap_or_default().trim().to_string();
    let name = if custom_name.is_empty() {
        format!("{} {}", course.name, section_name)
    } else {
        if custom_name.chars().count() > 200 {
            return Err(ApiError::unprocessable("教学班名称过长"));
        }
        custom_name
    };
    let status = validate_offering_status(payload.status.as_deref().unwrap_or("active"))?;
    let start = parse_date_field(payload.start_date.as_deref().unwrap_or(""), "开始日期")?;
    let end = parse_date_field(payload.end_date.as_deref().unwrap_or(""), "结束日期")?;
    if !start.is_empty() && !end.is_empty() && end < start {
        return Err(ApiError::unprocessable("结束日期不能早于开始日期"));
    }
    let mut code = payload
        .enrollment_code
        .unwrap_or_default()
        .trim()
        .to_string();
    if code.is_empty() {
        for _ in 0..20 {
            let candidate = generate_enrollment_code();
            let exists: Option<(i64,)> =
                sqlx::query_as("SELECT id FROM offerings WHERE enrollment_code = ?")
                    .bind(&candidate)
                    .fetch_optional(&state.db)
                    .await?;
            if exists.is_none() {
                code = candidate;
                break;
            }
        }
        if code.is_empty() {
            return Err(ApiError::internal("邀请码生成失败，请重试"));
        }
    } else if code.chars().count() > 64 {
        return Err(ApiError::unprocessable("邀请码过长"));
    }
    let now = now_iso();
    let mut tx = state.db.begin().await?;
    let res = sqlx::query(
        "INSERT INTO offerings(term_id, course_id, name, enrollment_code, status, created_by, created_at, updated_at) \
         VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
    )
    .bind(payload.term_id)
    .bind(course.id)
    .bind(&name)
    .bind(&code)
    .bind(&status)
    .bind(user.id)
    .bind(&now)
    .bind(&now)
    .execute(&mut *tx)
    .await
    .map_err(|e| {
        if e.to_string().contains("UNIQUE") {
            ApiError::conflict("邀请码已被使用，请更换")
        } else {
            ApiError::from(e)
        }
    })?;
    let offering_id = res.last_insert_rowid();
    if user.role == "teacher" {
        sqlx::query(
            "INSERT INTO offering_teachers(offering_id, teacher_id, teaching_role, is_active, assigned_at, ended_at) \
             VALUES (?, ?, 'lead', 1, ?, NULL)",
        )
        .bind(offering_id)
        .bind(user.id)
        .bind(&now)
        .execute(&mut *tx)
        .await?;
    }
    tx.commit().await?;
    let row = get_offering_or_404(&state.db, offering_id).await?;
    Ok(Json(offering_payload(&state.db, &row, &user, true).await?))
}

#[derive(Debug, Deserialize)]
struct OfferingListQuery {
    term_id: Option<i64>,
    status: Option<String>,
    course_uuid: Option<String>,
}

async fn list_offerings(
    State(state): State<AppState>,
    user: AuthUser,
    Query(params): Query<OfferingListQuery>,
) -> ApiResult<Json<serde_json::Value>> {
    let course_filter = if let Some(uuid) = params
        .course_uuid
        .as_deref()
        .filter(|v| !v.trim().is_empty())
    {
        let course = fetch_course_by_uuid(&state.db, uuid.trim()).await?;
        match course {
            Some(c) => Some(c.id),
            None => return Ok(Json(serde_json::json!({"count": 0, "offerings": []}))),
        }
    } else {
        None
    };
    let rows: Vec<OfferingRow> = if user.is_admin() {
        sqlx::query_as(
            "SELECT o.id, o.term_id, o.course_id, o.name, o.enrollment_code, o.status, o.created_by, o.created_at, o.updated_at \
             FROM offerings o WHERE (? IS NULL OR o.term_id = ?) AND (? IS NULL OR o.status = ?) AND (? IS NULL OR o.course_id = ?) ORDER BY o.id DESC",
        )
        .bind(params.term_id)
        .bind(params.term_id)
        .bind(params.status.clone())
        .bind(params.status.clone())
        .bind(course_filter)
        .bind(course_filter)
        .fetch_all(&state.db)
        .await?
    } else if user.role == "teacher" {
        sqlx::query_as(
            "SELECT o.id, o.term_id, o.course_id, o.name, o.enrollment_code, o.status, o.created_by, o.created_at, o.updated_at \
             FROM offerings o WHERE EXISTS (SELECT 1 FROM offering_teachers ot WHERE ot.offering_id = o.id AND ot.teacher_id = ?) \
             AND (? IS NULL OR o.term_id = ?) AND (? IS NULL OR o.status = ?) AND (? IS NULL OR o.course_id = ?) ORDER BY o.id DESC",
        )
        .bind(user.id)
        .bind(params.term_id)
        .bind(params.term_id)
        .bind(params.status.clone())
        .bind(params.status.clone())
        .bind(course_filter)
        .bind(course_filter)
        .fetch_all(&state.db)
        .await?
    } else {
        sqlx::query_as(
            "SELECT o.id, o.term_id, o.course_id, o.name, o.enrollment_code, o.status, o.created_by, o.created_at, o.updated_at \
             FROM offerings o WHERE EXISTS (SELECT 1 FROM offering_members om WHERE om.offering_id = o.id AND om.student_id = ? AND om.status = 'active') \
             AND (? IS NULL OR o.term_id = ?) AND (? IS NULL OR o.status = ?) AND (? IS NULL OR o.course_id = ?) ORDER BY o.id DESC",
        )
        .bind(user.id)
        .bind(params.term_id)
        .bind(params.term_id)
        .bind(params.status.clone())
        .bind(params.status.clone())
        .bind(course_filter)
        .bind(course_filter)
        .fetch_all(&state.db)
        .await?
    };
    let mut offerings = Vec::with_capacity(rows.len());
    for row in &rows {
        offerings.push(offering_payload(&state.db, row, &user, false).await?);
    }
    Ok(Json(
        serde_json::json!({"count": offerings.len(), "offerings": offerings}),
    ))
}

async fn fetch_course_by_uuid(pool: &sqlx::SqlitePool, uuid: &str) -> ApiResult<Option<CourseRow>> {
    let row: Option<(i64, String, String, String, String)> = sqlx::query_as(
        "SELECT id, course_uuid, name, category, status FROM courses WHERE course_uuid = ?",
    )
    .bind(uuid)
    .fetch_optional(pool)
    .await?;
    Ok(
        row.map(|(id, course_uuid, name, category, status)| CourseRow {
            id,
            course_uuid,
            name,
            category,
            status,
        }),
    )
}

#[derive(Debug, Deserialize)]
struct JoinRequest {
    enrollment_code: String,
}

async fn join_offering(
    State(state): State<AppState>,
    user: AuthUser,
    ApiJson(payload): ApiJson<JoinRequest>,
) -> ApiResult<Json<OfferingResponse>> {
    if user.role != "student" {
        return Err(ApiError::forbidden("只有学生可以使用邀请码加入教学班"));
    }
    let normalized = payload.enrollment_code.trim();
    if normalized.is_empty() {
        return Err(ApiError::not_found("邀请码无效"));
    }
    let offering: Option<OfferingRow> = sqlx::query_as(
        "SELECT id, term_id, course_id, name, enrollment_code, status, created_by, created_at, updated_at FROM offerings WHERE enrollment_code = ?",
    )
    .bind(normalized)
    .fetch_optional(&state.db)
    .await?;
    let Some(offering) = offering else {
        return Err(ApiError::not_found("邀请码无效"));
    };
    if offering.status != "active" {
        return Err(ApiError::new(
            StatusCode::GONE,
            "gone",
            "邀请码已过期（教学班不在进行中）",
        ));
    }
    let term = get_term_row(&state.db, offering.term_id).await?;
    if term.status != "active" {
        return Err(ApiError::new(
            StatusCode::GONE,
            "gone",
            "邀请码已过期（学期已结束）",
        ));
    }
    if !term.end_date.trim().is_empty() {
        let today = chrono::Utc::now().format("%Y-%m-%d").to_string();
        if today.as_str() > term.end_date.trim() {
            return Err(ApiError::new(
                StatusCode::GONE,
                "gone",
                "邀请码已过期（教学班已结束）",
            ));
        }
    }
    let existing: Option<(i64, String)> = sqlx::query_as(
        "SELECT id, status FROM offering_members WHERE offering_id = ? AND student_id = ? ORDER BY id DESC LIMIT 1",
    )
    .bind(offering.id)
    .bind(user.id)
    .fetch_optional(&state.db)
    .await?;
    let now = now_iso();
    match existing {
        Some((_, status)) if status == "active" => {
            return Err(ApiError::conflict("你已加入该教学班"));
        }
        Some((member_id, _)) => {
            sqlx::query(
                "UPDATE offering_members SET status = 'active', joined_at = ?, left_at = NULL WHERE id = ?",
            )
            .bind(&now)
            .bind(member_id)
            .execute(&state.db)
            .await?;
        }
        None => {
            sqlx::query(
                "INSERT INTO offering_members(offering_id, student_id, status, joined_at, left_at) VALUES (?, ?, 'active', ?, NULL)",
            )
            .bind(offering.id)
            .bind(user.id)
            .bind(&now)
            .execute(&state.db)
            .await?;
        }
    }
    Ok(Json(
        offering_payload(&state.db, &offering, &user, true).await?,
    ))
}

async fn get_offering(
    State(state): State<AppState>,
    user: AuthUser,
    Path(offering_id): Path<i64>,
) -> ApiResult<Json<OfferingResponse>> {
    let offering = get_offering_or_404(&state.db, offering_id).await?;
    require_offering_view(&state.db, &user, offering_id).await?;
    Ok(Json(
        offering_payload(&state.db, &offering, &user, true).await?,
    ))
}

#[derive(Debug, Deserialize)]
struct OfferingUpdate {
    section_name: Option<String>,
    name: Option<String>,
    enrollment_code: Option<String>,
    status: Option<String>,
    #[serde(default)]
    start_date: Option<String>,
    #[serde(default)]
    end_date: Option<String>,
}

async fn update_offering(
    State(state): State<AppState>,
    user: AuthUser,
    Path(offering_id): Path<i64>,
    ApiJson(payload): ApiJson<OfferingUpdate>,
) -> ApiResult<Json<OfferingResponse>> {
    let offering = get_offering_or_404(&state.db, offering_id).await?;
    require_offering_manager(&state.db, &user, offering_id).await?;
    let course = fetch_course(&state.db, offering.course_id)
        .await?
        .ok_or_else(|| ApiError::not_found("课程不存在"))?;
    let mut name = offering.name.clone();
    if let Some(value) = payload.name {
        let trimmed = value.trim().to_string();
        if trimmed.is_empty() {
            return Err(ApiError::unprocessable("name 不能为空"));
        }
        name = trimmed;
    } else if let Some(value) = payload.section_name {
        let trimmed = value.trim().to_string();
        if trimmed.is_empty() {
            return Err(ApiError::unprocessable("section_name 不能为空"));
        }
        name = format!("{} {}", course.name, trimmed);
    }
    let mut enrollment_code = offering.enrollment_code.clone();
    if let Some(value) = payload.enrollment_code {
        let trimmed = value.trim().to_string();
        if trimmed.is_empty() {
            return Err(ApiError::unprocessable("enrollment_code 不能为空"));
        }
        if trimmed.chars().count() > 64 {
            return Err(ApiError::unprocessable("邀请码过长"));
        }
        enrollment_code = trimmed;
    }
    let status = match payload.status {
        Some(value) => {
            if value.trim().is_empty() {
                return Err(ApiError::unprocessable("status 不能为空"));
            }
            validate_offering_status(value.trim())?
        }
        None => offering.status.clone(),
    };
    if let Some(value) = payload.start_date.as_deref() {
        let _ = parse_date_field(value, "开始日期")?;
    }
    if let Some(value) = payload.end_date.as_deref() {
        let _ = parse_date_field(value, "结束日期")?;
    }
    sqlx::query(
        "UPDATE offerings SET name = ?, enrollment_code = ?, status = ?, updated_at = ? WHERE id = ?",
    )
    .bind(&name)
    .bind(&enrollment_code)
    .bind(&status)
    .bind(now_iso())
    .bind(offering_id)
    .execute(&state.db)
    .await
    .map_err(|e| {
        if e.to_string().contains("UNIQUE") {
            ApiError::conflict("邀请码已被使用，请更换")
        } else {
            ApiError::from(e)
        }
    })?;
    let updated = get_offering_or_404(&state.db, offering_id).await?;
    Ok(Json(
        offering_payload(&state.db, &updated, &user, true).await?,
    ))
}

async fn archive_offering(
    State(state): State<AppState>,
    user: AuthUser,
    Path(offering_id): Path<i64>,
) -> ApiResult<Json<OfferingResponse>> {
    let offering = get_offering_or_404(&state.db, offering_id).await?;
    require_offering_manager(&state.db, &user, offering_id).await?;
    let _ = offering;
    sqlx::query("UPDATE offerings SET status = 'archived', updated_at = ? WHERE id = ?")
        .bind(now_iso())
        .bind(offering_id)
        .execute(&state.db)
        .await?;
    let updated = get_offering_or_404(&state.db, offering_id).await?;
    Ok(Json(
        offering_payload(&state.db, &updated, &user, true).await?,
    ))
}

async fn list_offering_cohorts(
    State(state): State<AppState>,
    user: AuthUser,
    Path(offering_id): Path<i64>,
) -> ApiResult<Json<serde_json::Value>> {
    let _ = get_offering_or_404(&state.db, offering_id).await?;
    require_offering_teacher(&state.db, &user, offering_id).await?;
    let cohorts = fetch_offering_cohorts(&state.db, offering_id).await?;
    Ok(Json(
        serde_json::json!({"count": cohorts.len(), "cohorts": cohorts}),
    ))
}

#[derive(Debug, Deserialize)]
struct CohortLinkRequest {
    cohort_id: i64,
}

async fn sync_cohort_rows(
    tx: &mut sqlx::Transaction<'_, Sqlite>,
    offering_id: i64,
    cohort_id: i64,
) -> ApiResult<i64> {
    let members: Vec<(i64,)> = sqlx::query_as(
        "SELECT student_id FROM cohort_members WHERE cohort_id = ? AND status = 'active'",
    )
    .bind(cohort_id)
    .fetch_all(&mut **tx)
    .await?;
    let now = now_iso();
    let mut added = 0i64;
    for (student_id,) in members {
        let exists: Option<(i64,)> = sqlx::query_as(
            "SELECT id FROM offering_members WHERE offering_id = ? AND student_id = ? LIMIT 1",
        )
        .bind(offering_id)
        .bind(student_id)
        .fetch_optional(&mut **tx)
        .await?;
        if exists.is_some() {
            continue;
        }
        sqlx::query(
            "INSERT INTO offering_members(offering_id, student_id, status, joined_at, left_at) VALUES (?, ?, 'active', ?, NULL)",
        )
        .bind(offering_id)
        .bind(student_id)
        .bind(&now)
        .execute(&mut **tx)
        .await?;
        added += 1;
    }
    Ok(added)
}

async fn cohort_link_payload(
    pool: &sqlx::SqlitePool,
    cohort_id: i64,
) -> ApiResult<OfferingCohortResponse> {
    let row: Option<(i64, String, String, String, String, String, String)> = sqlx::query_as(
        "SELECT id, name, cohort_code, major, grade, status, created_at FROM cohorts WHERE id = ?",
    )
    .bind(cohort_id)
    .fetch_optional(pool)
    .await?;
    let (id, name, cohort_code, major, grade, status, created_at) =
        row.ok_or_else(|| ApiError::not_found("行政班不存在"))?;
    Ok(OfferingCohortResponse {
        id,
        cohort_id: id,
        name,
        cohort_code,
        major,
        grade,
        status,
        created_at,
    })
}

async fn link_offering_cohort(
    State(state): State<AppState>,
    user: AuthUser,
    Path(offering_id): Path<i64>,
    ApiJson(payload): ApiJson<CohortLinkRequest>,
) -> ApiResult<Json<serde_json::Value>> {
    let offering = get_offering_or_404(&state.db, offering_id).await?;
    require_offering_manager(&state.db, &user, offering_id).await?;
    if offering.status == "archived" {
        return Err(ApiError::conflict("教学班已归档，不能关联新行政班"));
    }
    let cohort: Option<(i64, String)> =
        sqlx::query_as("SELECT id, status FROM cohorts WHERE id = ?")
            .bind(payload.cohort_id)
            .fetch_optional(&state.db)
            .await?;
    let Some((cohort_id, cohort_status)) = cohort else {
        return Err(ApiError::not_found("行政班不存在"));
    };
    if cohort_status != "active" {
        return Err(ApiError::conflict("只能关联有效状态的行政班"));
    }
    let mut tx = state.db.begin().await?;
    sqlx::query("INSERT OR IGNORE INTO offering_cohorts(offering_id, cohort_id) VALUES (?, ?)")
        .bind(offering_id)
        .bind(cohort_id)
        .execute(&mut *tx)
        .await?;
    let added = sync_cohort_rows(&mut tx, offering_id, cohort_id).await?;
    tx.commit().await?;
    let link = cohort_link_payload(&state.db, cohort_id).await?;
    let updated = get_offering_or_404(&state.db, offering_id).await?;
    let offering_payload = offering_payload(&state.db, &updated, &user, true).await?;
    Ok(Json(serde_json::json!({
        "link": link,
        "added_count": added,
        "offering": offering_payload,
    })))
}

async fn sync_offering_cohort(
    State(state): State<AppState>,
    user: AuthUser,
    Path((offering_id, cohort_id)): Path<(i64, i64)>,
) -> ApiResult<Json<serde_json::Value>> {
    let offering = get_offering_or_404(&state.db, offering_id).await?;
    require_offering_manager(&state.db, &user, offering_id).await?;
    if offering.status == "archived" {
        return Err(ApiError::conflict("教学班已归档，不能同步名单"));
    }
    let link: Option<(i64,)> = sqlx::query_as(
        "SELECT cohort_id FROM offering_cohorts WHERE offering_id = ? AND cohort_id = ?",
    )
    .bind(offering_id)
    .bind(cohort_id)
    .fetch_optional(&state.db)
    .await?;
    if link.is_none() {
        return Err(ApiError::not_found("该行政班未关联到当前教学班"));
    }
    let mut tx = state.db.begin().await?;
    let added = sync_cohort_rows(&mut tx, offering_id, cohort_id).await?;
    tx.commit().await?;
    let updated = get_offering_or_404(&state.db, offering_id).await?;
    let offering_payload = offering_payload(&state.db, &updated, &user, true).await?;
    Ok(Json(
        serde_json::json!({"added_count": added, "offering": offering_payload}),
    ))
}

async fn unlink_offering_cohort(
    State(state): State<AppState>,
    user: AuthUser,
    Path((offering_id, cohort_id)): Path<(i64, i64)>,
) -> ApiResult<Json<serde_json::Value>> {
    let _ = get_offering_or_404(&state.db, offering_id).await?;
    require_offering_manager(&state.db, &user, offering_id).await?;
    let link: Option<(i64,)> = sqlx::query_as(
        "SELECT cohort_id FROM offering_cohorts WHERE offering_id = ? AND cohort_id = ?",
    )
    .bind(offering_id)
    .bind(cohort_id)
    .fetch_optional(&state.db)
    .await?;
    if link.is_none() {
        return Err(ApiError::not_found("该行政班未关联到当前教学班"));
    }
    sqlx::query("DELETE FROM offering_cohorts WHERE offering_id = ? AND cohort_id = ?")
        .bind(offering_id)
        .bind(cohort_id)
        .execute(&state.db)
        .await?;
    let updated = get_offering_or_404(&state.db, offering_id).await?;
    let offering_payload = offering_payload(&state.db, &updated, &user, true).await?;
    Ok(Json(
        serde_json::json!({"deleted": cohort_id, "offering": offering_payload}),
    ))
}

async fn list_offering_teachers(
    State(state): State<AppState>,
    user: AuthUser,
    Path(offering_id): Path<i64>,
) -> ApiResult<Json<serde_json::Value>> {
    let _ = get_offering_or_404(&state.db, offering_id).await?;
    require_offering_teacher(&state.db, &user, offering_id).await?;
    let rows = fetch_teachers(&state.db, offering_id).await?;
    let teachers: Vec<TeacherResponse> = rows.iter().map(teacher_payload).collect();
    let active_count = teachers.iter().filter(|t| t.is_active).count();
    Ok(Json(serde_json::json!({
        "count": teachers.len(),
        "teachers": teachers,
        "active_count": active_count,
    })))
}

#[derive(Debug, Deserialize)]
struct TeacherAssignRequest {
    teacher_id: Option<i64>,
    email: Option<String>,
    #[serde(default = "default_teaching_role")]
    teaching_role: String,
}

fn default_teaching_role() -> String {
    "instructor".to_string()
}

#[derive(Debug, Deserialize)]
struct TeacherUpdateRequest {
    teaching_role: String,
}

fn validate_teaching_role(value: &str) -> ApiResult<String> {
    if matches!(value, "lead" | "instructor" | "assistant") {
        Ok(value.to_string())
    } else {
        Err(ApiError::unprocessable(
            "教学角色必须是 lead/instructor/assistant",
        ))
    }
}

async fn assign_teacher_impl(
    pool: &sqlx::SqlitePool,
    offering_id: i64,
    teacher_id: i64,
    teaching_role: &str,
) -> ApiResult<TeacherResponse> {
    let role = validate_teaching_role(teaching_role)?;
    let offering = get_offering_or_404(pool, offering_id).await?;
    if offering.status == "archived" {
        return Err(ApiError::conflict("教学班已归档，不能调整教师"));
    }
    let target = find_user_by_id(pool, teacher_id)
        .await?
        .ok_or_else(|| ApiError::not_found("教师用户不存在"))?;
    if !matches!(target.role.as_str(), "teacher" | "admin") {
        return Err(ApiError::unprocessable(
            "只有教师或管理员账号可以被分配为任课教师",
        ));
    }
    if target.is_active == 0 {
        return Err(ApiError::unprocessable("该教师账号已停用"));
    }
    let active: Option<(i64,)> = sqlx::query_as(
        "SELECT id FROM offering_teachers WHERE offering_id = ? AND teacher_id = ? AND is_active = 1 ORDER BY id DESC LIMIT 1",
    )
    .bind(offering_id)
    .bind(teacher_id)
    .fetch_optional(pool)
    .await?;
    if let Some((id,)) = active {
        sqlx::query("UPDATE offering_teachers SET teaching_role = ? WHERE id = ?")
            .bind(&role)
            .bind(id)
            .execute(pool)
            .await?;
        let row = fetch_single_teacher(pool, id).await?;
        return Ok(teacher_payload(&row));
    }
    let res = sqlx::query(
        "INSERT INTO offering_teachers(offering_id, teacher_id, teaching_role, is_active, assigned_at, ended_at) \
         VALUES (?, ?, ?, 1, ?, NULL)",
    )
    .bind(offering_id)
    .bind(teacher_id)
    .bind(&role)
    .bind(now_iso())
    .execute(pool)
    .await?;
    let row = fetch_single_teacher(pool, res.last_insert_rowid()).await?;
    Ok(teacher_payload(&row))
}

async fn assign_offering_teacher(
    State(state): State<AppState>,
    user: AuthUser,
    Path(offering_id): Path<i64>,
    ApiJson(payload): ApiJson<TeacherAssignRequest>,
) -> ApiResult<Json<TeacherResponse>> {
    let _ = get_offering_or_404(&state.db, offering_id).await?;
    require_offering_manager(&state.db, &user, offering_id).await?;
    let target = if let Some(id) = payload.teacher_id {
        Some(id)
    } else if let Some(email) = payload.email.as_deref().filter(|v| !v.trim().is_empty()) {
        find_user_by_email(&state.db, email).await?.map(|u| u.id)
    } else {
        return Err(ApiError::unprocessable("请提供 teacher_id 或 email"));
    };
    let Some(teacher_id) = target else {
        return Err(ApiError::not_found("教师用户不存在"));
    };
    let result =
        assign_teacher_impl(&state.db, offering_id, teacher_id, &payload.teaching_role).await?;
    Ok(Json(result))
}

async fn update_offering_teacher(
    State(state): State<AppState>,
    user: AuthUser,
    Path((offering_id, teacher_id)): Path<(i64, i64)>,
    ApiJson(payload): ApiJson<TeacherUpdateRequest>,
) -> ApiResult<Json<TeacherResponse>> {
    let _ = get_offering_or_404(&state.db, offering_id).await?;
    require_offering_manager(&state.db, &user, offering_id).await?;
    let _ = find_user_by_id(&state.db, teacher_id)
        .await?
        .ok_or_else(|| ApiError::not_found("教师用户不存在"))?;
    let result =
        assign_teacher_impl(&state.db, offering_id, teacher_id, &payload.teaching_role).await?;
    Ok(Json(result))
}

async fn remove_offering_teacher(
    State(state): State<AppState>,
    user: AuthUser,
    Path((offering_id, teacher_id)): Path<(i64, i64)>,
) -> ApiResult<Json<TeacherResponse>> {
    let _ = get_offering_or_404(&state.db, offering_id).await?;
    require_offering_manager(&state.db, &user, offering_id).await?;
    let active: Option<(i64,)> = sqlx::query_as(
        "SELECT id FROM offering_teachers WHERE offering_id = ? AND teacher_id = ? AND is_active = 1 ORDER BY id DESC LIMIT 1",
    )
    .bind(offering_id)
    .bind(teacher_id)
    .fetch_optional(&state.db)
    .await?;
    let Some((id,)) = active else {
        return Err(ApiError::not_found("该教师不在本教学班有效任职"));
    };
    sqlx::query("UPDATE offering_teachers SET is_active = 0, ended_at = ? WHERE id = ?")
        .bind(now_iso())
        .bind(id)
        .execute(&state.db)
        .await?;
    let row = fetch_single_teacher(&state.db, id).await?;
    Ok(Json(teacher_payload(&row)))
}

async fn cohort_synced_students(
    pool: &sqlx::SqlitePool,
    offering_id: i64,
) -> ApiResult<HashSet<i64>> {
    let rows: Vec<(i64,)> = sqlx::query_as(
        "SELECT DISTINCT cm.student_id FROM offering_cohorts oc \
         JOIN cohort_members cm ON cm.cohort_id = oc.cohort_id AND cm.status = 'active' \
         WHERE oc.offering_id = ?",
    )
    .bind(offering_id)
    .fetch_all(pool)
    .await?;
    Ok(rows.into_iter().map(|(id,)| id).collect())
}

async fn fetch_members(
    pool: &sqlx::SqlitePool,
    offering_id: i64,
    status: Option<&str>,
    query: Option<&str>,
) -> ApiResult<Vec<OfferingMemberResponse>> {
    let rows: Vec<(i64, i64, i64, String, String, String, String, String, Option<String>, String)> =
        sqlx::query_as(
            "SELECT om.id, om.offering_id, om.student_id, COALESCE(u.username, '') AS username, \
             COALESCE(u.email, '') AS email, COALESCE(u.role, '') AS role, COALESCE(u.avatar, '') AS avatar, \
             om.joined_at, om.left_at, om.status \
             FROM offering_members om LEFT JOIN users u ON u.id = om.student_id \
             WHERE om.offering_id = ? AND (? IS NULL OR om.status = ?) ORDER BY om.id ASC",
        )
        .bind(offering_id)
        .bind(status)
        .bind(status)
        .fetch_all(pool)
        .await?;
    let synced = cohort_synced_students(pool, offering_id).await?;
    let keyword = query
        .map(|q| q.trim().to_lowercase())
        .filter(|q| !q.is_empty());
    let mut result = Vec::new();
    for (id, offering_id, student_id, username, email, role, avatar, joined_at, left_at, status) in
        rows
    {
        let source = if synced.contains(&student_id) {
            "cohort_sync"
        } else {
            "manual"
        };
        let item = OfferingMemberResponse {
            id,
            offering_id,
            student_id,
            username,
            email,
            role,
            avatar,
            enrollment_source: source.to_string(),
            enrolled_at: joined_at,
            withdrawn_at: left_at,
            status,
            reactivated: None,
        };
        if let Some(kw) = &keyword {
            if !item.username.to_lowercase().contains(kw)
                && !item.email.to_lowercase().contains(kw)
                && !item.student_id.to_string().contains(kw)
            {
                continue;
            }
        }
        result.push(item);
    }
    Ok(result)
}

async fn fetch_member_by_id(
    pool: &sqlx::SqlitePool,
    member_id: i64,
) -> ApiResult<OfferingMemberResponse> {
    let row: Option<(i64, i64, i64, String, String, String, String, String, Option<String>, String)> =
        sqlx::query_as(
            "SELECT om.id, om.offering_id, om.student_id, COALESCE(u.username, '') AS username, \
             COALESCE(u.email, '') AS email, COALESCE(u.role, '') AS role, COALESCE(u.avatar, '') AS avatar, \
             om.joined_at, om.left_at, om.status \
             FROM offering_members om LEFT JOIN users u ON u.id = om.student_id WHERE om.id = ?",
        )
        .bind(member_id)
        .fetch_optional(pool)
        .await?;
    let (id, offering_id, student_id, username, email, role, avatar, joined_at, left_at, status) =
        row.ok_or_else(|| ApiError::not_found("成员记录不存在"))?;
    let synced = cohort_synced_students(pool, offering_id).await?;
    Ok(OfferingMemberResponse {
        id,
        offering_id,
        student_id,
        username,
        email,
        role,
        avatar,
        enrollment_source: if synced.contains(&student_id) {
            "cohort_sync".to_string()
        } else {
            "manual".to_string()
        },
        enrolled_at: joined_at,
        withdrawn_at: left_at,
        status,
        reactivated: None,
    })
}

#[derive(Debug, Deserialize)]
struct MemberListQuery {
    query: Option<String>,
    status: Option<String>,
}

async fn list_offering_members(
    State(state): State<AppState>,
    user: AuthUser,
    Path(offering_id): Path<i64>,
    Query(params): Query<MemberListQuery>,
) -> ApiResult<Json<serde_json::Value>> {
    let _ = get_offering_or_404(&state.db, offering_id).await?;
    require_offering_teacher(&state.db, &user, offering_id).await?;
    let status = params.status.unwrap_or_else(|| "active".to_string());
    let normalized = match status.trim() {
        "" | "all" => None,
        "withdrawn" => Some("removed".to_string()),
        other @ ("active" | "removed") => Some(other.to_string()),
        _ => return Err(ApiError::unprocessable("成员状态筛选无效")),
    };
    let members = fetch_members(
        &state.db,
        offering_id,
        normalized.as_deref(),
        params.query.as_deref(),
    )
    .await?;
    Ok(Json(
        serde_json::json!({"count": members.len(), "members": members}),
    ))
}

#[derive(Debug, Deserialize)]
struct MemberAddRequest {
    student_id: Option<i64>,
    email: Option<String>,
}

async fn add_offering_member(
    State(state): State<AppState>,
    user: AuthUser,
    Path(offering_id): Path<i64>,
    ApiJson(payload): ApiJson<MemberAddRequest>,
) -> ApiResult<Json<OfferingMemberResponse>> {
    let offering = get_offering_or_404(&state.db, offering_id).await?;
    require_offering_manager(&state.db, &user, offering_id).await?;
    if offering.status == "archived" {
        return Err(ApiError::conflict("教学班已归档，不能添加学生"));
    }
    let student = match (payload.student_id, payload.email.as_deref()) {
        (Some(id), _) => find_user_by_id(&state.db, id).await?,
        (None, Some(email)) if !email.trim().is_empty() => {
            find_user_by_email(&state.db, email).await?
        }
        _ => return Err(ApiError::unprocessable("请提供 student_id 或 email")),
    }
    .ok_or_else(|| ApiError::not_found("学生用户不存在"))?;
    if student.role != "student" {
        return Err(ApiError::unprocessable("只有学生账号可以加入教学班"));
    }
    if student.is_active == 0 {
        return Err(ApiError::unprocessable("该学生账号已停用"));
    }
    let existing: Option<(i64, String)> = sqlx::query_as(
        "SELECT id, status FROM offering_members WHERE offering_id = ? AND student_id = ? ORDER BY id DESC LIMIT 1",
    )
    .bind(offering_id)
    .bind(student.id)
    .fetch_optional(&state.db)
    .await?;
    let now = now_iso();
    let (member_id, reactivated) = match existing {
        Some((_, status)) if status == "active" => {
            return Err(ApiError::conflict("该学生已在本教学班"));
        }
        Some((id, _)) => {
            sqlx::query(
                "UPDATE offering_members SET status = 'active', joined_at = ?, left_at = NULL WHERE id = ?",
            )
            .bind(&now)
            .bind(id)
            .execute(&state.db)
            .await?;
            (id, true)
        }
        None => {
            let res = sqlx::query(
                "INSERT INTO offering_members(offering_id, student_id, status, joined_at, left_at) VALUES (?, ?, 'active', ?, NULL)",
            )
            .bind(offering_id)
            .bind(student.id)
            .bind(&now)
            .execute(&state.db)
            .await?;
            (res.last_insert_rowid(), false)
        }
    };
    let mut item = fetch_member_by_id(&state.db, member_id).await?;
    item.reactivated = Some(reactivated);
    Ok(Json(item))
}

async fn remove_offering_member(
    State(state): State<AppState>,
    user: AuthUser,
    Path((offering_id, student_id)): Path<(i64, i64)>,
) -> ApiResult<Json<OfferingMemberResponse>> {
    let _ = get_offering_or_404(&state.db, offering_id).await?;
    require_offering_manager(&state.db, &user, offering_id).await?;
    let active: Option<(i64,)> = sqlx::query_as(
        "SELECT id FROM offering_members WHERE offering_id = ? AND student_id = ? AND status = 'active' ORDER BY id DESC LIMIT 1",
    )
    .bind(offering_id)
    .bind(student_id)
    .fetch_optional(&state.db)
    .await?;
    let Some((id,)) = active else {
        return Err(ApiError::not_found("该学生不在本教学班"));
    };
    sqlx::query("UPDATE offering_members SET status = 'removed', left_at = ? WHERE id = ?")
        .bind(now_iso())
        .bind(id)
        .execute(&state.db)
        .await?;
    Ok(Json(fetch_member_by_id(&state.db, id).await?))
}

// ---------------------------------------------------------------------------
// Teaching dashboard overview and user search
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, Serialize)]
struct Activity {
    kind: String,
    title: String,
    offering_id: Option<i64>,
    offering_name: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    task_type: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    student_id: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    submission_id: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    grading_status: Option<String>,
    at: Option<String>,
}

#[derive(Debug, Serialize)]
struct TeachingOverviewResponse {
    current_term: Option<TermResponse>,
    offering_count: usize,
    student_count: usize,
    pending_grading_count: i64,
    experiment_task_count: i64,
    open_task_count: i64,
    recent_activities: Vec<Activity>,
}

#[derive(Debug, Deserialize)]
struct OverviewQuery {
    term_id: Option<i64>,
}

async fn teaching_overview(
    State(state): State<AppState>,
    user: AuthUser,
    Query(params): Query<OverviewQuery>,
) -> ApiResult<Json<TeachingOverviewResponse>> {
    user.require_teacher()?;
    let term = if let Some(term_id) = params.term_id {
        Some(get_term_row(&state.db, term_id).await?)
    } else {
        current_term_row(&state.db).await?
    };
    let Some(term) = term else {
        return Ok(Json(TeachingOverviewResponse {
            current_term: None,
            offering_count: 0,
            student_count: 0,
            pending_grading_count: 0,
            experiment_task_count: 0,
            open_task_count: 0,
            recent_activities: Vec::new(),
        }));
    };
    let offering_rows: Vec<OfferingRow> = if user.is_admin() {
        sqlx::query_as(
            "SELECT id, term_id, course_id, name, enrollment_code, status, created_by, created_at, updated_at FROM offerings WHERE term_id = ?",
        )
        .bind(term.id)
        .fetch_all(&state.db)
        .await?
    } else {
        sqlx::query_as(
            "SELECT o.id, o.term_id, o.course_id, o.name, o.enrollment_code, o.status, o.created_by, o.created_at, o.updated_at \
             FROM offerings o WHERE o.term_id = ? AND EXISTS (SELECT 1 FROM offering_teachers ot WHERE ot.offering_id = o.id AND ot.teacher_id = ? AND ot.is_active = 1)",
        )
        .bind(term.id)
        .bind(user.id)
        .fetch_all(&state.db)
        .await?
    };
    let offering_ids: Vec<i64> = offering_rows.iter().map(|o| o.id).collect();
    if offering_ids.is_empty() {
        return Ok(Json(TeachingOverviewResponse {
            current_term: Some(term_payload(&term)),
            offering_count: 0,
            student_count: 0,
            pending_grading_count: 0,
            experiment_task_count: 0,
            open_task_count: 0,
            recent_activities: Vec::new(),
        }));
    }
    let mut member_qb = QueryBuilder::<Sqlite>::new(
        "SELECT offering_id, student_id FROM offering_members WHERE status = 'active' AND offering_id IN (",
    );
    {
        let mut sep = member_qb.separated(", ");
        for id in &offering_ids {
            sep.push_bind(*id);
        }
    }
    member_qb.push(")");
    let member_rows: Vec<(i64, i64)> = member_qb.build_query_as().fetch_all(&state.db).await?;
    let member_pairs: HashSet<(i64, i64)> = member_rows.iter().copied().collect();
    let student_ids: HashSet<i64> = member_rows.iter().map(|(_, sid)| *sid).collect();

    let mut task_qb = QueryBuilder::<Sqlite>::new(
        "SELECT id, offering_id, task_type, title, status, due_at, updated_at FROM teaching_tasks WHERE offering_id IN (",
    );
    {
        let mut sep = task_qb.separated(", ");
        for id in &offering_ids {
            sep.push_bind(*id);
        }
    }
    task_qb.push(")");
    let task_rows: Vec<(i64, i64, String, String, String, Option<String>, String)> =
        task_qb.build_query_as().fetch_all(&state.db).await?;
    let task_map: HashMap<i64, (i64, String, String)> = task_rows
        .iter()
        .map(|(id, offering_id, task_type, title, _, _, _)| {
            (*id, (*offering_id, task_type.clone(), title.clone()))
        })
        .collect();
    let offering_name_map: HashMap<i64, String> = offering_rows
        .iter()
        .map(|o| (o.id, o.name.clone()))
        .collect();
    let now = now_iso();
    let open_task_count = task_rows
        .iter()
        .filter(|(_, _, _, _, status, due_at, _)| {
            status == "published"
                && due_at
                    .as_deref()
                    .map(|d| !is_past_str(d, &now))
                    .unwrap_or(true)
        })
        .count() as i64;
    let experiment_task_count = task_rows
        .iter()
        .filter(|(_, _, tt, _, status, _, _)| tt == "experiment" && status != "draft")
        .count() as i64;

    let task_ids: Vec<i64> = task_map.keys().copied().collect();
    let mut pending_grading_count = 0i64;
    let mut submission_activities: Vec<(String, Activity)> = Vec::new();
    if !task_ids.is_empty() {
        let mut sub_qb = QueryBuilder::<Sqlite>::new(
            "SELECT id, task_id, student_id, status, submitted_at, updated_at FROM task_submissions WHERE status IN ('submitted', 'graded') AND task_id IN (",
        );
        {
            let mut sep = sub_qb.separated(", ");
            for id in &task_ids {
                sep.push_bind(*id);
            }
        }
        sub_qb.push(") ORDER BY COALESCE(submitted_at, updated_at) DESC, id DESC");
        let sub_rows: Vec<(i64, i64, i64, String, Option<String>, String)> =
            sub_qb.build_query_as().fetch_all(&state.db).await?;
        for (id, task_id, student_id, status, submitted_at, updated_at) in sub_rows {
            let Some((offering_id, task_type, title)) = task_map.get(&task_id) else {
                continue;
            };
            if !member_pairs.contains(&(*offering_id, student_id)) {
                continue;
            }
            if matches!(task_type.as_str(), "assignment" | "experiment") && status == "submitted" {
                pending_grading_count += 1;
            }
            if submission_activities.len() < 10 {
                let at = submitted_at.or(Some(updated_at));
                submission_activities.push((
                    at.clone().unwrap_or_default(),
                    Activity {
                        kind: "submission".to_string(),
                        title: title.clone(),
                        offering_id: Some(*offering_id),
                        offering_name: offering_name_map
                            .get(offering_id)
                            .cloned()
                            .unwrap_or_default(),
                        task_type: None,
                        student_id: Some(student_id),
                        submission_id: Some(id),
                        grading_status: Some(crate::teaching::map_grading_status(&status)),
                        at,
                    },
                ));
            }
        }
    }
    let mut task_activities: Vec<(String, Activity)> = Vec::new();
    for (id, offering_id, task_type, title, status, _, updated_at) in task_rows {
        if status == "published" {
            task_activities.push((
                updated_at.clone(),
                Activity {
                    kind: "task_published".to_string(),
                    title,
                    offering_id: Some(offering_id),
                    offering_name: offering_name_map
                        .get(&offering_id)
                        .cloned()
                        .unwrap_or_default(),
                    task_type: Some(task_type),
                    student_id: None,
                    submission_id: Some(id),
                    grading_status: None,
                    at: Some(updated_at),
                },
            ));
        }
    }
    task_activities.sort_by(|a, b| b.0.cmp(&a.0));
    task_activities.truncate(5);
    let mut activities: Vec<(String, Activity)> = submission_activities;
    activities.extend(task_activities);
    activities.sort_by(|a, b| b.0.cmp(&a.0));
    activities.truncate(10);

    Ok(Json(TeachingOverviewResponse {
        current_term: Some(term_payload(&term)),
        offering_count: offering_rows.len(),
        student_count: student_ids.len(),
        pending_grading_count,
        experiment_task_count,
        open_task_count,
        recent_activities: activities.into_iter().map(|(_, a)| a).collect(),
    }))
}

fn is_past_str(iso: &str, now: &str) -> bool {
    if let Ok(dt) = chrono::DateTime::parse_from_rfc3339(iso) {
        if let Ok(now_dt) = chrono::DateTime::parse_from_rfc3339(now) {
            return now_dt.with_timezone(&chrono::Utc) > dt.with_timezone(&chrono::Utc);
        }
    }
    now > iso
}

#[derive(Debug, Deserialize)]
struct UserSearchQuery {
    role: Option<String>,
    query: Option<String>,
    limit: Option<i64>,
}

async fn search_users(
    State(state): State<AppState>,
    user: AuthUser,
    Query(params): Query<UserSearchQuery>,
) -> ApiResult<Json<serde_json::Value>> {
    user.require_teacher()?;
    let role = params.role.filter(|v| !v.trim().is_empty());
    if let Some(r) = role.as_deref() {
        if !matches!(r, "student" | "teacher" | "admin") {
            return Err(ApiError::unprocessable("角色筛选无效"));
        }
    }
    let limit = params.limit.unwrap_or(20);
    if !(1..=50).contains(&limit) {
        return Err(ApiError::unprocessable("limit 必须在 1 到 50 之间"));
    }
    let keyword = params.query.unwrap_or_default().trim().to_lowercase();
    let rows: Vec<(i64, String, String, String)> = sqlx::query_as(
        "SELECT id, username, email, role FROM users WHERE is_active = 1 AND (? IS NULL OR role = ?) ORDER BY id ASC",
    )
    .bind(role.clone())
    .bind(role.clone())
    .fetch_all(&state.db)
    .await?;
    let mut users: Vec<serde_json::Value> = Vec::new();
    for (id, username, email, role) in rows {
        if !keyword.is_empty()
            && !username.to_lowercase().contains(&keyword)
            && !email.to_lowercase().contains(&keyword)
            && !id.to_string().contains(&keyword)
        {
            continue;
        }
        users.push(serde_json::json!({
            "id": id,
            "username": username,
            "email": email,
            "role": role,
        }));
        if users.len() >= limit as usize {
            break;
        }
    }
    Ok(Json(
        serde_json::json!({"count": users.len(), "users": users}),
    ))
}

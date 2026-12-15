use axum::extract::{Path, Query, State};
use axum::routing::{delete, get, post};
use axum::{Json, Router};
use serde::{Deserialize, Serialize};

use crate::app::AppState;
use crate::auth::tokens::AuthUser;
use crate::error::{ApiError, ApiJson, ApiResult};
use crate::teaching::{double_option, find_user_by_email, find_user_by_id, now_iso};

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/cohorts", get(list_cohorts).post(create_cohort))
        .route("/cohorts/{cohort_id}", get(get_cohort).patch(update_cohort))
        .route("/cohorts/{cohort_id}/archive", post(archive_cohort))
        .route(
            "/cohorts/{cohort_id}/members",
            get(list_members).post(add_member),
        )
        .route(
            "/cohorts/{cohort_id}/members/{user_id}",
            delete(remove_member),
        )
        .route(
            "/cohorts/{cohort_id}/members/{user_id}/transfer",
            post(transfer_member),
        )
}

#[derive(Debug, Clone, sqlx::FromRow)]
struct CohortRow {
    id: i64,
    name: String,
    cohort_code: String,
    major: String,
    grade: String,
    enrollment_year: Option<i64>,
    status: String,
    created_at: String,
    updated_at: String,
}

#[derive(Debug, Clone, Serialize)]
struct CohortResponse {
    id: i64,
    name: String,
    cohort_code: String,
    major: String,
    grade: String,
    enrollment_year: Option<i64>,
    status: String,
    created_at: String,
    updated_at: String,
    member_count: i64,
}

#[derive(Debug, Clone, sqlx::FromRow)]
struct CohortMemberRow {
    id: i64,
    cohort_id: i64,
    user_id: i64,
    username: String,
    email: String,
    role: String,
    joined_at: String,
    left_at: Option<String>,
    status: String,
}

#[derive(Debug, Clone, Serialize)]
struct CohortMemberResponse {
    id: i64,
    cohort_id: i64,
    user_id: i64,
    username: String,
    email: String,
    role: String,
    joined_at: String,
    left_at: Option<String>,
    status: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    cohort_name: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    cohort_code: Option<String>,
}

fn member_payload(row: &CohortMemberRow) -> CohortMemberResponse {
    CohortMemberResponse {
        id: row.id,
        cohort_id: row.cohort_id,
        user_id: row.user_id,
        username: row.username.clone(),
        email: row.email.clone(),
        role: row.role.clone(),
        joined_at: row.joined_at.clone(),
        left_at: row.left_at.clone(),
        status: row.status.clone(),
        cohort_name: None,
        cohort_code: None,
    }
}

async fn get_cohort_row(pool: &sqlx::SqlitePool, cohort_id: i64) -> ApiResult<CohortRow> {
    sqlx::query_as::<_, CohortRow>(
        "SELECT id, name, cohort_code, major, grade, enrollment_year, status, created_at, updated_at FROM cohorts WHERE id = ?",
    )
    .bind(cohort_id)
    .fetch_optional(pool)
    .await?
    .ok_or_else(|| ApiError::not_found("行政班不存在"))
}

async fn active_member_count(pool: &sqlx::SqlitePool, cohort_id: i64) -> ApiResult<i64> {
    let (count,): (i64,) = sqlx::query_as(
        "SELECT COUNT(*) FROM cohort_members WHERE cohort_id = ? AND status = 'active'",
    )
    .bind(cohort_id)
    .fetch_one(pool)
    .await?;
    Ok(count)
}

async fn cohort_response(pool: &sqlx::SqlitePool, row: &CohortRow) -> ApiResult<CohortResponse> {
    let member_count = active_member_count(pool, row.id).await?;
    Ok(CohortResponse {
        id: row.id,
        name: row.name.clone(),
        cohort_code: row.cohort_code.clone(),
        major: row.major.clone(),
        grade: row.grade.clone(),
        enrollment_year: row.enrollment_year,
        status: row.status.clone(),
        created_at: row.created_at.clone(),
        updated_at: row.updated_at.clone(),
        member_count,
    })
}

async fn fetch_members(
    pool: &sqlx::SqlitePool,
    cohort_id: i64,
    status: Option<&str>,
) -> ApiResult<Vec<CohortMemberRow>> {
    let rows: Vec<CohortMemberRow> = sqlx::query_as(
        "SELECT cm.id, cm.cohort_id, cm.student_id AS user_id, COALESCE(u.username, '') AS username, \
         COALESCE(u.email, '') AS email, COALESCE(u.role, '') AS role, cm.joined_at, cm.left_at, cm.status \
         FROM cohort_members cm LEFT JOIN users u ON u.id = cm.student_id \
         WHERE cm.cohort_id = ? AND (? IS NULL OR cm.status = ?) ORDER BY cm.id DESC",
    )
    .bind(cohort_id)
    .bind(status)
    .bind(status)
    .fetch_all(pool)
    .await?;
    Ok(rows)
}

async fn fetch_member_row(pool: &sqlx::SqlitePool, member_id: i64) -> ApiResult<CohortMemberRow> {
    sqlx::query_as::<_, CohortMemberRow>(
        "SELECT cm.id, cm.cohort_id, cm.student_id AS user_id, COALESCE(u.username, '') AS username, \
         COALESCE(u.email, '') AS email, COALESCE(u.role, '') AS role, cm.joined_at, cm.left_at, cm.status \
         FROM cohort_members cm LEFT JOIN users u ON u.id = cm.student_id WHERE cm.id = ?",
    )
    .bind(member_id)
    .fetch_optional(pool)
    .await?
    .ok_or_else(|| ApiError::not_found("成员记录不存在"))
}

#[derive(Debug, Deserialize)]
struct StatusQuery {
    status: Option<String>,
}

async fn list_cohorts(
    State(state): State<AppState>,
    user: AuthUser,
    Query(params): Query<StatusQuery>,
) -> ApiResult<Json<serde_json::Value>> {
    user.require_teacher()?;
    let rows: Vec<CohortRow> = sqlx::query_as(
        "SELECT id, name, cohort_code, major, grade, enrollment_year, status, created_at, updated_at \
         FROM cohorts WHERE (? IS NULL OR status = ?) ORDER BY id DESC",
    )
    .bind(params.status.clone())
    .bind(params.status.clone())
    .fetch_all(&state.db)
    .await?;
    let mut cohorts = Vec::with_capacity(rows.len());
    for row in &rows {
        cohorts.push(cohort_response(&state.db, row).await?);
    }
    Ok(Json(
        serde_json::json!({"count": cohorts.len(), "cohorts": cohorts}),
    ))
}

async fn get_cohort(
    State(state): State<AppState>,
    user: AuthUser,
    Path(cohort_id): Path<i64>,
) -> ApiResult<Json<serde_json::Value>> {
    user.require_teacher()?;
    let row = get_cohort_row(&state.db, cohort_id).await?;
    let members = fetch_members(&state.db, cohort_id, None).await?;
    let active_count = members.iter().filter(|m| m.status == "active").count() as i64;
    let payload = CohortResponse {
        id: row.id,
        name: row.name,
        cohort_code: row.cohort_code,
        major: row.major,
        grade: row.grade,
        enrollment_year: row.enrollment_year,
        status: row.status,
        created_at: row.created_at,
        updated_at: row.updated_at,
        member_count: active_count,
    };
    let member_payloads: Vec<CohortMemberResponse> = members.iter().map(member_payload).collect();
    let mut value = serde_json::to_value(payload).map_err(|e| ApiError::internal(e.to_string()))?;
    if let Some(obj) = value.as_object_mut() {
        obj.insert(
            "members".to_string(),
            serde_json::to_value(member_payloads).map_err(|e| ApiError::internal(e.to_string()))?,
        );
    }
    Ok(Json(value))
}

#[derive(Debug, Deserialize)]
struct CohortCreate {
    name: Option<String>,
    cohort_code: Option<String>,
    major: Option<String>,
    grade: Option<String>,
    enrollment_year: Option<i64>,
    status: Option<String>,
}

fn validate_cohort_status(value: &str) -> ApiResult<String> {
    if matches!(value, "active" | "archived") {
        Ok(value.to_string())
    } else {
        Err(ApiError::unprocessable(
            "行政班状态必须是 active 或 archived",
        ))
    }
}

fn validate_enrollment_year(value: Option<i64>) -> ApiResult<Option<i64>> {
    if let Some(year) = value {
        if !(1900..=2200).contains(&year) {
            return Err(ApiError::unprocessable("入学年份超出有效范围"));
        }
    }
    Ok(value)
}

async fn create_cohort(
    State(state): State<AppState>,
    user: AuthUser,
    ApiJson(payload): ApiJson<CohortCreate>,
) -> ApiResult<Json<CohortResponse>> {
    user.require_admin()?;
    let name = payload.name.unwrap_or_default().trim().to_string();
    let cohort_code = payload.cohort_code.unwrap_or_default().trim().to_string();
    if name.is_empty() || cohort_code.is_empty() {
        return Err(ApiError::unprocessable("行政班名称和编码不能为空"));
    }
    if name.chars().count() > 200 || cohort_code.chars().count() > 64 {
        return Err(ApiError::unprocessable("行政班名称或编码过长"));
    }
    let status = validate_cohort_status(payload.status.as_deref().unwrap_or("active"))?;
    let enrollment_year = validate_enrollment_year(payload.enrollment_year)?;
    let now = now_iso();
    let res = sqlx::query(
        "INSERT INTO cohorts(name, cohort_code, major, grade, enrollment_year, status, created_at, updated_at) \
         VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
    )
    .bind(&name)
    .bind(&cohort_code)
    .bind(payload.major.unwrap_or_default().trim())
    .bind(payload.grade.unwrap_or_default().trim())
    .bind(enrollment_year)
    .bind(&status)
    .bind(&now)
    .bind(&now)
    .execute(&state.db)
    .await
    .map_err(|e| {
        if e.to_string().contains("UNIQUE") {
            ApiError::conflict("行政班编码已存在")
        } else {
            ApiError::from(e)
        }
    })?;
    let row = get_cohort_row(&state.db, res.last_insert_rowid()).await?;
    Ok(Json(cohort_response(&state.db, &row).await?))
}

#[derive(Debug, Deserialize)]
struct CohortUpdate {
    name: Option<String>,
    cohort_code: Option<String>,
    major: Option<String>,
    grade: Option<String>,
    #[serde(default, deserialize_with = "double_option")]
    enrollment_year: Option<Option<i64>>,
    status: Option<String>,
}

async fn update_cohort(
    State(state): State<AppState>,
    user: AuthUser,
    Path(cohort_id): Path<i64>,
    ApiJson(payload): ApiJson<CohortUpdate>,
) -> ApiResult<Json<CohortResponse>> {
    user.require_admin()?;
    let row = get_cohort_row(&state.db, cohort_id).await?;
    let mut name = row.name.clone();
    if let Some(value) = payload.name {
        let trimmed = value.trim().to_string();
        if trimmed.is_empty() {
            return Err(ApiError::unprocessable("行政班名称不能为空"));
        }
        name = trimmed;
    }
    let mut cohort_code = row.cohort_code.clone();
    if let Some(value) = payload.cohort_code {
        let trimmed = value.trim().to_string();
        if trimmed.is_empty() {
            return Err(ApiError::unprocessable("行政班编码不能为空"));
        }
        cohort_code = trimmed;
    }
    let major = payload
        .major
        .map(|v| v.trim().to_string())
        .unwrap_or(row.major);
    let grade = payload
        .grade
        .map(|v| v.trim().to_string())
        .unwrap_or(row.grade);
    let enrollment_year = match payload.enrollment_year {
        Some(value) => validate_enrollment_year(value)?,
        None => row.enrollment_year,
    };
    let status = match payload.status {
        Some(value) => validate_cohort_status(value.trim())?,
        None => row.status.clone(),
    };
    let now = now_iso();
    let mut tx = state.db.begin().await?;
    sqlx::query(
        "UPDATE cohorts SET name = ?, cohort_code = ?, major = ?, grade = ?, enrollment_year = ?, status = ?, updated_at = ? WHERE id = ?",
    )
    .bind(&name)
    .bind(&cohort_code)
    .bind(&major)
    .bind(&grade)
    .bind(enrollment_year)
    .bind(&status)
    .bind(&now)
    .bind(cohort_id)
    .execute(&mut *tx)
    .await
    .map_err(|e| {
        if e.to_string().contains("UNIQUE") {
            ApiError::conflict("行政班编码已存在")
        } else {
            ApiError::from(e)
        }
    })?;
    if status == "archived" {
        sqlx::query(
            "UPDATE cohort_members SET status = 'graduated', left_at = ? WHERE cohort_id = ? AND status = 'active'",
        )
        .bind(&now)
        .bind(cohort_id)
        .execute(&mut *tx)
        .await?;
    }
    tx.commit().await?;
    let updated = get_cohort_row(&state.db, cohort_id).await?;
    Ok(Json(cohort_response(&state.db, &updated).await?))
}

async fn archive_cohort(
    State(state): State<AppState>,
    user: AuthUser,
    Path(cohort_id): Path<i64>,
) -> ApiResult<Json<CohortResponse>> {
    user.require_admin()?;
    let _ = get_cohort_row(&state.db, cohort_id).await?;
    let now = now_iso();
    let mut tx = state.db.begin().await?;
    sqlx::query("UPDATE cohorts SET status = 'archived', updated_at = ? WHERE id = ?")
        .bind(&now)
        .bind(cohort_id)
        .execute(&mut *tx)
        .await?;
    sqlx::query(
        "UPDATE cohort_members SET status = 'graduated', left_at = ? WHERE cohort_id = ? AND status = 'active'",
    )
    .bind(&now)
    .bind(cohort_id)
    .execute(&mut *tx)
    .await?;
    tx.commit().await?;
    let updated = get_cohort_row(&state.db, cohort_id).await?;
    Ok(Json(cohort_response(&state.db, &updated).await?))
}

async fn list_members(
    State(state): State<AppState>,
    user: AuthUser,
    Path(cohort_id): Path<i64>,
    Query(params): Query<StatusQuery>,
) -> ApiResult<Json<serde_json::Value>> {
    user.require_teacher()?;
    let _ = get_cohort_row(&state.db, cohort_id).await?;
    let status = params.status.filter(|v| !v.trim().is_empty());
    let rows = fetch_members(&state.db, cohort_id, status.as_deref()).await?;
    let members: Vec<CohortMemberResponse> = rows.iter().map(member_payload).collect();
    Ok(Json(
        serde_json::json!({"count": members.len(), "members": members}),
    ))
}

#[derive(Debug, Deserialize)]
struct MemberAdd {
    student_id: Option<i64>,
    email: Option<String>,
}

async fn add_member(
    State(state): State<AppState>,
    user: AuthUser,
    Path(cohort_id): Path<i64>,
    ApiJson(payload): ApiJson<MemberAdd>,
) -> ApiResult<Json<CohortMemberResponse>> {
    user.require_admin()?;
    let cohort = get_cohort_row(&state.db, cohort_id).await?;
    if cohort.status != "active" {
        return Err(ApiError::conflict("行政班已归档，不能添加学生"));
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
        return Err(ApiError::unprocessable("只有学生账号可以加入行政班"));
    }
    if student.is_active == 0 {
        return Err(ApiError::unprocessable("该学生账号已停用"));
    }
    let active: Option<(i64, i64)> = sqlx::query_as(
        "SELECT id, cohort_id FROM cohort_members WHERE student_id = ? AND status = 'active' LIMIT 1",
    )
    .bind(student.id)
    .fetch_optional(&state.db)
    .await?;
    if let Some((_, existing_cohort)) = active {
        if existing_cohort == cohort_id {
            return Err(ApiError::conflict("该学生已在本行政班"));
        }
        return Err(ApiError::conflict("该学生当前已属于其他行政班，请使用转班"));
    }
    let now = now_iso();
    let res = sqlx::query(
        "INSERT INTO cohort_members(cohort_id, student_id, status, joined_at, left_at) VALUES (?, ?, 'active', ?, NULL)",
    )
    .bind(cohort_id)
    .bind(student.id)
    .bind(&now)
    .execute(&state.db)
    .await
    .map_err(|e| {
        if e.to_string().contains("UNIQUE") {
            ApiError::conflict("该学生已有有效行政班归属")
        } else {
            ApiError::from(e)
        }
    })?;
    let row = fetch_member_row(&state.db, res.last_insert_rowid()).await?;
    Ok(Json(member_payload(&row)))
}

async fn remove_member(
    State(state): State<AppState>,
    user: AuthUser,
    Path((cohort_id, user_id)): Path<(i64, i64)>,
) -> ApiResult<Json<CohortMemberResponse>> {
    user.require_admin()?;
    let _ = get_cohort_row(&state.db, cohort_id).await?;
    let row: Option<(i64,)> = sqlx::query_as(
        "SELECT id FROM cohort_members WHERE cohort_id = ? AND student_id = ? AND status = 'active' ORDER BY id DESC LIMIT 1",
    )
    .bind(cohort_id)
    .bind(user_id)
    .fetch_optional(&state.db)
    .await?;
    let Some((member_id,)) = row else {
        return Err(ApiError::not_found("该学生不在本行政班"));
    };
    sqlx::query("UPDATE cohort_members SET status = 'removed', left_at = ? WHERE id = ?")
        .bind(now_iso())
        .bind(member_id)
        .execute(&state.db)
        .await?;
    let updated = fetch_member_row(&state.db, member_id).await?;
    Ok(Json(member_payload(&updated)))
}

#[derive(Debug, Deserialize)]
struct TransferRequest {
    target_cohort_id: i64,
}

async fn transfer_member(
    State(state): State<AppState>,
    user: AuthUser,
    Path((cohort_id, user_id)): Path<(i64, i64)>,
    ApiJson(payload): ApiJson<TransferRequest>,
) -> ApiResult<Json<CohortMemberResponse>> {
    user.require_admin()?;
    let target_cohort_id = payload.target_cohort_id;
    if target_cohort_id <= 0 {
        return Err(ApiError::unprocessable("目标行政班无效"));
    }
    if target_cohort_id == cohort_id {
        return Err(ApiError::unprocessable("目标行政班不能与原行政班相同"));
    }
    let _ = get_cohort_row(&state.db, cohort_id).await?;
    let target = get_cohort_row(&state.db, target_cohort_id).await?;
    if target.status != "active" {
        return Err(ApiError::conflict("目标行政班已归档"));
    }
    let row: Option<(i64,)> = sqlx::query_as(
        "SELECT id FROM cohort_members WHERE cohort_id = ? AND student_id = ? AND status = 'active' ORDER BY id DESC LIMIT 1",
    )
    .bind(cohort_id)
    .bind(user_id)
    .fetch_optional(&state.db)
    .await?;
    let Some((old_id,)) = row else {
        return Err(ApiError::not_found("该学生不在本行政班"));
    };
    let now = now_iso();
    let mut tx = state.db.begin().await?;
    // Schema statuses only allow active/graduated/removed; archive/transfer release
    // active membership with graduated + left_at while retaining history.
    sqlx::query("UPDATE cohort_members SET status = 'graduated', left_at = ? WHERE id = ?")
        .bind(&now)
        .bind(old_id)
        .execute(&mut *tx)
        .await?;
    let res = sqlx::query(
        "INSERT INTO cohort_members(cohort_id, student_id, status, joined_at, left_at) VALUES (?, ?, 'active', ?, NULL)",
    )
    .bind(target_cohort_id)
    .bind(user_id)
    .bind(&now)
    .execute(&mut *tx)
    .await
    .map_err(|e| {
        if e.to_string().contains("UNIQUE") {
            ApiError::conflict("转班失败：学生已有有效行政班归属")
        } else {
            ApiError::from(e)
        }
    })?;
    let new_id = res.last_insert_rowid();
    tx.commit().await?;
    let mut member = member_payload(&fetch_member_row(&state.db, new_id).await?);
    member.cohort_name = Some(target.name);
    member.cohort_code = Some(target.cohort_code);
    Ok(Json(member))
}

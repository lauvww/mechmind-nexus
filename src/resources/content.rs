use axum::extract::{Path, Query, State};
use axum::routing::{get, post};
use axum::{Json, Router};
use serde::Deserialize;
use serde_json::{json, Value};
use sqlx::{FromRow, SqlitePool};

use crate::app::AppState;
use crate::auth::tokens::AuthUser;
use crate::courses::{can_edit_course, ensure_course_visible, get_course_by_uuid, Course};
use crate::db::now_iso;
use crate::error::{ApiError, ApiJson, ApiResult};

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/resources", get(list_resources))
        .route(
            "/resources/{resource_id}",
            get(get_resource).delete(delete_resource),
        )
        .route("/resources/{resource_id}/quiz-items", get(list_quiz_items))
        .route("/resources/{resource_id}/review", post(review_resource))
}

pub(crate) const RESOURCE_COLUMNS: &str = "r.id, r.course_id, r.kp_id, r.owner_user_id, r.resource_type, r.title, r.content_json, r.citations_json, r.status, CAST(r.degraded AS INTEGER) != 0 AS degraded, r.validation_error, r.reviewed_by, r.review_note, r.reviewed_at, r.agent_run_id, r.created_at, r.updated_at";

#[derive(Debug, Clone, FromRow)]
pub(crate) struct ResourceRow {
    pub id: i64,
    pub course_id: i64,
    pub kp_id: Option<i64>,
    pub owner_user_id: i64,
    pub resource_type: String,
    pub title: String,
    pub content_json: String,
    pub citations_json: String,
    pub status: String,
    pub degraded: bool,
    pub validation_error: Option<String>,
    pub reviewed_by: Option<i64>,
    pub review_note: Option<String>,
    pub reviewed_at: Option<String>,
    pub agent_run_id: Option<i64>,
    pub created_at: String,
    #[allow(dead_code)]
    pub updated_at: String,
}

pub(crate) async fn fetch_resource(
    pool: &SqlitePool,
    resource_id: i64,
) -> ApiResult<Option<ResourceRow>> {
    let sql = format!("SELECT {RESOURCE_COLUMNS} FROM resources r WHERE r.id = ?");
    let row = sqlx::query_as::<_, ResourceRow>(&sql)
        .bind(resource_id)
        .fetch_optional(pool)
        .await?;
    Ok(row)
}

pub(crate) async fn course_by_id(pool: &SqlitePool, course_id: i64) -> ApiResult<Option<Course>> {
    let row = sqlx::query_as::<_, Course>(
        "SELECT id, course_uuid, name, category, description, sort_order, status, owner_id, created_at, updated_at FROM courses WHERE id = ?",
    )
    .bind(course_id)
    .fetch_optional(pool)
    .await?;
    Ok(row)
}

#[derive(Debug, FromRow)]
pub(crate) struct QuizItemContentRow {
    pub id: i64,
    pub kp_id: Option<i64>,
    pub question_type: String,
    pub stem: String,
    pub options_json: String,
    pub answer: String,
    pub explanation: String,
    pub difficulty: String,
}

pub(crate) async fn quiz_items_for_resource(
    pool: &SqlitePool,
    resource_id: i64,
) -> ApiResult<Vec<QuizItemContentRow>> {
    let rows = sqlx::query_as::<_, QuizItemContentRow>(
        "SELECT id, kp_id, question_type, stem, options_json, answer, explanation, difficulty \
         FROM quiz_items WHERE resource_id = ? ORDER BY id ASC",
    )
    .bind(resource_id)
    .fetch_all(pool)
    .await?;
    Ok(rows)
}

pub(crate) fn quiz_options(row: &QuizItemContentRow) -> Vec<String> {
    serde_json::from_str::<Vec<String>>(&row.options_json).unwrap_or_default()
}

pub(crate) async fn resource_payload(
    pool: &SqlitePool,
    row: &ResourceRow,
    course_uuid: &str,
    is_student: bool,
) -> ApiResult<Value> {
    let parsed_content: Value =
        serde_json::from_str(&row.content_json).unwrap_or_else(|_| json!({}));
    let content = if row.resource_type == "quiz" {
        let mut base = parsed_content.as_object().cloned().unwrap_or_default();
        let ordered_ids: Vec<i64> = base
            .get("question_ids")
            .and_then(|v| v.as_array())
            .map(|items| items.iter().filter_map(|v| v.as_i64()).collect())
            .unwrap_or_default();
        let items = quiz_items_for_resource(pool, row.id).await?;
        let mut by_id: std::collections::HashMap<i64, &QuizItemContentRow> =
            std::collections::HashMap::new();
        for item in &items {
            by_id.insert(item.id, item);
        }
        let mut ordered: Vec<&QuizItemContentRow> = Vec::new();
        let mut used: std::collections::HashSet<i64> = std::collections::HashSet::new();
        for id in ordered_ids {
            if let Some(item) = by_id.get(&id) {
                ordered.push(*item);
                used.insert(id);
            }
        }
        for item in &items {
            if !used.contains(&item.id) {
                ordered.push(item);
            }
        }
        let questions: Vec<Value> = ordered
            .into_iter()
            .map(|item| {
                json!({
                    "id": item.id,
                    "kp_id": item.kp_id,
                    "question_type": item.question_type,
                    "stem": item.stem,
                    "options": quiz_options(item),
                    "answer": if is_student { Value::Null } else { json!(item.answer) },
                    "explanation": if is_student { Value::Null } else { json!(item.explanation) },
                    "difficulty": item.difficulty,
                    "rubric": [],
                })
            })
            .collect();
        base.insert("questions".into(), json!(questions));
        base.entry("title".to_string())
            .or_insert_with(|| json!(row.title));
        base.entry("instructions".to_string())
            .or_insert_with(|| json!(""));
        Value::Object(base)
    } else {
        parsed_content
    };
    let citations: Value = serde_json::from_str(&row.citations_json).unwrap_or_else(|_| json!([]));
    Ok(json!({
        "id": row.id,
        "course_uuid": course_uuid,
        "kp_id": row.kp_id,
        "owner_user_id": row.owner_user_id,
        "resource_type": row.resource_type,
        "title": row.title,
        "content": content,
        "citations": citations,
        "status": row.status,
        "degraded": row.degraded,
        "validation_error": row.validation_error,
        "reviewed_by": row.reviewed_by,
        "review_note": row.review_note,
        "reviewed_at": row.reviewed_at,
        "agent_run_id": row.agent_run_id,
        "created_at": row.created_at,
    }))
}

#[derive(Deserialize)]
struct ListQuery {
    course_uuid: Option<String>,
    resource_type: Option<String>,
    status: Option<String>,
    kp_id: Option<i64>,
    limit: Option<i64>,
}

async fn list_resources(
    State(state): State<AppState>,
    user: AuthUser,
    Query(params): Query<ListQuery>,
) -> ApiResult<Json<Value>> {
    let course_uuid = params.course_uuid.unwrap_or_default().trim().to_string();
    if course_uuid.is_empty() {
        return Err(ApiError::unprocessable("course_uuid 必填"));
    }
    let limit = params.limit.unwrap_or(50);
    if !(1..=200).contains(&limit) {
        return Err(ApiError::unprocessable("limit 必须在 1~200 之间"));
    }
    let course = get_course_by_uuid(&state.db, &course_uuid).await?;
    ensure_course_visible(&state.db, &user, &course).await?;
    let resource_type = params.resource_type.filter(|v| !v.trim().is_empty());
    let status = params.status.filter(|v| !v.trim().is_empty());
    let kp_id = params.kp_id;
    let student_flag: i64 = if user.role == "student" { 1 } else { 0 };
    let where_clause = "WHERE r.course_id = ? \
        AND (? IS NULL OR r.resource_type = ?) \
        AND (? IS NULL OR r.status = ?) \
        AND (? IS NULL OR r.kp_id = ?) \
        AND (? = 0 OR r.status = 'approved')";
    let count_sql = format!("SELECT COUNT(*) FROM resources r {where_clause}");
    let (total,): (i64,) = sqlx::query_as(&count_sql)
        .bind(course.id)
        .bind(&resource_type)
        .bind(&resource_type)
        .bind(&status)
        .bind(&status)
        .bind(kp_id)
        .bind(kp_id)
        .bind(student_flag)
        .fetch_one(&state.db)
        .await?;
    let list_sql = format!(
        "SELECT {RESOURCE_COLUMNS} FROM resources r {where_clause} ORDER BY r.id DESC LIMIT ?"
    );
    let rows = sqlx::query_as::<_, ResourceRow>(&list_sql)
        .bind(course.id)
        .bind(&resource_type)
        .bind(&resource_type)
        .bind(&status)
        .bind(&status)
        .bind(kp_id)
        .bind(kp_id)
        .bind(student_flag)
        .bind(limit)
        .fetch_all(&state.db)
        .await?;
    let is_student = user.role == "student";
    let mut resources = Vec::new();
    for row in &rows {
        resources.push(resource_payload(&state.db, row, &course.course_uuid, is_student).await?);
    }
    Ok(Json(json!({
        "count": resources.len(),
        "total": total,
        "resources": resources,
    })))
}

async fn get_resource(
    State(state): State<AppState>,
    user: AuthUser,
    Path(resource_id): Path<i64>,
) -> ApiResult<Json<Value>> {
    let row = fetch_resource(&state.db, resource_id)
        .await?
        .ok_or_else(|| ApiError::not_found("资源不存在"))?;
    let course = course_by_id(&state.db, row.course_id)
        .await?
        .ok_or_else(|| ApiError::not_found("资源不存在"))?;
    ensure_course_visible(&state.db, &user, &course).await?;
    let is_student = user.role == "student";
    if is_student && row.status != "approved" {
        return Err(ApiError::forbidden("该资源尚未通过审核"));
    }
    let payload = resource_payload(&state.db, &row, &course.course_uuid, is_student).await?;
    Ok(Json(payload))
}

async fn list_quiz_items(
    State(state): State<AppState>,
    user: AuthUser,
    Path(resource_id): Path<i64>,
) -> ApiResult<Json<Value>> {
    let row = fetch_resource(&state.db, resource_id)
        .await?
        .ok_or_else(|| ApiError::not_found("资源不存在"))?;
    if row.resource_type != "quiz" {
        return Err(ApiError::unprocessable("该资源不是测验"));
    }
    let course = course_by_id(&state.db, row.course_id)
        .await?
        .ok_or_else(|| ApiError::not_found("资源不存在"))?;
    ensure_course_visible(&state.db, &user, &course).await?;
    let is_student = user.role == "student";
    if is_student && row.status != "approved" {
        return Err(ApiError::forbidden("该测验尚未通过审核"));
    }
    let items = quiz_items_for_resource(&state.db, resource_id).await?;
    let payload_items: Vec<Value> = items
        .iter()
        .map(|item| {
            json!({
                "id": item.id,
                "kp_id": item.kp_id,
                "question_type": item.question_type,
                "stem": item.stem,
                "options": quiz_options(item),
                "difficulty": item.difficulty,
                "answer": if is_student { Value::Null } else { json!(item.answer) },
                "explanation": if is_student { Value::Null } else { json!(item.explanation) },
            })
        })
        .collect();
    Ok(Json(json!({
        "resource_id": resource_id,
        "count": payload_items.len(),
        "items": payload_items,
    })))
}

fn collect_json_strings(value: &Value, out: &mut Vec<String>) {
    match value {
        Value::String(text) => {
            if !text.trim().is_empty() {
                out.push(text.clone());
            }
        }
        Value::Array(items) => {
            for item in items {
                collect_json_strings(item, out);
            }
        }
        Value::Object(map) => {
            for item in map.values() {
                collect_json_strings(item, out);
            }
        }
        _ => {}
    }
}

#[derive(Deserialize)]
struct ReviewRequest {
    decision: Option<String>,
    note: Option<String>,
}

async fn review_resource(
    State(state): State<AppState>,
    user: AuthUser,
    Path(resource_id): Path<i64>,
    ApiJson(payload): ApiJson<ReviewRequest>,
) -> ApiResult<Json<Value>> {
    let row = fetch_resource(&state.db, resource_id)
        .await?
        .ok_or_else(|| ApiError::not_found("资源不存在"))?;
    let course = course_by_id(&state.db, row.course_id)
        .await?
        .ok_or_else(|| ApiError::not_found("资源不存在"))?;
    if !can_edit_course(&state.db, &user, &course).await? {
        return Err(ApiError::forbidden("只有课程创建者或管理员可以编辑"));
    }
    let decision = payload.decision.unwrap_or_default();
    if decision != "approve" && decision != "reject" {
        return Err(ApiError::unprocessable("decision 必须是 approve 或 reject"));
    }
    let note = payload.note.unwrap_or_default();
    let new_status = if decision == "approve" {
        if let Some(err) = row.validation_error.as_deref() {
            if !err.trim().is_empty() {
                return Err(ApiError::conflict(format!(
                    "该资源未通过结构校验，不能直接通过审核：{err}"
                )));
            }
        }
        let citations: Value =
            serde_json::from_str(&row.citations_json).unwrap_or_else(|_| json!([]));
        let citation_list = citations.as_array().cloned().unwrap_or_default();
        if citation_list.is_empty() {
            return Err(ApiError::conflict("该资源缺少引用，不能通过审核"));
        }
        let allowed: Vec<String> = citation_list
            .iter()
            .filter_map(|item| item.get("evidence_id").and_then(|v| v.as_str()))
            .map(|s| s.to_string())
            .collect();
        if allowed.is_empty() {
            return Err(ApiError::conflict(
                "该资源引用列表缺少证据编号，不能通过审核",
            ));
        }
        // Citation markers in the stored text must belong to the stored citation list.
        let content: Value = serde_json::from_str(&row.content_json).unwrap_or_else(|_| json!({}));
        let mut texts: Vec<String> = Vec::new();
        collect_json_strings(&content, &mut texts);
        let mut extra: Vec<String> = Vec::new();
        if row.resource_type == "quiz" {
            // Quiz item explanations are stored in quiz_items, not in content_json.
            let items = quiz_items_for_resource(&state.db, resource_id).await?;
            for item in &items {
                for text in [&item.stem, &item.explanation, &item.answer] {
                    if !text.trim().is_empty() {
                        extra.push(text.clone());
                    }
                }
            }
        }
        let citation_errors =
            crate::resources::generate::validate_citation_texts(&texts, &extra, &allowed);
        if !citation_errors.is_empty() {
            return Err(ApiError::conflict(format!(
                "该资源正文引用了不存在的证据编号，不能通过审核：{}",
                citation_errors.join("；")
            )));
        }
        "approved"
    } else {
        if note.trim().is_empty() {
            return Err(ApiError::unprocessable("驳回时必须填写审核意见"));
        }
        "rejected"
    };
    let now = now_iso();
    sqlx::query(
        "UPDATE resources SET status = ?, reviewed_by = ?, review_note = ?, reviewed_at = ?, updated_at = ? WHERE id = ?",
    )
    .bind(new_status)
    .bind(user.id)
    .bind(&note)
    .bind(&now)
    .bind(&now)
    .bind(resource_id)
    .execute(&state.db)
    .await?;
    let updated = fetch_resource(&state.db, resource_id)
        .await?
        .ok_or_else(|| ApiError::not_found("资源不存在"))?;
    let payload = resource_payload(&state.db, &updated, &course.course_uuid, false).await?;
    Ok(Json(payload))
}

async fn delete_resource(
    State(state): State<AppState>,
    user: AuthUser,
    Path(resource_id): Path<i64>,
) -> ApiResult<Json<Value>> {
    let row = fetch_resource(&state.db, resource_id)
        .await?
        .ok_or_else(|| ApiError::not_found("资源不存在"))?;
    let course = course_by_id(&state.db, row.course_id)
        .await?
        .ok_or_else(|| ApiError::not_found("资源不存在"))?;
    if !can_edit_course(&state.db, &user, &course).await? {
        return Err(ApiError::forbidden("只有课程创建者或管理员可以编辑"));
    }
    let mut tx = state.db.begin().await?;
    sqlx::query("DELETE FROM quiz_items WHERE resource_id = ?")
        .bind(resource_id)
        .execute(&mut *tx)
        .await?;
    sqlx::query("DELETE FROM resources WHERE id = ?")
        .bind(resource_id)
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"deleted": resource_id})))
}

use std::collections::{HashMap, HashSet};

use axum::extract::{Path, Query, State};
use axum::routing::{get, post};
use axum::{Json, Router};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use sqlx::{QueryBuilder, Sqlite};

use crate::app::AppState;
use crate::auth::tokens::AuthUser;
use crate::error::{ApiError, ApiJson, ApiResult};
use crate::teaching::offerings::{get_offering_or_404, require_offering_teacher, OfferingRow};
use crate::teaching::submissions::{build_submission_payload, SubmissionResponse, SubmissionRow};
use crate::teaching::{
    double_option, effective_final_score, is_past, lock_transaction_for_write, map_grading_status,
    now_iso, parse_opt_datetime,
};

pub fn router() -> Router<AppState> {
    Router::new()
        .route(
            "/offerings/{offering_id}/tasks",
            get(list_offering_tasks).post(create_task),
        )
        .route(
            "/teaching/tasks/{task_id}",
            get(get_task).patch(update_task),
        )
        .route("/teaching/tasks/{task_id}/publish", post(publish_task))
        .route("/teaching/tasks/{task_id}/close", post(close_task))
        .route("/teaching/tasks/{task_id}/archive", post(archive_task))
        .route("/teaching/tasks/{task_id}/stats", get(get_task_stats))
        .route("/my/tasks", get(list_my_tasks))
        .route("/my/tasks/{task_id}", get(get_my_task))
        .route("/my/tasks/{task_id}/start", post(start_my_task))
        .route("/my/tasks/{task_id}/complete", post(complete_my_task))
}

pub const DEFAULT_TOTAL_POINTS: f64 = 100.0;

#[derive(Debug, Clone, sqlx::FromRow)]
pub struct TaskRow {
    pub id: i64,
    pub offering_id: i64,
    pub task_type: String,
    pub title: String,
    pub description: String,
    pub chapter_kp_id: Option<i64>,
    pub quiz_resource_id: Option<i64>,
    pub assignment_instructions: String,
    pub max_attempts: i64,
    pub total_points: f64,
    pub rubric_json: String,
    pub allow_resubmission: bool,
    pub start_at: Option<String>,
    pub due_at: Option<String>,
    pub status: String,
    pub experiment_id: Option<i64>,
    pub created_by: Option<i64>,
    pub created_at: String,
    pub updated_at: String,
}

pub async fn get_task_or_404(pool: &sqlx::SqlitePool, task_id: i64) -> ApiResult<TaskRow> {
    sqlx::query_as::<_, TaskRow>(
        "SELECT id, offering_id, task_type, title, description, chapter_kp_id, quiz_resource_id, \
         assignment_instructions, max_attempts, total_points, rubric_json, CAST(allow_resubmission AS INTEGER) != 0 AS allow_resubmission, \
         start_at, due_at, status, experiment_id, created_by, created_at, updated_at \
         FROM teaching_tasks WHERE id = ?",
    )
    .bind(task_id)
    .fetch_optional(pool)
    .await?
    .ok_or_else(|| ApiError::not_found("教学任务不存在"))
}

#[derive(Debug, Clone, sqlx::FromRow)]
pub struct QuizQuestionRow {
    pub quiz_item_id: i64,
    pub order_index: i64,
    pub points: f64,
    pub question_type: String,
    pub stem: String,
    pub options_json: String,
    pub answer: String,
    pub explanation: String,
    pub difficulty: String,
    pub kp_id: Option<i64>,
    pub resource_id: Option<i64>,
    pub course_id: i64,
}

pub async fn task_question_rows(
    pool: &sqlx::SqlitePool,
    task_id: i64,
) -> ApiResult<Vec<QuizQuestionRow>> {
    let rows: Vec<QuizQuestionRow> = sqlx::query_as(
        "SELECT tqi.quiz_item_id, tqi.order_index, tqi.points, qi.question_type, qi.stem, qi.options_json, \
         qi.answer, qi.explanation, qi.difficulty, qi.kp_id, qi.resource_id, qi.course_id \
         FROM task_quiz_items tqi JOIN quiz_items qi ON qi.id = tqi.quiz_item_id \
         WHERE tqi.task_id = ? ORDER BY tqi.order_index ASC, tqi.quiz_item_id ASC",
    )
    .bind(task_id)
    .fetch_all(pool)
    .await?;
    Ok(rows)
}

pub fn parse_options(raw: &str) -> Vec<String> {
    let Ok(value) = serde_json::from_str::<Value>(raw) else {
        return Vec::new();
    };
    let Some(arr) = value.as_array() else {
        return Vec::new();
    };
    arr.iter()
        .map(|item| match item {
            Value::String(s) => s.clone(),
            Value::Object(obj) => obj
                .get("text")
                .or_else(|| obj.get("label"))
                .or_else(|| obj.get("content"))
                .and_then(|v| v.as_str())
                .map(|s| s.to_string())
                .unwrap_or_else(|| item.to_string()),
            other => other.to_string(),
        })
        .collect()
}

#[derive(Debug, Clone, Serialize)]
pub struct TaskQuestionResponse {
    pub id: i64,
    pub task_id: i64,
    pub quiz_item_id: i64,
    pub points: f64,
    pub order_index: i64,
    pub question_type: String,
    pub stem: String,
    pub options: Vec<String>,
    pub difficulty: String,
    pub kp_id: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub answer: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub explanation: Option<String>,
    pub rubric: Vec<String>,
}

pub fn question_payload(
    task_id: i64,
    row: &QuizQuestionRow,
    include_answer: bool,
) -> TaskQuestionResponse {
    TaskQuestionResponse {
        id: row.quiz_item_id,
        task_id,
        quiz_item_id: row.quiz_item_id,
        points: row.points,
        order_index: row.order_index,
        question_type: row.question_type.clone(),
        stem: row.stem.clone(),
        options: parse_options(&row.options_json),
        difficulty: row.difficulty.clone(),
        kp_id: row.kp_id,
        answer: if include_answer {
            Some(row.answer.clone())
        } else {
            None
        },
        explanation: if include_answer {
            Some(row.explanation.clone())
        } else {
            None
        },
        rubric: Vec::new(),
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct TaskStatsStudent {
    pub student_id: i64,
    pub username: String,
    pub email: String,
    pub participation_status: String,
    pub started_at: Option<String>,
    pub submitted_at: Option<String>,
    pub completed_at: Option<String>,
    pub submission_count: i64,
    pub latest_submission_id: Option<i64>,
    pub grading_status: Option<String>,
    pub final_score: Option<f64>,
    pub total_points: f64,
    pub overdue: bool,
}

#[derive(Debug, Clone, Serialize)]
pub struct TaskStats {
    pub task_id: i64,
    pub task_type: String,
    pub status: String,
    pub expected: i64,
    pub completed: i64,
    pub submitted: i64,
    pub not_submitted: i64,
    pub in_progress: i64,
    pub overdue: i64,
    pub graded: i64,
    pub pending_grading: i64,
    pub completion_rate: f64,
    pub submission_rate: f64,
    pub avg_score_ratio: Option<f64>,
    pub students: Vec<TaskStatsStudent>,
}

#[derive(Debug, Clone, Serialize)]
pub struct TaskResponse {
    pub id: i64,
    pub offering_id: i64,
    pub offering_name: String,
    pub course_uuid: String,
    pub course_name: String,
    pub task_type: String,
    pub title: String,
    pub description: String,
    pub assignment_instructions: String,
    pub knowledge_point_id: Option<i64>,
    pub experiment_id: Option<i64>,
    pub experiment_title: String,
    pub experiment_type: String,
    pub knowledge_point_title: String,
    pub knowledge_point_code: String,
    pub chapter_no: Option<i64>,
    pub start_at: Option<String>,
    pub due_at: Option<String>,
    pub status: String,
    pub max_attempts: i64,
    pub total_points: f64,
    pub rubric_json: Vec<Value>,
    pub allow_resubmission: bool,
    pub created_by: Option<i64>,
    pub created_at: String,
    pub updated_at: String,
    pub published_at: Option<String>,
    pub question_count: i64,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub questions: Option<Vec<TaskQuestionResponse>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub stats: Option<TaskStats>,
}

async fn course_brief(pool: &sqlx::SqlitePool, course_id: i64) -> ApiResult<(String, String)> {
    let row: Option<(String, String)> =
        sqlx::query_as("SELECT course_uuid, name FROM courses WHERE id = ?")
            .bind(course_id)
            .fetch_optional(pool)
            .await?;
    Ok(row.unwrap_or_else(|| (String::new(), String::new())))
}

async fn kp_brief(
    pool: &sqlx::SqlitePool,
    kp_id: Option<i64>,
) -> ApiResult<(String, String, Option<i64>)> {
    let Some(id) = kp_id else {
        return Ok((String::new(), String::new(), None));
    };
    let row: Option<(String, String, i64)> =
        sqlx::query_as("SELECT code, title, chapter_no FROM knowledge_points WHERE id = ?")
            .bind(id)
            .fetch_optional(pool)
            .await?;
    Ok(row
        .map(|(code, title, chapter_no)| (title, code, Some(chapter_no)))
        .unwrap_or_else(|| (String::new(), String::new(), None)))
}

pub async fn task_payload(
    pool: &sqlx::SqlitePool,
    task: &TaskRow,
    include_questions: bool,
    include_answer: bool,
    include_stats: bool,
) -> ApiResult<TaskResponse> {
    let offering = get_offering_or_404(pool, task.offering_id).await?;
    let (course_uuid, course_name) = course_brief(pool, offering.course_id).await?;
    let (kp_title, kp_code, chapter_no) = kp_brief(pool, task.chapter_kp_id).await?;
    let (experiment_title, experiment_type): (String, String) =
        if let Some(exp_id) = task.experiment_id {
            let row: Option<(String, String)> =
                sqlx::query_as("SELECT title, experiment_type FROM experiments WHERE id = ?")
                    .bind(exp_id)
                    .fetch_optional(pool)
                    .await?;
            row.unwrap_or_else(|| (String::new(), String::new()))
        } else {
            (String::new(), String::new())
        };
    let (question_count,): (i64,) =
        sqlx::query_as("SELECT COUNT(*) FROM task_quiz_items WHERE task_id = ?")
            .bind(task.id)
            .fetch_one(pool)
            .await?;
    let description = if task.description.trim().is_empty() {
        task.assignment_instructions.clone()
    } else {
        task.description.clone()
    };
    let mut payload = TaskResponse {
        id: task.id,
        offering_id: task.offering_id,
        offering_name: offering.name.clone(),
        course_uuid,
        course_name,
        task_type: task.task_type.clone(),
        title: task.title.clone(),
        description,
        assignment_instructions: task.assignment_instructions.clone(),
        knowledge_point_id: task.chapter_kp_id,
        experiment_id: task.experiment_id,
        experiment_title,
        experiment_type,
        knowledge_point_title: kp_title,
        knowledge_point_code: kp_code,
        chapter_no,
        start_at: task.start_at.clone(),
        due_at: task.due_at.clone(),
        status: task.status.clone(),
        max_attempts: task.max_attempts,
        total_points: task.total_points,
        rubric_json: parse_rubric(&task.rubric_json),
        allow_resubmission: task.allow_resubmission,
        created_by: task.created_by,
        created_at: task.created_at.clone(),
        updated_at: task.updated_at.clone(),
        published_at: if task.status == "draft" {
            None
        } else {
            Some(task.updated_at.clone())
        },
        question_count,
        questions: None,
        stats: None,
    };
    if include_questions && task.task_type == "quiz" {
        let rows = task_question_rows(pool, task.id).await?;
        payload.questions = Some(
            rows.iter()
                .map(|row| question_payload(task.id, row, include_answer))
                .collect(),
        );
    }
    if include_stats {
        payload.stats = Some(task_stats(pool, task).await?);
    }
    Ok(payload)
}

// ---------------------------------------------------------------------------
// Validation helpers
// ---------------------------------------------------------------------------

#[derive(Debug, Deserialize)]
struct QuestionInput {
    quiz_item_id: i64,
    points: Option<f64>,
    order_index: Option<i64>,
}

#[derive(Debug, Clone)]
struct ValidatedQuestion {
    quiz_item_id: i64,
    order_index: i64,
    points: f64,
}

async fn validate_kp_in_course(
    pool: &sqlx::SqlitePool,
    course_id: i64,
    kp_id: i64,
) -> ApiResult<()> {
    let row: Option<(i64,)> = sqlx::query_as("SELECT course_id FROM knowledge_points WHERE id = ?")
        .bind(kp_id)
        .fetch_optional(pool)
        .await?;
    match row {
        None => Err(ApiError::unprocessable("知识点不存在")),
        Some((kp_course,)) if kp_course != course_id => {
            Err(ApiError::unprocessable("知识点不属于当前课程"))
        }
        Some(_) => Ok(()),
    }
}

async fn validate_quiz_resource(
    pool: &sqlx::SqlitePool,
    course_id: i64,
    resource_id: i64,
) -> ApiResult<()> {
    let row: Option<(i64, String)> =
        sqlx::query_as("SELECT course_id, resource_type FROM resources WHERE id = ?")
            .bind(resource_id)
            .fetch_optional(pool)
            .await?;
    match row {
        None => Err(ApiError::unprocessable("测验资源不存在")),
        Some((res_course, _)) if res_course != course_id => {
            Err(ApiError::unprocessable("测验资源不属于当前课程"))
        }
        Some((_, resource_type)) if resource_type != "quiz" => {
            Err(ApiError::unprocessable("所选资源不是测验类型"))
        }
        Some(_) => Ok(()),
    }
}

async fn quiz_items_for_resource(pool: &sqlx::SqlitePool, resource_id: i64) -> ApiResult<Vec<i64>> {
    let rows: Vec<(i64,)> =
        sqlx::query_as("SELECT id FROM quiz_items WHERE resource_id = ? ORDER BY id ASC")
            .bind(resource_id)
            .fetch_all(pool)
            .await?;
    Ok(rows.into_iter().map(|(id,)| id).collect())
}

async fn derive_resource_from_questions(
    pool: &sqlx::SqlitePool,
    questions: &[QuestionInput],
) -> ApiResult<Option<i64>> {
    let Some(first) = questions.first() else {
        return Ok(None);
    };
    let row: Option<(Option<i64>,)> =
        sqlx::query_as("SELECT resource_id FROM quiz_items WHERE id = ?")
            .bind(first.quiz_item_id)
            .fetch_optional(pool)
            .await?;
    Ok(row.and_then(|(rid,)| rid))
}

async fn validate_quiz_questions(
    pool: &sqlx::SqlitePool,
    course_id: i64,
    quiz_resource_id: i64,
    questions: &[QuestionInput],
) -> ApiResult<Vec<ValidatedQuestion>> {
    let mut seen = HashSet::new();
    let mut cleaned = Vec::with_capacity(questions.len());
    for (index, row) in questions.iter().enumerate() {
        if row.quiz_item_id <= 0 {
            return Err(ApiError::unprocessable(format!(
                "第 {} 题缺少有效 quiz_item_id",
                index + 1
            )));
        }
        if !seen.insert(row.quiz_item_id) {
            return Err(ApiError::unprocessable(format!(
                "题目 {} 重复",
                row.quiz_item_id
            )));
        }
        let points = row.points.unwrap_or(1.0);
        if !points.is_finite() || points <= 0.0 {
            return Err(ApiError::unprocessable(format!(
                "第 {} 题分值必须大于 0",
                index + 1
            )));
        }
        let order_index = row.order_index.unwrap_or((index + 1) as i64);
        if order_index <= 0 {
            return Err(ApiError::unprocessable("题目顺序必须为正整数"));
        }
        let item: Option<(i64, Option<i64>)> =
            sqlx::query_as("SELECT course_id, resource_id FROM quiz_items WHERE id = ?")
                .bind(row.quiz_item_id)
                .fetch_optional(pool)
                .await?;
        let Some((item_course, item_resource)) = item else {
            return Err(ApiError::unprocessable(format!(
                "题目 {} 不存在",
                row.quiz_item_id
            )));
        };
        if item_course != course_id {
            return Err(ApiError::unprocessable("题目不属于当前教学班课程"));
        }
        if item_resource != Some(quiz_resource_id) {
            return Err(ApiError::unprocessable("题目不属于所选测验资源"));
        }
        cleaned.push(ValidatedQuestion {
            quiz_item_id: row.quiz_item_id,
            order_index,
            points,
        });
    }
    cleaned.sort_by_key(|row| row.order_index);
    Ok(cleaned)
}

async fn validate_experiment_for_task(
    pool: &sqlx::SqlitePool,
    course_id: i64,
    experiment_id: i64,
    kp_id: Option<i64>,
) -> ApiResult<Option<i64>> {
    let row: Option<(i64, String, String, String, Option<i64>)> = sqlx::query_as(
        "SELECT e.id, e.status, e.experiment_type, e.config_json, a.course_id \
         FROM experiments e LEFT JOIN assets a ON a.id = e.asset_id WHERE e.id = ?",
    )
    .bind(experiment_id)
    .fetch_optional(pool)
    .await?;
    let Some((_, status, _exp_type, config_json, asset_course_id)) = row else {
        return Err(ApiError::unprocessable(
            "虚拟实验不存在或未发布，不能布置为教学任务",
        ));
    };
    if status != "published" {
        return Err(ApiError::unprocessable(
            "虚拟实验不存在或未发布，不能布置为教学任务",
        ));
    }
    match serde_json::from_str::<Value>(&config_json) {
        Ok(Value::Object(_)) => {}
        _ => return Err(ApiError::unprocessable("关联虚拟实验配置无效")),
    }
    if let Some(asset_course) = asset_course_id {
        if asset_course != course_id {
            return Err(ApiError::unprocessable("虚拟实验不属于当前教学班课程"));
        }
    }
    let linked: Vec<(i64, i64)> = sqlx::query_as(
        "SELECT ekp.kp_id, kp.course_id FROM experiment_knowledge_points ekp \
         JOIN knowledge_points kp ON kp.id = ekp.kp_id WHERE ekp.experiment_id = ? \
         ORDER BY ekp.display_order ASC, ekp.kp_id ASC",
    )
    .bind(experiment_id)
    .fetch_all(pool)
    .await?;
    if !linked.is_empty() && !linked.iter().any(|(_, cid)| *cid == course_id) {
        return Err(ApiError::unprocessable(
            "虚拟实验关联知识点不属于当前教学班课程",
        ));
    }
    if let Some(kp) = kp_id {
        validate_kp_in_course(pool, course_id, kp).await?;
        if !linked.is_empty() && !linked.iter().any(|(id, _)| *id == kp) {
            return Err(ApiError::unprocessable("知识点与虚拟实验关联不一致"));
        }
        Ok(Some(kp))
    } else {
        Ok(linked
            .iter()
            .find(|(_, cid)| *cid == course_id)
            .map(|(id, _)| *id))
    }
}

fn validate_max_attempts(value: i64) -> ApiResult<i64> {
    if !(1..=1000).contains(&value) {
        return Err(ApiError::unprocessable(
            "允许作答次数必须为 1 到 1000 之间的整数",
        ));
    }
    Ok(value)
}

fn parse_rubric(raw: &str) -> Vec<Value> {
    serde_json::from_str::<Value>(raw)
        .ok()
        .and_then(|v| v.as_array().cloned())
        .unwrap_or_default()
}

fn normalize_rubric(value: Option<&Value>) -> ApiResult<String> {
    match value {
        None | Some(Value::Null) => Ok("[]".to_string()),
        Some(Value::Array(items)) => {
            let mut out = Vec::new();
            for (index, item) in items.iter().enumerate() {
                let Some(obj) = item.as_object() else {
                    return Err(ApiError::unprocessable(format!(
                        "评分要点第 {} 项必须是对象",
                        index + 1
                    )));
                };
                let name = obj
                    .get("name")
                    .and_then(|v| v.as_str())
                    .map(|s| s.trim().to_string())
                    .unwrap_or_default();
                if name.is_empty() {
                    return Err(ApiError::unprocessable(format!(
                        "评分要点第 {} 项缺少名称",
                        index + 1
                    )));
                }
                let points = obj.get("points").and_then(|v| v.as_f64());
                let Some(points) = points else {
                    return Err(ApiError::unprocessable(format!(
                        "评分要点「{name}」缺少分值"
                    )));
                };
                if !points.is_finite() || points <= 0.0 {
                    return Err(ApiError::unprocessable(format!(
                        "评分要点「{name}」的分值必须大于 0"
                    )));
                }
                out.push(serde_json::json!({
                    "name": name,
                    "points": points,
                    "description": obj.get("description").and_then(|v| v.as_str()).unwrap_or("").trim(),
                    "key_condition": obj.get("key_condition").and_then(|v| v.as_str()).unwrap_or("").trim(),
                    "order_index": obj.get("order_index").and_then(|v| v.as_i64()).unwrap_or((index + 1) as i64),
                }));
            }
            if out.len() > 20 {
                return Err(ApiError::unprocessable("评分要点不能超过 20 项"));
            }
            Ok(serde_json::to_string(&out).unwrap_or_else(|_| "[]".to_string()))
        }
        Some(_) => Err(ApiError::unprocessable("评分要点必须是数组")),
    }
}

/// Total task points: explicit value, otherwise sum of selected question points,
/// otherwise the default 100.
fn resolve_total_points(
    explicit: Option<f64>,
    questions: &[ValidatedQuestion],
    fallback: f64,
) -> ApiResult<f64> {
    if let Some(points) = explicit {
        return validate_total_points(points);
    }
    if !questions.is_empty() {
        let sum: f64 = questions.iter().map(|q| q.points).sum();
        if sum > 0.0 {
            return Ok(sum);
        }
    }
    Ok(fallback)
}

fn validate_total_points(value: f64) -> ApiResult<f64> {
    if !value.is_finite() || value <= 0.0 || value > 10000.0 {
        return Err(ApiError::unprocessable("任务满分必须大于 0 且不超过 10000"));
    }
    Ok(value)
}

fn validate_time_range(start: Option<&str>, due: Option<&str>) -> ApiResult<()> {
    if let (Some(s), Some(d)) = (start, due) {
        if d < s {
            return Err(ApiError::unprocessable("截止时间不能早于开始时间"));
        }
    }
    Ok(())
}

async fn replace_quiz_questions(
    tx: &mut sqlx::Transaction<'_, Sqlite>,
    task_id: i64,
    questions: &[ValidatedQuestion],
) -> ApiResult<()> {
    sqlx::query("DELETE FROM task_quiz_items WHERE task_id = ?")
        .bind(task_id)
        .execute(&mut **tx)
        .await?;
    for row in questions {
        sqlx::query(
            "INSERT INTO task_quiz_items(task_id, quiz_item_id, order_index, points) VALUES (?, ?, ?, ?)",
        )
        .bind(task_id)
        .bind(row.quiz_item_id)
        .bind(row.order_index)
        .bind(row.points)
        .execute(&mut **tx)
        .await?;
    }
    Ok(())
}

// ---------------------------------------------------------------------------
// Teacher task CRUD / lifecycle
// ---------------------------------------------------------------------------

#[derive(Debug, Deserialize)]
struct TaskCreateRequest {
    task_type: Option<String>,
    title: Option<String>,
    description: Option<String>,
    assignment_instructions: Option<String>,
    knowledge_point_id: Option<i64>,
    chapter_kp_id: Option<i64>,
    quiz_resource_id: Option<i64>,
    experiment_id: Option<i64>,
    start_at: Option<String>,
    due_at: Option<String>,
    max_attempts: Option<i64>,
    total_points: Option<f64>,
    rubric_json: Option<Value>,
    allow_resubmission: Option<bool>,
    questions: Option<Vec<QuestionInput>>,
}

async fn create_task(
    State(state): State<AppState>,
    user: AuthUser,
    Path(offering_id): Path<i64>,
    ApiJson(payload): ApiJson<TaskCreateRequest>,
) -> ApiResult<Json<TaskResponse>> {
    let offering = get_offering_or_404(&state.db, offering_id).await?;
    require_offering_teacher(&state.db, &user, offering_id).await?;
    if offering.status == "archived" {
        return Err(ApiError::conflict("教学班已归档，不能创建新任务"));
    }
    let task_type = payload.task_type.unwrap_or_default();
    if !matches!(
        task_type.as_str(),
        "chapter" | "quiz" | "assignment" | "experiment"
    ) {
        return Err(ApiError::unprocessable(
            "任务类型必须是 chapter/quiz/assignment/experiment",
        ));
    }
    let title = payload.title.unwrap_or_default().trim().to_string();
    if title.is_empty() {
        return Err(ApiError::unprocessable("任务标题不能为空"));
    }
    if title.chars().count() > 300 {
        return Err(ApiError::unprocessable("任务标题过长"));
    }
    let description = payload.description.unwrap_or_default();
    let start_at = parse_opt_datetime(payload.start_at.as_deref())?;
    let due_at = parse_opt_datetime(payload.due_at.as_deref())?;
    validate_time_range(start_at.as_deref(), due_at.as_deref())?;
    let max_attempts = validate_max_attempts(payload.max_attempts.unwrap_or(1))?;
    let rubric_json = normalize_rubric(payload.rubric_json.as_ref())?;
    let allow_resubmission = payload.allow_resubmission.unwrap_or(false);
    let kp_input = payload.chapter_kp_id.or(payload.knowledge_point_id);
    let mut chapter_kp_id: Option<i64> = None;
    let mut quiz_resource_id: Option<i64> = None;
    let mut experiment_id: Option<i64> = None;
    let mut assignment_instructions = payload.assignment_instructions.unwrap_or_default();
    let mut validated_questions: Vec<ValidatedQuestion> = Vec::new();

    match task_type.as_str() {
        "chapter" => {
            let Some(kp_id) = kp_input else {
                return Err(ApiError::unprocessable("章节学习任务必须选择知识点"));
            };
            validate_kp_in_course(&state.db, offering.course_id, kp_id).await?;
            if payload.experiment_id.is_some() {
                return Err(ApiError::unprocessable("只有实验任务可以关联虚拟实验"));
            }
            if payload.quiz_resource_id.is_some() {
                return Err(ApiError::unprocessable("只有测验任务可以关联测验资源"));
            }
            chapter_kp_id = Some(kp_id);
            if assignment_instructions.trim().is_empty() {
                assignment_instructions = description.clone();
            }
        }
        "quiz" => {
            if payload.experiment_id.is_some() {
                return Err(ApiError::unprocessable("只有实验任务可以关联虚拟实验"));
            }
            let questions_provided = payload.questions.is_some();
            let raw_questions = payload.questions.unwrap_or_default();
            let mut resource_id = payload.quiz_resource_id;
            if resource_id.is_none() {
                if !raw_questions.is_empty() {
                    resource_id = derive_resource_from_questions(&state.db, &raw_questions).await?;
                }
            }
            let Some(resource_id) = resource_id else {
                return Err(ApiError::unprocessable("测验任务必须选择测验资源"));
            };
            validate_quiz_resource(&state.db, offering.course_id, resource_id).await?;
            quiz_resource_id = Some(resource_id);
            if !questions_provided || raw_questions.is_empty() {
                // Snapshot all items belonging to the selected quiz resource.
                let ids = quiz_items_for_resource(&state.db, resource_id).await?;
                validated_questions = ids
                    .into_iter()
                    .enumerate()
                    .map(|(i, id)| ValidatedQuestion {
                        quiz_item_id: id,
                        order_index: (i + 1) as i64,
                        points: 1.0,
                    })
                    .collect();
            } else {
                validated_questions = validate_quiz_questions(
                    &state.db,
                    offering.course_id,
                    resource_id,
                    &raw_questions,
                )
                .await?;
            }
            assignment_instructions = String::new();
        }
        "assignment" => {
            if payload.experiment_id.is_some() {
                return Err(ApiError::unprocessable("只有实验任务可以关联虚拟实验"));
            }
            if payload.quiz_resource_id.is_some() {
                return Err(ApiError::unprocessable("只有测验任务可以关联测验资源"));
            }
            if let Some(kp_id) = kp_input {
                validate_kp_in_course(&state.db, offering.course_id, kp_id).await?;
                chapter_kp_id = Some(kp_id);
            }
            if assignment_instructions.trim().is_empty() {
                assignment_instructions = description.clone();
            }
        }
        "experiment" => {
            if payload.quiz_resource_id.is_some() {
                return Err(ApiError::unprocessable("只有测验任务可以关联测验资源"));
            }
            let Some(exp_id) = payload.experiment_id else {
                return Err(ApiError::unprocessable("实验任务必须选择已发布的虚拟实验"));
            };
            let resolved_kp =
                validate_experiment_for_task(&state.db, offering.course_id, exp_id, kp_input)
                    .await?;
            chapter_kp_id = resolved_kp;
            experiment_id = Some(exp_id);
            if assignment_instructions.trim().is_empty() {
                assignment_instructions = description.clone();
            }
        }
        _ => unreachable!(),
    }
    let total_points = resolve_total_points(
        payload.total_points,
        &validated_questions,
        DEFAULT_TOTAL_POINTS,
    )?;

    let now = now_iso();
    let mut tx = state.db.begin().await?;
    lock_transaction_for_write(&mut tx, user.id).await?;
    let res = sqlx::query(
        "INSERT INTO teaching_tasks(offering_id, task_type, title, description, chapter_kp_id, quiz_resource_id, \
         assignment_instructions, max_attempts, total_points, rubric_json, allow_resubmission, start_at, due_at, status, experiment_id, created_by, created_at, updated_at) \
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?, ?)",
    )
    .bind(offering_id)
    .bind(&task_type)
    .bind(&title)
    .bind(&description)
    .bind(chapter_kp_id)
    .bind(quiz_resource_id)
    .bind(&assignment_instructions)
    .bind(max_attempts)
    .bind(total_points)
    .bind(&rubric_json)
    .bind(allow_resubmission as i64)
    .bind(&start_at)
    .bind(&due_at)
    .bind(experiment_id)
    .bind(user.id)
    .bind(&now)
    .bind(&now)
    .execute(&mut *tx)
    .await?;
    let task_id = res.last_insert_rowid();
    if task_type == "quiz" {
        replace_quiz_questions(&mut tx, task_id, &validated_questions).await?;
    }
    tx.commit().await?;
    let task = get_task_or_404(&state.db, task_id).await?;
    Ok(Json(
        task_payload(&state.db, &task, true, true, false).await?,
    ))
}

#[derive(Debug, Deserialize)]
struct TaskUpdateRequest {
    title: Option<String>,
    description: Option<String>,
    assignment_instructions: Option<String>,
    #[serde(default, deserialize_with = "double_option")]
    knowledge_point_id: Option<Option<i64>>,
    #[serde(default, deserialize_with = "double_option")]
    chapter_kp_id: Option<Option<i64>>,
    #[serde(default, deserialize_with = "double_option")]
    quiz_resource_id: Option<Option<i64>>,
    #[serde(default, deserialize_with = "double_option")]
    experiment_id: Option<Option<i64>>,
    #[serde(default, deserialize_with = "double_option")]
    start_at: Option<Option<String>>,
    #[serde(default, deserialize_with = "double_option")]
    due_at: Option<Option<String>>,
    max_attempts: Option<i64>,
    total_points: Option<f64>,
    rubric_json: Option<Value>,
    allow_resubmission: Option<bool>,
    questions: Option<Vec<QuestionInput>>,
}

async fn update_task(
    State(state): State<AppState>,
    user: AuthUser,
    Path(task_id): Path<i64>,
    ApiJson(payload): ApiJson<TaskUpdateRequest>,
) -> ApiResult<Json<TaskResponse>> {
    let task = get_task_or_404(&state.db, task_id).await?;
    let offering = get_offering_or_404(&state.db, task.offering_id).await?;
    require_offering_teacher(&state.db, &user, offering.id).await?;
    if task.status == "archived" {
        return Err(ApiError::conflict("已归档任务不能编辑"));
    }
    let mut title = task.title.clone();
    if let Some(value) = payload.title {
        let trimmed = value.trim().to_string();
        if trimmed.is_empty() {
            return Err(ApiError::unprocessable("任务标题不能为空"));
        }
        title = trimmed;
    }
    let description = payload
        .description
        .unwrap_or_else(|| task.description.clone());
    let assignment_instructions = payload
        .assignment_instructions
        .unwrap_or_else(|| task.assignment_instructions.clone());
    let mut start_at = task.start_at.clone();
    if let Some(value) = payload.start_at {
        start_at = match value {
            Some(text) => parse_opt_datetime(Some(&text))?,
            None => None,
        };
    }
    let mut due_at = task.due_at.clone();
    if let Some(value) = payload.due_at {
        due_at = match value {
            Some(text) => parse_opt_datetime(Some(&text))?,
            None => None,
        };
    }
    validate_time_range(start_at.as_deref(), due_at.as_deref())?;
    let max_attempts = match payload.max_attempts {
        Some(value) => validate_max_attempts(value)?,
        None => task.max_attempts,
    };
    let rubric_json = match payload.rubric_json.as_ref() {
        Some(value) => normalize_rubric(Some(value))?,
        None => task.rubric_json.clone(),
    };
    let allow_resubmission = payload
        .allow_resubmission
        .unwrap_or(task.allow_resubmission);

    let mut chapter_kp_id = task.chapter_kp_id;
    let kp_update = payload.chapter_kp_id.or(payload.knowledge_point_id);
    if let Some(kp_opt) = kp_update {
        match task.task_type.as_str() {
            "chapter" => {
                let Some(kp_id) = kp_opt else {
                    return Err(ApiError::unprocessable("章节学习任务必须选择知识点"));
                };
                validate_kp_in_course(&state.db, offering.course_id, kp_id).await?;
                chapter_kp_id = Some(kp_id);
            }
            "assignment" => {
                if let Some(kp_id) = kp_opt {
                    validate_kp_in_course(&state.db, offering.course_id, kp_id).await?;
                }
                chapter_kp_id = kp_opt;
            }
            "experiment" => {
                if let Some(kp_id) = kp_opt {
                    validate_kp_in_course(&state.db, offering.course_id, kp_id).await?;
                }
                chapter_kp_id = kp_opt;
            }
            _ => {}
        }
    }
    let mut experiment_id = task.experiment_id;
    if let Some(exp_opt) = payload.experiment_id {
        if task.task_type != "experiment" {
            if exp_opt.is_some() {
                return Err(ApiError::unprocessable("只有实验任务可以关联虚拟实验"));
            }
        } else {
            experiment_id = exp_opt;
        }
    }
    let mut quiz_resource_id = task.quiz_resource_id;
    let mut resource_changed = false;
    if let Some(res_opt) = payload.quiz_resource_id {
        if task.task_type != "quiz" {
            if res_opt.is_some() {
                return Err(ApiError::unprocessable("只有测验任务可以关联测验资源"));
            }
        } else {
            if let Some(res_id) = res_opt {
                validate_quiz_resource(&state.db, offering.course_id, res_id).await?;
                if quiz_resource_id != Some(res_id) {
                    resource_changed = true;
                }
                quiz_resource_id = Some(res_id);
            } else {
                quiz_resource_id = None;
                resource_changed = true;
            }
        }
    }
    if task.task_type == "experiment" {
        if let Some(exp_id) = experiment_id {
            let resolved =
                validate_experiment_for_task(&state.db, offering.course_id, exp_id, chapter_kp_id)
                    .await?;
            if chapter_kp_id.is_none() {
                chapter_kp_id = resolved;
            }
        }
    }
    let (existing_submissions,): (i64,) =
        sqlx::query_as("SELECT COUNT(*) FROM task_submissions WHERE task_id = ?")
            .bind(task_id)
            .fetch_one(&state.db)
            .await?;
    let mut new_questions: Option<Vec<ValidatedQuestion>> = None;
    if let Some(questions) = payload.questions {
        if task.task_type != "quiz" {
            return Err(ApiError::unprocessable("只有测验任务可以设置题目"));
        }
        if existing_submissions > 0 {
            return Err(ApiError::conflict("任务已有学生作答，不能更换题目"));
        }
        let resource_id = match quiz_resource_id {
            Some(id) => id,
            None => derive_resource_from_questions(&state.db, &questions)
                .await?
                .ok_or_else(|| ApiError::unprocessable("测验任务必须选择测验资源"))?,
        };
        validate_quiz_resource(&state.db, offering.course_id, resource_id).await?;
        quiz_resource_id = Some(resource_id);
        let validated =
            validate_quiz_questions(&state.db, offering.course_id, resource_id, &questions).await?;
        new_questions = Some(validated);
    } else if task.task_type == "quiz" && resource_changed {
        if existing_submissions > 0 {
            return Err(ApiError::conflict("任务已有学生作答，不能更换题目"));
        }
        if let Some(resource_id) = quiz_resource_id {
            let ids = quiz_items_for_resource(&state.db, resource_id).await?;
            new_questions = Some(
                ids.into_iter()
                    .enumerate()
                    .map(|(i, id)| ValidatedQuestion {
                        quiz_item_id: id,
                        order_index: (i + 1) as i64,
                        points: 1.0,
                    })
                    .collect(),
            );
        } else {
            new_questions = Some(Vec::new());
        }
    }

    let total_points = if let Some(value) = payload.total_points {
        validate_total_points(value)?
    } else if let Some(questions) = new_questions.as_ref() {
        if questions.is_empty() {
            task.total_points
        } else {
            questions.iter().map(|q| q.points).sum()
        }
    } else {
        task.total_points
    };
    let now = now_iso();
    let mut tx = state.db.begin().await?;
    lock_transaction_for_write(&mut tx, user.id).await?;
    sqlx::query(
        "UPDATE teaching_tasks SET title = ?, description = ?, chapter_kp_id = ?, quiz_resource_id = ?, \
         assignment_instructions = ?, max_attempts = ?, total_points = ?, rubric_json = ?, allow_resubmission = ?, \
         start_at = ?, due_at = ?, experiment_id = ?, updated_at = ? \
         WHERE id = ?",
    )
    .bind(&title)
    .bind(&description)
    .bind(chapter_kp_id)
    .bind(quiz_resource_id)
    .bind(&assignment_instructions)
    .bind(max_attempts)
    .bind(total_points)
    .bind(&rubric_json)
    .bind(allow_resubmission as i64)
    .bind(&start_at)
    .bind(&due_at)
    .bind(experiment_id)
    .bind(&now)
    .bind(task_id)
    .execute(&mut *tx)
    .await?;
    if let Some(questions) = new_questions {
        replace_quiz_questions(&mut tx, task_id, &questions).await?;
    }
    tx.commit().await?;
    let updated = get_task_or_404(&state.db, task_id).await?;
    Ok(Json(
        task_payload(&state.db, &updated, true, true, false).await?,
    ))
}

async fn publish_task(
    State(state): State<AppState>,
    user: AuthUser,
    Path(task_id): Path<i64>,
) -> ApiResult<Json<TaskResponse>> {
    let task = get_task_or_404(&state.db, task_id).await?;
    let offering = get_offering_or_404(&state.db, task.offering_id).await?;
    require_offering_teacher(&state.db, &user, offering.id).await?;
    if task.status != "draft" {
        return Err(ApiError::conflict("只有草稿任务可以发布"));
    }
    if offering.status == "archived" {
        return Err(ApiError::conflict("教学班已归档，不能发布新任务"));
    }
    match task.task_type.as_str() {
        "chapter" => {
            let Some(kp_id) = task.chapter_kp_id else {
                return Err(ApiError::unprocessable("章节学习任务必须选择知识点"));
            };
            validate_kp_in_course(&state.db, offering.course_id, kp_id).await?;
        }
        "quiz" => {
            let Some(resource_id) = task.quiz_resource_id else {
                return Err(ApiError::unprocessable("测验任务必须选择测验资源"));
            };
            validate_quiz_resource(&state.db, offering.course_id, resource_id).await?;
            let rows = task_question_rows(&state.db, task.id).await?;
            if rows.is_empty() {
                return Err(ApiError::unprocessable("测验任务至少需要一道题目"));
            }
            for row in rows {
                if row.course_id != offering.course_id {
                    return Err(ApiError::unprocessable("任务包含不属于当前课程的题目"));
                }
                if row.resource_id != Some(resource_id) {
                    return Err(ApiError::unprocessable("任务包含不属于所选测验资源的题目"));
                }
            }
        }
        "experiment" => {
            let Some(exp_id) = task.experiment_id else {
                return Err(ApiError::unprocessable("实验任务必须关联已发布的虚拟实验"));
            };
            let _ = validate_experiment_for_task(
                &state.db,
                offering.course_id,
                exp_id,
                task.chapter_kp_id,
            )
            .await?;
        }
        "assignment" => {
            if let Some(kp_id) = task.chapter_kp_id {
                validate_kp_in_course(&state.db, offering.course_id, kp_id).await?;
            }
        }
        _ => return Err(ApiError::unprocessable("任务类型无效")),
    }
    sqlx::query("UPDATE teaching_tasks SET status = 'published', updated_at = ? WHERE id = ?")
        .bind(now_iso())
        .bind(task_id)
        .execute(&state.db)
        .await?;
    let updated = get_task_or_404(&state.db, task_id).await?;
    Ok(Json(
        task_payload(&state.db, &updated, true, true, false).await?,
    ))
}

async fn close_task(
    State(state): State<AppState>,
    user: AuthUser,
    Path(task_id): Path<i64>,
) -> ApiResult<Json<TaskResponse>> {
    let task = get_task_or_404(&state.db, task_id).await?;
    let _ = get_offering_or_404(&state.db, task.offering_id).await?;
    require_offering_teacher(&state.db, &user, task.offering_id).await?;
    if task.status == "closed" {
        return Ok(Json(
            task_payload(&state.db, &task, true, true, false).await?,
        ));
    }
    if task.status != "published" {
        return Err(ApiError::conflict("只有已发布任务可以关闭"));
    }
    sqlx::query("UPDATE teaching_tasks SET status = 'closed', updated_at = ? WHERE id = ?")
        .bind(now_iso())
        .bind(task_id)
        .execute(&state.db)
        .await?;
    let updated = get_task_or_404(&state.db, task_id).await?;
    Ok(Json(
        task_payload(&state.db, &updated, true, true, false).await?,
    ))
}

async fn archive_task(
    State(state): State<AppState>,
    user: AuthUser,
    Path(task_id): Path<i64>,
) -> ApiResult<Json<TaskResponse>> {
    let task = get_task_or_404(&state.db, task_id).await?;
    let _ = get_offering_or_404(&state.db, task.offering_id).await?;
    require_offering_teacher(&state.db, &user, task.offering_id).await?;
    sqlx::query("UPDATE teaching_tasks SET status = 'archived', updated_at = ? WHERE id = ?")
        .bind(now_iso())
        .bind(task_id)
        .execute(&state.db)
        .await?;
    let updated = get_task_or_404(&state.db, task_id).await?;
    Ok(Json(
        task_payload(&state.db, &updated, true, true, false).await?,
    ))
}

#[derive(Debug, Deserialize)]
struct TaskListQuery {
    task_type: Option<String>,
    status: Option<String>,
}

async fn list_offering_tasks(
    State(state): State<AppState>,
    user: AuthUser,
    Path(offering_id): Path<i64>,
    Query(params): Query<TaskListQuery>,
) -> ApiResult<Json<serde_json::Value>> {
    let _ = get_offering_or_404(&state.db, offering_id).await?;
    require_offering_teacher(&state.db, &user, offering_id).await?;
    if let Some(tt) = params.task_type.as_deref() {
        if !tt.is_empty() && !matches!(tt, "chapter" | "quiz" | "assignment" | "experiment") {
            return Err(ApiError::unprocessable("任务类型筛选无效"));
        }
    }
    if let Some(st) = params.status.as_deref() {
        if !st.is_empty() && !matches!(st, "draft" | "published" | "closed" | "archived") {
            return Err(ApiError::unprocessable("任务状态筛选无效"));
        }
    }
    let task_type = params.task_type.filter(|v| !v.is_empty());
    let status = params.status.filter(|v| !v.is_empty());
    let rows: Vec<TaskRow> = sqlx::query_as(
        "SELECT id, offering_id, task_type, title, description, chapter_kp_id, quiz_resource_id, \
         assignment_instructions, max_attempts, total_points, rubric_json, CAST(allow_resubmission AS INTEGER) != 0 AS allow_resubmission, \
         start_at, due_at, status, experiment_id, created_by, created_at, updated_at \
         FROM teaching_tasks WHERE offering_id = ? AND (? IS NULL OR task_type = ?) AND (? IS NULL OR status = ?) \
         ORDER BY id DESC",
    )
    .bind(offering_id)
    .bind(task_type.clone())
    .bind(task_type)
    .bind(status.clone())
    .bind(status)
    .fetch_all(&state.db)
    .await?;
    let mut tasks = Vec::with_capacity(rows.len());
    for row in &rows {
        tasks.push(task_payload(&state.db, row, true, false, true).await?);
    }
    Ok(Json(
        serde_json::json!({"count": tasks.len(), "tasks": tasks}),
    ))
}

async fn get_task(
    State(state): State<AppState>,
    user: AuthUser,
    Path(task_id): Path<i64>,
) -> ApiResult<Json<TaskResponse>> {
    let task = get_task_or_404(&state.db, task_id).await?;
    let _ = get_offering_or_404(&state.db, task.offering_id).await?;
    require_offering_teacher(&state.db, &user, task.offering_id).await?;
    Ok(Json(
        task_payload(&state.db, &task, true, true, true).await?,
    ))
}

#[derive(Debug, Clone, sqlx::FromRow)]
struct StatSubmissionRow {
    id: i64,
    student_id: i64,
    status: String,
    score: Option<f64>,
    teacher_score: Option<f64>,
    started_at: String,
    submitted_at: Option<String>,
    graded_at: Option<String>,
}

pub async fn task_stats(pool: &sqlx::SqlitePool, task: &TaskRow) -> ApiResult<TaskStats> {
    let member_rows: Vec<(i64,)> = sqlx::query_as(
        "SELECT student_id FROM offering_members WHERE offering_id = ? AND status = 'active' ORDER BY student_id ASC",
    )
    .bind(task.offering_id)
    .fetch_all(pool)
    .await?;
    let member_ids: Vec<i64> = member_rows.into_iter().map(|(id,)| id).collect();
    let mut users: HashMap<i64, (String, String)> = HashMap::new();
    if !member_ids.is_empty() {
        let mut qb =
            QueryBuilder::<Sqlite>::new("SELECT id, username, email FROM users WHERE id IN (");
        {
            let mut sep = qb.separated(", ");
            for id in &member_ids {
                sep.push_bind(*id);
            }
        }
        qb.push(")");
        let rows: Vec<(i64, String, String)> = qb.build_query_as().fetch_all(pool).await?;
        for (id, username, email) in rows {
            users.insert(id, (username, email));
        }
    }
    let mut submissions: HashMap<i64, Vec<StatSubmissionRow>> = HashMap::new();
    if !member_ids.is_empty() {
        let mut qb = QueryBuilder::<Sqlite>::new(
            "SELECT id, student_id, status, score, teacher_score, started_at, submitted_at, graded_at \
             FROM task_submissions WHERE task_id = ",
        );
        qb.push_bind(task.id);
        qb.push(" AND student_id IN (");
        {
            let mut sep = qb.separated(", ");
            for id in &member_ids {
                sep.push_bind(*id);
            }
        }
        qb.push(") ORDER BY attempt_no ASC, id ASC");
        let rows: Vec<StatSubmissionRow> = qb.build_query_as().fetch_all(pool).await?;
        for row in rows {
            submissions.entry(row.student_id).or_default().push(row);
        }
    }
    let due_passed = task.due_at.as_deref().map(is_past).unwrap_or(false);
    let mut completed = 0i64;
    let mut submitted = 0i64;
    let mut not_submitted = 0i64;
    let mut in_progress = 0i64;
    let mut overdue = 0i64;
    let mut graded = 0i64;
    let mut pending_grading = 0i64;
    let mut scores: Vec<f64> = Vec::new();
    let mut students: Vec<TaskStatsStudent> = Vec::new();
    for student_id in &member_ids {
        let rows = submissions.get(student_id).cloned().unwrap_or_default();
        let attempts: Vec<&StatSubmissionRow> =
            rows.iter().filter(|r| r.status != "in_progress").collect();
        let latest = attempts.last().copied();
        let any_in_progress = rows.iter().any(|r| r.status == "in_progress");
        let has_submitted = latest.is_some();
        let is_completed = latest.map(|r| r.status == "graded").unwrap_or(false);
        let is_overdue = task.status == "published" && due_passed && !has_submitted;
        let participation_status = if is_completed {
            "completed"
        } else if latest.map(|r| r.status == "submitted").unwrap_or(false) {
            "submitted"
        } else if any_in_progress {
            "in_progress"
        } else {
            "not_started"
        };
        if is_completed {
            completed += 1;
        }
        if has_submitted {
            submitted += 1;
        } else {
            not_submitted += 1;
        }
        if participation_status == "in_progress" {
            in_progress += 1;
        }
        if is_overdue {
            overdue += 1;
        }
        if is_completed {
            graded += 1;
        }
        if matches!(task.task_type.as_str(), "assignment" | "experiment")
            && latest.map(|r| r.status == "submitted").unwrap_or(false)
        {
            pending_grading += 1;
        }
        let final_score = latest.and_then(|r| {
            if r.status == "graded" {
                effective_final_score(&r.status, r.score, r.teacher_score)
            } else {
                None
            }
        });
        if let Some(score) = final_score {
            scores.push(score / task.total_points.max(f64::EPSILON));
        }
        let (username, email) = users.get(student_id).cloned().unwrap_or_default();
        let started_at = rows
            .iter()
            .map(|r| r.started_at.clone())
            .min()
            .or_else(|| latest.map(|r| r.started_at.clone()));
        students.push(TaskStatsStudent {
            student_id: *student_id,
            username,
            email,
            participation_status: participation_status.to_string(),
            started_at,
            submitted_at: latest.and_then(|r| r.submitted_at.clone()),
            completed_at: latest.and_then(|r| {
                if r.status == "graded" {
                    r.graded_at.clone().or_else(|| r.submitted_at.clone())
                } else {
                    None
                }
            }),
            submission_count: attempts.len() as i64,
            latest_submission_id: latest.map(|r| r.id),
            grading_status: latest.map(|r| map_grading_status(&r.status)),
            final_score,
            total_points: task.total_points,
            overdue: is_overdue,
        });
    }
    let expected = member_ids.len() as i64;
    let avg_score_ratio = if scores.is_empty() {
        None
    } else {
        Some(round4(scores.iter().sum::<f64>() / scores.len() as f64))
    };
    Ok(TaskStats {
        task_id: task.id,
        task_type: task.task_type.clone(),
        status: task.status.clone(),
        expected,
        completed,
        submitted,
        not_submitted,
        in_progress,
        overdue,
        graded,
        pending_grading,
        completion_rate: if expected > 0 {
            round4(completed as f64 / expected as f64)
        } else {
            0.0
        },
        submission_rate: if expected > 0 {
            round4(submitted as f64 / expected as f64)
        } else {
            0.0
        },
        avg_score_ratio,
        students,
    })
}

fn round4(value: f64) -> f64 {
    (value * 10000.0).round() / 10000.0
}

#[derive(Debug, Serialize)]
struct TaskStatsEnvelope {
    title: String,
    due_at: Option<String>,
    total_points: f64,
    #[serde(flatten)]
    stats: TaskStats,
}

async fn get_task_stats(
    State(state): State<AppState>,
    user: AuthUser,
    Path(task_id): Path<i64>,
) -> ApiResult<Json<TaskStatsEnvelope>> {
    let task = get_task_or_404(&state.db, task_id).await?;
    let _ = get_offering_or_404(&state.db, task.offering_id).await?;
    require_offering_teacher(&state.db, &user, task.offering_id).await?;
    let stats = task_stats(&state.db, &task).await?;
    Ok(Json(TaskStatsEnvelope {
        title: task.title.clone(),
        due_at: task.due_at.clone(),
        total_points: task.total_points,
        stats,
    }))
}

// ---------------------------------------------------------------------------
// Student task center
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, Serialize)]
pub struct ExperimentAttemptBrief {
    pub id: i64,
    pub status: String,
    pub score: Option<f64>,
    pub teacher_score: Option<f64>,
    pub experiment_version: i64,
    pub started_at: String,
    pub submitted_at: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
pub struct ExperimentBrief {
    pub id: Option<i64>,
    pub title: String,
    pub experiment_type: String,
    pub config_version: Option<i64>,
    pub status: String,
    pub asset_id: Option<i64>,
    pub goal: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct StudentTaskResponse {
    pub id: i64,
    pub offering_id: i64,
    pub course_uuid: String,
    pub course_name: String,
    pub offering_name: String,
    pub teacher_names: Vec<String>,
    pub task_type: String,
    pub title: String,
    pub description: String,
    pub experiment_id: Option<i64>,
    pub experiment_title: String,
    pub experiment_type: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub experiment_attempts: Option<Vec<ExperimentAttemptBrief>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub experiment: Option<ExperimentBrief>,
    pub knowledge_point_id: Option<i64>,
    pub knowledge_point_title: String,
    pub chapter_no: Option<i64>,
    pub start_at: Option<String>,
    pub due_at: Option<String>,
    pub status: String,
    pub total_points: f64,
    pub max_attempts: i64,
    pub allow_resubmission: bool,
    pub question_count: i64,
    pub student_status: String,
    pub participation_status: String,
    pub started_at: Option<String>,
    pub submitted_at: Option<String>,
    pub completed_at: Option<String>,
    pub overdue: bool,
    pub submission_count: i64,
    pub latest_submission_id: Option<i64>,
    pub latest_grading_status: Option<String>,
    pub final_score: Option<f64>,
    pub rubric_json: Vec<Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub questions: Option<Vec<TaskQuestionResponse>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub submissions: Option<Vec<SubmissionResponse>>,
}

async fn teacher_names_for_offering(
    pool: &sqlx::SqlitePool,
    offering_id: i64,
) -> ApiResult<Vec<String>> {
    let rows: Vec<(String, String)> = sqlx::query_as(
        "SELECT COALESCE(u.username, '') AS username, COALESCE(u.email, '') AS email \
         FROM offering_teachers ot LEFT JOIN users u ON u.id = ot.teacher_id \
         WHERE ot.offering_id = ? AND ot.is_active = 1 ORDER BY ot.id ASC",
    )
    .bind(offering_id)
    .fetch_all(pool)
    .await?;
    Ok(rows
        .into_iter()
        .map(|(username, email)| {
            if username.trim().is_empty() {
                email
            } else {
                username
            }
        })
        .filter(|v| !v.trim().is_empty())
        .collect())
}

async fn submission_rows_for_student(
    pool: &sqlx::SqlitePool,
    task_id: i64,
    student_id: i64,
) -> ApiResult<Vec<SubmissionRow>> {
    let rows: Vec<SubmissionRow> = sqlx::query_as(
        "SELECT id, task_id, student_id, status, attempt_no, content_text, answer_json, started_at, \
         submitted_at, score, max_score, teacher_score, teacher_feedback, graded_by, graded_at, \
         ai_suggest_json, experiment_attempt_id, created_at, updated_at \
         FROM task_submissions WHERE task_id = ? AND student_id = ? ORDER BY attempt_no ASC, id ASC",
    )
    .bind(task_id)
    .bind(student_id)
    .fetch_all(pool)
    .await?;
    Ok(rows)
}

async fn build_student_task_payload(
    pool: &sqlx::SqlitePool,
    task: &TaskRow,
    student_id: i64,
    detail: bool,
) -> ApiResult<StudentTaskResponse> {
    let offering = get_offering_or_404(pool, task.offering_id).await?;
    let (course_uuid, course_name) = course_brief(pool, offering.course_id).await?;
    let (kp_title, _kp_code, chapter_no) = kp_brief(pool, task.chapter_kp_id).await?;
    let teacher_names = teacher_names_for_offering(pool, task.offering_id).await?;
    let (experiment_title, experiment_type): (String, String) =
        if let Some(exp_id) = task.experiment_id {
            let row: Option<(String, String)> =
                sqlx::query_as("SELECT title, experiment_type FROM experiments WHERE id = ?")
                    .bind(exp_id)
                    .fetch_optional(pool)
                    .await?;
            row.unwrap_or_else(|| (String::new(), String::new()))
        } else {
            (String::new(), String::new())
        };
    let (question_count,): (i64,) =
        sqlx::query_as("SELECT COUNT(*) FROM task_quiz_items WHERE task_id = ?")
            .bind(task.id)
            .fetch_one(pool)
            .await?;
    let rows = submission_rows_for_student(pool, task.id, student_id).await?;
    let attempts: Vec<&SubmissionRow> = rows.iter().filter(|r| r.status != "in_progress").collect();
    let latest = attempts.last().copied();
    let any_in_progress = rows.iter().any(|r| r.status == "in_progress");
    let student_status = if latest.map(|r| r.status == "graded").unwrap_or(false) {
        "completed"
    } else if latest.map(|r| r.status == "submitted").unwrap_or(false) {
        "submitted"
    } else if any_in_progress {
        "in_progress"
    } else {
        "pending"
    };
    let participation_status = match student_status {
        "completed" => "completed",
        "submitted" => "submitted",
        "in_progress" => "in_progress",
        _ => "not_started",
    };
    let final_score = latest.and_then(|r| {
        if r.status == "graded" {
            effective_final_score(&r.status, r.score, r.teacher_score)
        } else {
            None
        }
    });
    let started_at = rows.iter().map(|r| r.started_at.clone()).min();
    let submitted_at = latest.and_then(|r| r.submitted_at.clone());
    let completed_at = latest.and_then(|r| {
        if r.status == "graded" {
            r.graded_at.clone().or_else(|| r.submitted_at.clone())
        } else {
            None
        }
    });
    let overdue = task.status == "published"
        && task.due_at.as_deref().map(is_past).unwrap_or(false)
        && !matches!(student_status, "submitted" | "completed");
    let description = if task.description.trim().is_empty() {
        task.assignment_instructions.clone()
    } else {
        task.description.clone()
    };
    let mut payload = StudentTaskResponse {
        id: task.id,
        offering_id: task.offering_id,
        course_uuid,
        course_name,
        offering_name: offering.name.clone(),
        teacher_names,
        task_type: task.task_type.clone(),
        title: task.title.clone(),
        description,
        experiment_id: task.experiment_id,
        experiment_title,
        experiment_type,
        experiment_attempts: None,
        experiment: None,
        knowledge_point_id: task.chapter_kp_id,
        knowledge_point_title: kp_title,
        chapter_no,
        start_at: task.start_at.clone(),
        due_at: task.due_at.clone(),
        status: task.status.clone(),
        total_points: task.total_points,
        max_attempts: task.max_attempts,
        allow_resubmission: task.allow_resubmission,
        question_count: if task.task_type == "quiz" {
            question_count
        } else {
            0
        },
        student_status: student_status.to_string(),
        participation_status: participation_status.to_string(),
        started_at,
        submitted_at,
        completed_at,
        overdue,
        submission_count: attempts.len() as i64,
        latest_submission_id: latest.map(|r| r.id),
        latest_grading_status: latest.map(|r| map_grading_status(&r.status)),
        final_score,
        rubric_json: parse_rubric(&task.rubric_json),
        questions: None,
        submissions: None,
    };
    if detail {
        if task.task_type == "quiz" {
            let qrows = task_question_rows(pool, task.id).await?;
            payload.questions = Some(
                qrows
                    .iter()
                    .map(|row| question_payload(task.id, row, false))
                    .collect(),
            );
        }
        let mut subs = Vec::new();
        for row in attempts.iter().rev() {
            subs.push(build_submission_payload(pool, row).await?);
        }
        payload.submissions = Some(subs);
        if task.task_type == "experiment" {
            if let Some(exp_id) = task.experiment_id {
                let exp: Option<(i64, String, String, i64, String, i64, String)> = sqlx::query_as(
                    "SELECT id, title, experiment_type, config_version, status, asset_id, config_json FROM experiments WHERE id = ?",
                )
                .bind(exp_id)
                .fetch_optional(pool)
                .await?;
                if let Some((
                    id,
                    title,
                    experiment_type,
                    config_version,
                    status,
                    asset_id,
                    config_json,
                )) = exp
                {
                    let goal = serde_json::from_str::<Value>(&config_json)
                        .ok()
                        .and_then(|v| {
                            v.pointer("/guide/goal")
                                .and_then(|g| g.as_str())
                                .map(|s| s.to_string())
                        })
                        .unwrap_or_default();
                    payload.experiment = Some(ExperimentBrief {
                        id: Some(id),
                        title,
                        experiment_type,
                        config_version: Some(config_version),
                        status,
                        asset_id: Some(asset_id),
                        goal,
                    });
                }
            }
            let attempt_rows: Vec<(i64, String, Option<f64>, i64, String, Option<String>, Option<f64>)> =
                sqlx::query_as(
                    "SELECT ea.id, ea.status, ea.score, ea.experiment_version, ea.started_at, ea.submitted_at, \
                     (SELECT ts.teacher_score FROM task_submissions ts WHERE ts.experiment_attempt_id = ea.id \
                      AND ts.student_id = ea.user_id ORDER BY ts.id DESC LIMIT 1) AS teacher_score \
                     FROM experiment_attempts ea WHERE ea.user_id = ? AND ea.teaching_task_id = ? ORDER BY ea.id DESC",
                )
                .bind(student_id)
                .bind(task.id)
                .fetch_all(pool)
                .await?;
            payload.experiment_attempts = Some(
                attempt_rows
                    .into_iter()
                    .map(
                        |(
                            id,
                            status,
                            score,
                            experiment_version,
                            started_at,
                            submitted_at,
                            teacher_score,
                        )| {
                            ExperimentAttemptBrief {
                                id,
                                status,
                                score,
                                teacher_score,
                                experiment_version,
                                started_at,
                                submitted_at,
                            }
                        },
                    )
                    .collect(),
            );
        }
    }
    Ok(payload)
}

async fn active_membership_offering_ids(
    pool: &sqlx::SqlitePool,
    student_id: i64,
) -> ApiResult<Vec<i64>> {
    let rows: Vec<(i64,)> = sqlx::query_as(
        "SELECT offering_id FROM offering_members WHERE student_id = ? AND status = 'active' ORDER BY offering_id ASC",
    )
    .bind(student_id)
    .fetch_all(pool)
    .await?;
    Ok(rows.into_iter().map(|(id,)| id).collect())
}

#[derive(Debug, Deserialize)]
struct MyTasksQuery {
    status: Option<String>,
    task_type: Option<String>,
    offering_id: Option<i64>,
}

async fn list_my_tasks(
    State(state): State<AppState>,
    user: AuthUser,
    Query(params): Query<MyTasksQuery>,
) -> ApiResult<Json<serde_json::Value>> {
    if user.role != "student" {
        return Err(ApiError::forbidden("只有学生可以查看我的任务"));
    }
    if let Some(status) = params.status.as_deref() {
        if !status.is_empty()
            && !matches!(
                status,
                "all" | "pending" | "in_progress" | "submitted" | "completed"
            )
        {
            return Err(ApiError::unprocessable("任务状态筛选无效"));
        }
    }
    if let Some(task_type) = params.task_type.as_deref() {
        if !task_type.is_empty()
            && !matches!(task_type, "chapter" | "quiz" | "assignment" | "experiment")
        {
            return Err(ApiError::unprocessable("任务类型筛选无效"));
        }
    }
    let mut offering_ids = active_membership_offering_ids(&state.db, user.id).await?;
    if let Some(offering_id) = params.offering_id {
        if !offering_ids.contains(&offering_id) {
            return Ok(Json(serde_json::json!({"count": 0, "tasks": []})));
        }
        offering_ids = vec![offering_id];
    }
    if offering_ids.is_empty() {
        return Ok(Json(serde_json::json!({"count": 0, "tasks": []})));
    }
    let task_type = params.task_type.filter(|v| !v.is_empty());
    let mut qb = QueryBuilder::<Sqlite>::new(
        "SELECT id, offering_id, task_type, title, description, chapter_kp_id, quiz_resource_id, \
         assignment_instructions, max_attempts, total_points, rubric_json, CAST(allow_resubmission AS INTEGER) != 0 AS allow_resubmission, \
         start_at, due_at, status, experiment_id, created_by, created_at, updated_at \
         FROM teaching_tasks WHERE status IN ('published', 'closed') AND offering_id IN (",
    );
    {
        let mut sep = qb.separated(", ");
        for id in &offering_ids {
            sep.push_bind(*id);
        }
    }
    qb.push(") AND (");
    qb.push_bind(task_type.clone());
    qb.push(" IS NULL OR task_type = ");
    qb.push_bind(task_type);
    qb.push(") ORDER BY id DESC");
    let rows: Vec<TaskRow> = qb.build_query_as().fetch_all(&state.db).await?;
    let status_filter = params.status.filter(|v| !v.is_empty() && v != "all");
    let mut tasks = Vec::new();
    for row in &rows {
        let payload = build_student_task_payload(&state.db, row, user.id, false).await?;
        if let Some(filter) = status_filter.as_deref() {
            if payload.student_status != filter {
                continue;
            }
        }
        tasks.push(payload);
    }
    tasks.sort_by(|a, b| {
        let ka = (
            a.student_status == "completed",
            a.due_at.is_none(),
            a.due_at.clone().unwrap_or_else(|| "9999-12-31".to_string()),
            -a.id,
        );
        let kb = (
            b.student_status == "completed",
            b.due_at.is_none(),
            b.due_at.clone().unwrap_or_else(|| "9999-12-31".to_string()),
            -b.id,
        );
        ka.cmp(&kb)
    });
    Ok(Json(
        serde_json::json!({"count": tasks.len(), "tasks": tasks}),
    ))
}

async fn student_task_for_access(
    pool: &sqlx::SqlitePool,
    user: &AuthUser,
    task_id: i64,
) -> ApiResult<(TaskRow, OfferingRow)> {
    if user.role != "student" {
        return Err(ApiError::forbidden("只有学生可以查看任务详情"));
    }
    let task = get_task_or_404(pool, task_id).await?;
    let offering = get_offering_or_404(pool, task.offering_id).await?;
    let member = crate::teaching::is_active_offering_member(pool, offering.id, user.id).await?;
    if !member {
        return Err(ApiError::forbidden("你未加入该教学班"));
    }
    Ok((task, offering))
}

async fn get_my_task(
    State(state): State<AppState>,
    user: AuthUser,
    Path(task_id): Path<i64>,
) -> ApiResult<Json<StudentTaskResponse>> {
    let (task, _offering) = student_task_for_access(&state.db, &user, task_id).await?;
    if !matches!(task.status.as_str(), "published" | "closed") {
        return Err(ApiError::not_found("教学任务不存在"));
    }
    Ok(Json(
        build_student_task_payload(&state.db, &task, user.id, true).await?,
    ))
}

async fn start_my_task(
    State(state): State<AppState>,
    user: AuthUser,
    Path(task_id): Path<i64>,
) -> ApiResult<Json<StudentTaskResponse>> {
    let (task, _offering) = student_task_for_access(&state.db, &user, task_id).await?;
    if task.status == "draft" || task.status == "archived" {
        return Err(ApiError::not_found("教学任务不存在"));
    }
    if task.status != "published" {
        return Err(ApiError::conflict("教学任务已关闭"));
    }
    if let Some(start_at) = task.start_at.as_deref() {
        if crate::teaching::is_future(start_at) {
            return Err(ApiError::unprocessable("教学任务尚未开始"));
        }
    }
    if let Some(due_at) = task.due_at.as_deref() {
        if is_past(due_at) {
            return Err(ApiError::conflict("教学任务已截止"));
        }
    }
    let now = now_iso();
    let mut tx = state.db.begin().await?;
    lock_transaction_for_write(&mut tx, user.id).await?;
    let existing: Vec<(i64, String, i64)> = sqlx::query_as(
        "SELECT id, status, attempt_no FROM task_submissions WHERE task_id = ? AND student_id = ? ORDER BY attempt_no ASC, id ASC",
    )
    .bind(task.id)
    .bind(user.id)
    .fetch_all(&mut *tx)
    .await?;
    if task.task_type == "chapter" {
        if let Some(kp_id) = task.chapter_kp_id {
            sqlx::query(
                "INSERT INTO chapter_progress(user_id, kp_id, status, last_accessed_at, completed_at) \
                 VALUES (?, ?, 'in_progress', ?, NULL) \
                 ON CONFLICT(user_id, kp_id) DO UPDATE SET last_accessed_at = excluded.last_accessed_at",
            )
            .bind(user.id)
            .bind(kp_id)
            .bind(&now)
            .execute(&mut *tx)
            .await?;
        }
    }
    let finished_attempts = existing
        .iter()
        .filter(|(_, status, _)| status != "in_progress")
        .count() as i64;
    let has_in_progress = existing
        .iter()
        .any(|(_, status, _)| status == "in_progress");
    let resubmission_blocked =
        task.task_type == "assignment" && !task.allow_resubmission && finished_attempts >= 1;
    if resubmission_blocked
        || (!has_in_progress && task.max_attempts > 0 && finished_attempts >= task.max_attempts)
    {
        return Err(ApiError::conflict(if resubmission_blocked {
            "该任务不允许重新提交"
        } else {
            "已达到该任务允许的最大作答次数"
        }));
    }
    if existing.is_empty() {
        sqlx::query(
            "INSERT INTO task_submissions(task_id, student_id, status, attempt_no, content_text, answer_json, started_at, created_at, updated_at) \
             VALUES (?, ?, 'in_progress', 1, '', '{}', ?, ?, ?)",
        )
        .bind(task.id)
        .bind(user.id)
        .bind(&now)
        .bind(&now)
        .bind(&now)
        .execute(&mut *tx)
        .await?;
    }
    tx.commit().await?;
    Ok(Json(
        build_student_task_payload(&state.db, &task, user.id, true).await?,
    ))
}

async fn complete_my_task(
    State(state): State<AppState>,
    user: AuthUser,
    Path(task_id): Path<i64>,
) -> ApiResult<Json<StudentTaskResponse>> {
    let (task, _offering) = student_task_for_access(&state.db, &user, task_id).await?;
    if task.task_type != "chapter" {
        return Err(ApiError::unprocessable("只有章节学习任务可以标记完成"));
    }
    let Some(kp_id) = task.chapter_kp_id else {
        return Err(ApiError::unprocessable("章节任务未关联知识点"));
    };
    if task.status != "published" {
        return Err(ApiError::conflict("教学任务未发布或已关闭"));
    }
    if let Some(start_at) = task.start_at.as_deref() {
        if crate::teaching::is_future(start_at) {
            return Err(ApiError::unprocessable("教学任务尚未开始"));
        }
    }
    if let Some(due_at) = task.due_at.as_deref() {
        if is_past(due_at) {
            return Err(ApiError::conflict("教学任务已截止"));
        }
    }
    let now = now_iso();
    let mut tx = state.db.begin().await?;
    lock_transaction_for_write(&mut tx, user.id).await?;
    let rows: Vec<(i64, String, i64)> = sqlx::query_as(
        "SELECT id, status, attempt_no FROM task_submissions WHERE task_id = ? AND student_id = ? ORDER BY attempt_no ASC, id ASC",
    )
    .bind(task.id)
    .bind(user.id)
    .fetch_all(&mut *tx)
    .await?;
    let already_completed = rows.iter().any(|(_, status, _)| status == "graded");
    if !already_completed {
        let attempts = rows
            .iter()
            .filter(|(_, status, _)| status != "in_progress")
            .count() as i64;
        if task.max_attempts > 0 && attempts >= task.max_attempts {
            return Err(ApiError::conflict("已达到该任务允许的最大作答次数"));
        }
        let in_progress_id = rows
            .iter()
            .find(|(_, status, _)| status == "in_progress")
            .map(|(id, _, _)| *id);
        if let Some(id) = in_progress_id {
            sqlx::query(
                "UPDATE task_submissions SET status = 'graded', content_text = '', answer_json = '{\"source\":\"chapter_complete\"}', \
                 submitted_at = ?, score = ?, max_score = ?, graded_at = ?, updated_at = ? WHERE id = ?",
            )
            .bind(&now)
            .bind(task.total_points)
            .bind(task.total_points)
            .bind(&now)
            .bind(&now)
            .bind(id)
            .execute(&mut *tx)
            .await?;
        } else {
            let next_no = rows.iter().map(|(_, _, no)| *no).max().unwrap_or(0) + 1;
            sqlx::query(
                "INSERT INTO task_submissions(task_id, student_id, status, attempt_no, content_text, answer_json, started_at, submitted_at, score, max_score, graded_at, created_at, updated_at) \
                 VALUES (?, ?, 'graded', ?, '', '{\"source\":\"chapter_complete\"}', ?, ?, 100.0, 100.0, ?, ?, ?)",
            )
            .bind(task.id)
            .bind(user.id)
            .bind(next_no)
            .bind(&now)
            .bind(&now)
            .bind(&now)
            .bind(&now)
            .bind(&now)
            .execute(&mut *tx)
            .await?;
        }
        sqlx::query(
            "INSERT INTO chapter_progress(user_id, kp_id, status, last_accessed_at, completed_at) \
             VALUES (?, ?, 'completed', ?, ?) \
             ON CONFLICT(user_id, kp_id) DO UPDATE SET status = 'completed', last_accessed_at = excluded.last_accessed_at, \
             completed_at = COALESCE(chapter_progress.completed_at, excluded.completed_at)",
        )
        .bind(user.id)
        .bind(kp_id)
        .bind(&now)
        .bind(&now)
        .execute(&mut *tx)
        .await?;
    }
    tx.commit().await?;
    Ok(Json(
        build_student_task_payload(&state.db, &task, user.id, true).await?,
    ))
}

// Re-exported for submissions module use.
pub async fn fetch_task_with_offering(
    pool: &sqlx::SqlitePool,
    task_id: i64,
) -> ApiResult<(TaskRow, OfferingRow)> {
    let task = get_task_or_404(pool, task_id).await?;
    let offering = get_offering_or_404(pool, task.offering_id).await?;
    Ok((task, offering))
}

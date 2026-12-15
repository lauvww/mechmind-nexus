use std::collections::HashSet;

use axum::extract::{Path, Query, State};
use axum::Json;
use serde::Deserialize;
use serde_json::{json, Map, Value};

use crate::app::AppState;
use crate::auth::tokens::AuthUser;
use crate::error::{ApiError, ApiJson, ApiResult};
use crate::experiments::config::{config_for_student, crank_slider_geometry_error};
use crate::experiments::grading::auto_grade;
use crate::experiments::{
    can_manage_experiment, experiment_consumable, experiment_knowledge_points, load_experiment,
    ExperimentRow,
};

const MAX_RESULT_BYTES: usize = 400_000;
const MAX_FIELD_BYTES: usize = 80_000;
const MAX_OBSERVATION_BYTES: usize = 120_000;
const MAX_OBSERVATIONS: usize = 50;
const MAX_SAMPLE_POINTS: usize = 800;

#[derive(Debug, Clone, sqlx::FromRow)]
pub struct AttemptRow {
    pub id: i64,
    pub experiment_id: i64,
    pub user_id: i64,
    pub teaching_task_id: Option<i64>,
    pub experiment_version: i64,
    pub config_snapshot_json: String,
    pub status: String,
    pub score: Option<f64>,
    pub score_detail_json: Option<String>,
    pub parameter_values_json: String,
    pub prediction_answers_json: String,
    pub observation_data_json: String,
    pub analysis_answers_json: String,
    pub result_json: String,
    pub started_at: String,
    pub submitted_at: Option<String>,
    pub updated_at: String,
}

const ATTEMPT_SELECT: &str =
    "SELECT id, experiment_id, user_id, teaching_task_id, experiment_version, \
    config_snapshot_json, status, score, score_detail_json, parameter_values_json, \
    prediction_answers_json, observation_data_json, analysis_answers_json, result_json, \
    started_at, submitted_at, updated_at FROM experiment_attempts";

fn parse_obj(raw: &str) -> Map<String, Value> {
    serde_json::from_str::<Value>(raw)
        .ok()
        .and_then(|v| v.as_object().cloned())
        .unwrap_or_default()
}

fn parse_value(raw: &str, default: Value) -> Value {
    serde_json::from_str::<Value>(raw).unwrap_or(default)
}

fn parse_config(raw: &str) -> Value {
    serde_json::from_str::<Value>(raw)
        .ok()
        .filter(|v| v.is_object())
        .unwrap_or_else(|| json!({}))
}

fn json_bytes(value: &Value) -> usize {
    serde_json::to_vec(value)
        .map(|v| v.len())
        .unwrap_or(usize::MAX)
}

fn truthy(value: Option<&Value>) -> bool {
    match value {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64().map(|v| v != 0.0).unwrap_or(false),
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(m)) => !m.is_empty(),
    }
}

fn parse_value_f64(value: &Value) -> Option<f64> {
    match value {
        Value::Number(n) => n.as_f64().filter(|v| v.is_finite()),
        Value::String(s) => s.trim().parse::<f64>().ok().filter(|v| v.is_finite()),
        _ => None,
    }
}

fn geometry_param_error(config: &Value, values: &Value) -> Option<String> {
    let binding = config.get("model_binding").and_then(|v| v.as_object());
    if binding
        .and_then(|b| b.get("geometry_adapter"))
        .and_then(|v| v.as_str())
        != Some("crank_slider")
    {
        return None;
    }
    let params = config
        .get("parameters")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    let values_obj = values.as_object();
    let mut crank: Option<f64> = None;
    let mut rod: Option<f64> = None;
    for item in params {
        let Some(obj) = item.as_object() else {
            continue;
        };
        let binding_key = obj.get("binding").and_then(|v| v.as_str()).unwrap_or("");
        if binding_key != "geometry.crank_length" && binding_key != "geometry.rod_length" {
            continue;
        }
        let key = obj.get("key").and_then(|v| v.as_str()).unwrap_or("");
        let from_values = values_obj.and_then(|m| m.get(key)).and_then(|v| {
            if v.is_null() {
                None
            } else {
                parse_value_f64(v)
            }
        });
        let value = from_values.or_else(|| obj.get("default").and_then(parse_value_f64));
        if binding_key == "geometry.crank_length" {
            crank = value;
        } else {
            rod = value;
        }
    }
    if crank.is_none() || rod.is_none() {
        return Some("曲柄/连杆长度参数无效".to_string());
    }
    crank_slider_geometry_error(crank, rod)
}

async fn teacher_grade_fields(
    pool: &sqlx::SqlitePool,
    attempt_id: i64,
) -> ApiResult<(Option<f64>, String)> {
    let row: Option<(Option<f64>, String)> = sqlx::query_as(
        "SELECT teacher_score, teacher_feedback FROM task_submissions \
         WHERE experiment_attempt_id = ? ORDER BY id DESC LIMIT 1",
    )
    .bind(attempt_id)
    .fetch_optional(pool)
    .await?;
    Ok(match row {
        Some((score, feedback)) => (score, feedback),
        None => (None, String::new()),
    })
}

async fn load_attempt(pool: &sqlx::SqlitePool, attempt_id: i64) -> ApiResult<AttemptRow> {
    let sql = format!("{ATTEMPT_SELECT} WHERE id = ?");
    sqlx::query_as::<_, AttemptRow>(&sql)
        .bind(attempt_id)
        .fetch_optional(pool)
        .await?
        .ok_or_else(|| ApiError::not_found("实验记录不存在"))
}

async fn can_view_attempt(
    pool: &sqlx::SqlitePool,
    attempt: &AttemptRow,
    user: &AuthUser,
) -> ApiResult<bool> {
    if user.is_admin() || attempt.user_id == user.id {
        return Ok(true);
    }
    let exp = load_experiment(pool, attempt.experiment_id).await?;
    if can_manage_experiment(&exp, user) {
        return Ok(true);
    }
    if let Some(task_id) = attempt.teaching_task_id {
        if user.role == "teacher" {
            let row: Option<(i64,)> =
                sqlx::query_as("SELECT offering_id FROM teaching_tasks WHERE id = ?")
                    .bind(task_id)
                    .fetch_optional(pool)
                    .await?;
            if let Some((offering_id,)) = row {
                let (count,): (i64,) = sqlx::query_as(
                    "SELECT COUNT(*) FROM offering_teachers WHERE offering_id = ? AND teacher_id = ? AND is_active = 1",
                )
                .bind(offering_id)
                .bind(user.id)
                .fetch_one(pool)
                .await?;
                if count > 0 {
                    return Ok(true);
                }
            }
        }
    }
    Ok(false)
}

fn require_attempt_owner(attempt: &AttemptRow, user: &AuthUser) -> ApiResult<()> {
    if attempt.user_id != user.id && !user.is_admin() {
        return Err(ApiError::forbidden("只能操作自己的实验记录"));
    }
    Ok(())
}

pub async fn attempt_payload(
    pool: &sqlx::SqlitePool,
    attempt: &AttemptRow,
    viewer: &AuthUser,
) -> ApiResult<Value> {
    let exp = load_experiment(pool, attempt.experiment_id).await?;
    let manager = can_manage_experiment(&exp, viewer);
    let username: Option<(String, String)> =
        sqlx::query_as("SELECT username, email FROM users WHERE id = ?")
            .bind(attempt.user_id)
            .fetch_optional(pool)
            .await?;
    let username = username
        .map(|(name, email)| if name.is_empty() { email } else { name })
        .unwrap_or_default();
    let task_title: String = match attempt.teaching_task_id {
        Some(task_id) => {
            sqlx::query_scalar::<_, String>("SELECT title FROM teaching_tasks WHERE id = ?")
                .bind(task_id)
                .fetch_optional(pool)
                .await?
                .unwrap_or_default()
        }
        None => String::new(),
    };
    let (teacher_score, teacher_feedback) = teacher_grade_fields(pool, attempt.id).await?;
    let kps = experiment_knowledge_points(pool, attempt.experiment_id, manager).await?;
    let parameter_values = parse_value(&attempt.parameter_values_json, json!({}));
    let prediction_answers = parse_value(&attempt.prediction_answers_json, json!({}));
    let observation_data = parse_value(&attempt.observation_data_json, json!({"entries": []}));
    let analysis_answers = parse_value(&attempt.analysis_answers_json, json!({}));
    let result_json = parse_value(&attempt.result_json, json!({}));
    let score_detail = if attempt.status == "submitted" {
        match attempt.score_detail_json.as_deref() {
            Some(raw) if !raw.trim().is_empty() => Some(parse_value(raw, Value::Null)),
            _ => result_json
                .get("auto_grade")
                .cloned()
                .filter(|v| !v.is_null()),
        }
    } else {
        None
    };
    let snapshot = parse_config(&attempt.config_snapshot_json);
    let config_snapshot = if manager {
        snapshot
    } else {
        config_for_student(&snapshot)
    };
    Ok(json!({
        "id": attempt.id,
        "experiment_id": attempt.experiment_id,
        "experiment_title": exp.title,
        "experiment_type": exp.experiment_type,
        "experiment_version": attempt.experiment_version,
        "user_id": attempt.user_id,
        "username": username,
        "teaching_task_id": attempt.teaching_task_id,
        "teaching_task_title": task_title,
        "status": attempt.status,
        "score": attempt.score,
        "teacher_score": teacher_score,
        "teacher_feedback": teacher_feedback,
        "started_at": attempt.started_at,
        "submitted_at": attempt.submitted_at,
        "created_at": attempt.started_at,
        "updated_at": attempt.updated_at,
        "parameter_values": parameter_values,
        "prediction_answers": prediction_answers,
        "observation_data": observation_data,
        "analysis_answers": analysis_answers,
        "result_json": result_json,
        "score_detail": score_detail,
        "config_snapshot": config_snapshot,
        "knowledge_points": kps,
    }))
}

pub async fn latest_attempt_brief(
    pool: &sqlx::SqlitePool,
    user_id: i64,
    experiment_id: i64,
) -> ApiResult<Option<Value>> {
    let sql = format!(
        "{ATTEMPT_SELECT} WHERE user_id = ? AND experiment_id = ? ORDER BY id DESC LIMIT 1"
    );
    let row = sqlx::query_as::<_, AttemptRow>(&sql)
        .bind(user_id)
        .bind(experiment_id)
        .fetch_optional(pool)
        .await?;
    let Some(attempt) = row else {
        return Ok(None);
    };
    let (teacher_score, teacher_feedback) = teacher_grade_fields(pool, attempt.id).await?;
    Ok(Some(json!({
        "id": attempt.id,
        "experiment_id": attempt.experiment_id,
        "experiment_version": attempt.experiment_version,
        "teaching_task_id": attempt.teaching_task_id,
        "status": attempt.status,
        "score": attempt.score,
        "teacher_score": teacher_score,
        "teacher_feedback": teacher_feedback,
        "started_at": attempt.started_at,
        "submitted_at": attempt.submitted_at,
        "updated_at": attempt.updated_at,
    })))
}

// ---------------------------------------------------------------------------
// Teaching task validation
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, sqlx::FromRow)]
struct TaskRow {
    id: i64,
    offering_id: i64,
    task_type: String,
    experiment_id: Option<i64>,
    title: String,
    status: String,
    max_attempts: i64,
    total_points: f64,
    allow_resubmission: bool,
    start_at: Option<String>,
    due_at: Option<String>,
}

async fn load_task(pool: &sqlx::SqlitePool, task_id: i64) -> ApiResult<Option<TaskRow>> {
    Ok(sqlx::query_as::<_, TaskRow>(
        "SELECT id, offering_id, task_type, experiment_id, title, status, max_attempts, total_points, \
         CAST(allow_resubmission AS INTEGER) != 0 AS allow_resubmission, start_at, due_at \
         FROM teaching_tasks WHERE id = ?",
    )
    .bind(task_id)
    .fetch_optional(pool)
    .await?)
}

fn parse_dt(value: &str) -> Option<chrono::DateTime<chrono::Utc>> {
    chrono::DateTime::parse_from_rfc3339(value)
        .ok()
        .map(|d| d.with_timezone(&chrono::Utc))
}

fn now_before(now: &str, target: &str) -> bool {
    match (parse_dt(now), parse_dt(target)) {
        (Some(a), Some(b)) => a < b,
        _ => now < target,
    }
}

fn now_after(now: &str, target: &str) -> bool {
    match (parse_dt(now), parse_dt(target)) {
        (Some(a), Some(b)) => a > b,
        _ => now > target,
    }
}

async fn validate_task_link(
    pool: &sqlx::SqlitePool,
    user: &AuthUser,
    exp: &ExperimentRow,
    teaching_task_id: i64,
    for_submit: bool,
    current_attempt_id: Option<i64>,
) -> ApiResult<TaskRow> {
    let Some(task) = load_task(pool, teaching_task_id).await? else {
        if for_submit {
            return Err(ApiError::unprocessable(
                "关联的教学任务不存在或不是实验任务",
            ));
        }
        return Err(ApiError::not_found("教学任务不存在"));
    };
    if task.task_type != "experiment" {
        if for_submit {
            return Err(ApiError::unprocessable(
                "关联的教学任务不存在或不是实验任务",
            ));
        }
        return Err(ApiError::unprocessable("该教学任务不是虚拟实验任务"));
    }
    if task.experiment_id != Some(exp.id) {
        if for_submit {
            return Err(ApiError::unprocessable("关联的教学任务与本次实验不一致"));
        }
        return Err(ApiError::unprocessable(
            "教学任务关联的实验与当前实验不一致",
        ));
    }
    if task.status == "draft" {
        return Err(ApiError::not_found("教学任务不存在"));
    }
    if task.status != "published" {
        return Err(ApiError::conflict("教学任务未发布或已关闭"));
    }
    let offering_exists: Option<(i64,)> = sqlx::query_as("SELECT id FROM offerings WHERE id = ?")
        .bind(task.offering_id)
        .fetch_optional(pool)
        .await?;
    if offering_exists.is_none() {
        return Err(ApiError::not_found("教学班不存在"));
    }
    let (member_count,): (i64,) = sqlx::query_as(
        "SELECT COUNT(*) FROM offering_members WHERE offering_id = ? AND student_id = ? AND status = 'active'",
    )
    .bind(task.offering_id)
    .bind(user.id)
    .fetch_one(pool)
    .await?;
    if member_count == 0 {
        return Err(ApiError::forbidden("你未加入该教学班"));
    }
    let now = crate::db::now_iso();
    if let Some(start_at) = task.start_at.as_deref() {
        if now_before(&now, start_at) {
            return Err(ApiError::unprocessable("教学任务尚未开始"));
        }
    }
    if let Some(due_at) = task.due_at.as_deref() {
        if now_after(&now, due_at) {
            return Err(ApiError::conflict("教学任务已截止"));
        }
    }
    if task.task_type == "assignment" && !task.allow_resubmission && !for_submit {
        let existing: i64 = sqlx::query_scalar(
            "SELECT COUNT(*) FROM experiment_attempts WHERE user_id = ? AND teaching_task_id = ? AND status = 'submitted'",
        )
        .bind(user.id)
        .bind(task.id)
        .fetch_one(pool)
        .await?;
        if existing >= 1 {
            return Err(ApiError::conflict("该任务不允许重新提交"));
        }
    }
    if task.max_attempts > 0 {
        let count: i64 = if for_submit {
            let attempt_id = current_attempt_id.unwrap_or(-1);
            sqlx::query_scalar(
                "SELECT COUNT(*) FROM experiment_attempts WHERE user_id = ? AND teaching_task_id = ? \
                 AND status = 'submitted' AND id <> ?",
            )
            .bind(user.id)
            .bind(task.id)
            .bind(attempt_id)
            .fetch_one(pool)
            .await?
        } else {
            sqlx::query_scalar(
                "SELECT COUNT(*) FROM experiment_attempts WHERE user_id = ? AND teaching_task_id = ?",
            )
            .bind(user.id)
            .bind(task.id)
            .fetch_one(pool)
            .await?
        };
        if count >= task.max_attempts {
            return Err(ApiError::conflict(format!(
                "已达到该任务允许的实验提交次数（{} 次）",
                task.max_attempts
            )));
        }
    }
    Ok(task)
}

// ---------------------------------------------------------------------------
// Progress validation / persistence
// ---------------------------------------------------------------------------

fn validate_parameter_values(config: &Value, values: &Map<String, Value>) -> ApiResult<()> {
    let value_obj = Value::Object(values.clone());
    if json_bytes(&value_obj) > MAX_FIELD_BYTES {
        return Err(ApiError::unprocessable("参数快照过大"));
    }
    let params = config
        .get("parameters")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    let allowed: HashSet<String> = params
        .iter()
        .filter_map(|p| p.get("key").and_then(|v| v.as_str()).map(|s| s.to_string()))
        .collect();
    if !allowed.is_empty() {
        let mut unknown: Vec<String> = values
            .keys()
            .filter(|k| !allowed.contains(*k))
            .cloned()
            .collect();
        unknown.sort();
        if !unknown.is_empty() {
            return Err(ApiError::unprocessable(format!(
                "参数快照包含未定义参数：{}",
                unknown.join(", ")
            )));
        }
    }
    for item in &params {
        let Some(obj) = item.as_object() else {
            continue;
        };
        let key = obj.get("key").and_then(|v| v.as_str()).unwrap_or("");
        let Some(raw) = values.get(key) else {
            continue;
        };
        if raw.is_null() {
            continue;
        }
        let Some(number) = parse_value_f64(raw) else {
            return Err(ApiError::unprocessable(format!("参数 {key} 必须是数字")));
        };
        if !number.is_finite() {
            return Err(ApiError::unprocessable(format!(
                "参数 {key} 必须是有限数字"
            )));
        }
        let min = obj
            .get("min")
            .and_then(|v| v.as_f64())
            .unwrap_or(f64::NEG_INFINITY);
        let max = obj
            .get("max")
            .and_then(|v| v.as_f64())
            .unwrap_or(f64::INFINITY);
        if number < min - 1e-9 || number > max + 1e-9 {
            return Err(ApiError::unprocessable(format!(
                "参数 {} 超出允许范围",
                obj.get("label")
                    .and_then(|v| v.as_str())
                    .filter(|s| !s.is_empty())
                    .unwrap_or(key)
            )));
        }
    }
    if let Some(message) = geometry_param_error(config, &value_obj) {
        return Err(ApiError::unprocessable(message));
    }
    Ok(())
}

fn check_result_limits(result: &Map<String, Value>) -> ApiResult<()> {
    let value = Value::Object(result.clone());
    if json_bytes(&value) > MAX_RESULT_BYTES {
        return Err(ApiError::unprocessable(
            "实验结果数据过大（单条记录上限约 400 KB）",
        ));
    }
    for key in ["curve", "curves", "samples", "sampling"] {
        if let Some(block) = result.get(key) {
            if let Some(obj) = block.as_object() {
                let points = obj.get("points").or_else(|| obj.get("data"));
                if let Some(arr) = points.and_then(|v| v.as_array()) {
                    if arr.len() > MAX_SAMPLE_POINTS {
                        return Err(ApiError::unprocessable(format!(
                            "采样点数量不能超过 {MAX_SAMPLE_POINTS}"
                        )));
                    }
                }
            } else if let Some(arr) = block.as_array() {
                if arr.len() > MAX_SAMPLE_POINTS {
                    return Err(ApiError::unprocessable(format!(
                        "采样点数量不能超过 {MAX_SAMPLE_POINTS}"
                    )));
                }
            }
        }
    }
    if truthy(result.get("frames")) || truthy(result.get("video")) {
        return Err(ApiError::unprocessable(
            "不保存逐帧画面/视频，只保存参数快照与采样结果",
        ));
    }
    Ok(())
}

fn apply_progress(attempt: &mut AttemptRow, payload: &Map<String, Value>) -> ApiResult<()> {
    if attempt.status != "in_progress" {
        return Err(ApiError::conflict("实验记录已提交，不能继续修改"));
    }
    let config = parse_config(&attempt.config_snapshot_json);
    if let Some(value) = payload.get("parameter_values") {
        let Some(obj) = value.as_object() else {
            return Err(ApiError::unprocessable("parameter_values 必须是 JSON 对象"));
        };
        validate_parameter_values(&config, obj)?;
        attempt.parameter_values_json = value.to_string();
    }
    if let Some(value) = payload.get("prediction_answers") {
        let Some(obj) = value.as_object() else {
            return Err(ApiError::unprocessable(
                "prediction_answers 必须是 JSON 对象",
            ));
        };
        if json_bytes(value) > MAX_FIELD_BYTES {
            return Err(ApiError::unprocessable("预测答案过大"));
        }
        let _ = obj;
        attempt.prediction_answers_json = value.to_string();
    }
    if let Some(value) = payload.get("observation_data") {
        let Some(obj) = value.as_object() else {
            return Err(ApiError::unprocessable("observation_data 必须是 JSON 对象"));
        };
        if json_bytes(value) > MAX_OBSERVATION_BYTES {
            return Err(ApiError::unprocessable("观察记录过大"));
        }
        if let Some(entries) = obj.get("entries").and_then(|v| v.as_array()) {
            if entries.len() > MAX_OBSERVATIONS {
                return Err(ApiError::unprocessable(format!(
                    "观察记录不能超过 {MAX_OBSERVATIONS} 条"
                )));
            }
        }
        attempt.observation_data_json = value.to_string();
    }
    if let Some(value) = payload.get("analysis_answers") {
        let Some(_obj) = value.as_object() else {
            return Err(ApiError::unprocessable("analysis_answers 必须是 JSON 对象"));
        };
        if json_bytes(value) > MAX_FIELD_BYTES {
            return Err(ApiError::unprocessable("分析答案过大"));
        }
        attempt.analysis_answers_json = value.to_string();
    }
    if let Some(value) = payload.get("result_json") {
        let Some(obj) = value.as_object() else {
            return Err(ApiError::unprocessable("result_json 必须是 JSON 对象"));
        };
        check_result_limits(obj)?;
        attempt.result_json = value.to_string();
    }
    attempt.updated_at = crate::db::now_iso();
    Ok(())
}

async fn persist_progress(pool: &sqlx::SqlitePool, attempt: &AttemptRow) -> ApiResult<()> {
    sqlx::query(
        "UPDATE experiment_attempts SET parameter_values_json = ?, prediction_answers_json = ?, \
         observation_data_json = ?, analysis_answers_json = ?, result_json = ?, updated_at = ? WHERE id = ?",
    )
    .bind(&attempt.parameter_values_json)
    .bind(&attempt.prediction_answers_json)
    .bind(&attempt.observation_data_json)
    .bind(&attempt.analysis_answers_json)
    .bind(&attempt.result_json)
    .bind(&attempt.updated_at)
    .bind(attempt.id)
    .execute(pool)
    .await?;
    Ok(())
}

// ---------------------------------------------------------------------------
// Handlers
// ---------------------------------------------------------------------------

pub async fn create_attempt(
    State(state): State<AppState>,
    user: AuthUser,
    Path(experiment_id): Path<i64>,
    ApiJson(payload): ApiJson<Value>,
) -> ApiResult<Json<Value>> {
    let exp = load_experiment(&state.db, experiment_id).await?;
    let manager = can_manage_experiment(&exp, &user);
    if exp.status != "published" && !manager {
        return Err(ApiError::not_found("实验不存在或未发布"));
    }
    if !manager && !experiment_consumable(&state.db, &exp, &user).await? {
        return Err(ApiError::not_found("实验不存在或未发布"));
    }
    let config = parse_config(&exp.config_json);
    if let Some(message) = geometry_param_error(&config, &json!({})) {
        return Err(ApiError::unprocessable(message));
    }
    let teaching_task_id = match payload.as_object().and_then(|o| o.get("teaching_task_id")) {
        None | Some(Value::Null) => None,
        Some(Value::Number(n)) => Some(
            n.as_i64()
                .filter(|v| *v >= 1)
                .ok_or_else(|| ApiError::unprocessable("teaching_task_id 无效"))?,
        ),
        Some(_) => return Err(ApiError::unprocessable("teaching_task_id 无效")),
    };
    if let Some(task_id) = teaching_task_id {
        validate_task_link(&state.db, &user, &exp, task_id, false, None).await?;
    }
    let now = crate::db::now_iso();
    let res = sqlx::query(
        "INSERT INTO experiment_attempts(experiment_id, user_id, teaching_task_id, experiment_version, \
         config_snapshot_json, status, parameter_values_json, prediction_answers_json, observation_data_json, \
         analysis_answers_json, result_json, started_at, updated_at) \
         VALUES (?, ?, ?, ?, ?, 'in_progress', '{}', '{}', '{\"entries\":[]}', '{}', '{}', ?, ?)",
    )
    .bind(exp.id)
    .bind(user.id)
    .bind(teaching_task_id)
    .bind(exp.config_version)
    .bind(&exp.config_json)
    .bind(&now)
    .bind(&now)
    .execute(&state.db)
    .await?;
    let attempt = load_attempt(&state.db, res.last_insert_rowid()).await?;
    Ok(Json(attempt_payload(&state.db, &attempt, &user).await?))
}

pub async fn get_attempt(
    State(state): State<AppState>,
    user: AuthUser,
    Path(attempt_id): Path<i64>,
) -> ApiResult<Json<Value>> {
    let attempt = load_attempt(&state.db, attempt_id).await?;
    if !can_view_attempt(&state.db, &attempt, &user).await? {
        return Err(ApiError::forbidden("无权查看该实验记录"));
    }
    Ok(Json(attempt_payload(&state.db, &attempt, &user).await?))
}

pub async fn save_progress(
    State(state): State<AppState>,
    user: AuthUser,
    Path(attempt_id): Path<i64>,
    ApiJson(payload): ApiJson<Value>,
) -> ApiResult<Json<Value>> {
    let mut attempt = load_attempt(&state.db, attempt_id).await?;
    require_attempt_owner(&attempt, &user)?;
    let obj = payload
        .as_object()
        .ok_or_else(|| ApiError::unprocessable("请求体必须是 JSON 对象"))?;
    apply_progress(&mut attempt, obj)?;
    persist_progress(&state.db, &attempt).await?;
    let updated = load_attempt(&state.db, attempt_id).await?;
    Ok(Json(attempt_payload(&state.db, &updated, &user).await?))
}

pub async fn add_observation(
    State(state): State<AppState>,
    user: AuthUser,
    Path(attempt_id): Path<i64>,
    ApiJson(payload): ApiJson<Value>,
) -> ApiResult<Json<Value>> {
    let mut attempt = load_attempt(&state.db, attempt_id).await?;
    require_attempt_owner(&attempt, &user)?;
    if attempt.status != "in_progress" {
        return Err(ApiError::conflict("实验记录已提交，不能继续添加观察"));
    }
    let obj = payload
        .as_object()
        .ok_or_else(|| ApiError::unprocessable("请求体必须是 JSON 对象"))?;
    let mut observation = parse_obj(&attempt.observation_data_json);
    let mut entries = observation
        .get("entries")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    if entries.len() >= MAX_OBSERVATIONS {
        return Err(ApiError::unprocessable(format!(
            "观察记录不能超过 {MAX_OBSERVATIONS} 条"
        )));
    }
    let parameter_values = match obj.get("parameter_values") {
        None | Some(Value::Null) => json!({}),
        Some(v) if v.is_object() => v.clone(),
        Some(_) => return Err(ApiError::unprocessable("parameter_values 必须是 JSON 对象")),
    };
    let outputs = match obj.get("outputs") {
        None | Some(Value::Null) => json!({}),
        Some(v) if v.is_object() => v.clone(),
        Some(_) => return Err(ApiError::unprocessable("outputs 必须是 JSON 对象")),
    };
    let label = obj
        .get("label")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .chars()
        .take(120)
        .collect::<String>();
    let note = obj
        .get("note")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .chars()
        .take(1000)
        .collect::<String>();
    let entry = json!({
        "index": entries.len() + 1,
        "label": label,
        "note": note,
        "parameter_values": parameter_values,
        "outputs": outputs,
        "angle": obj.get("angle").cloned().unwrap_or(Value::Null),
        "sim_time": obj.get("sim_time").cloned().unwrap_or(Value::Null),
        "created_at": crate::db::now_iso(),
    });
    entries.push(entry);
    observation.insert("entries".into(), Value::Array(entries));
    let obs_value = Value::Object(observation);
    if json_bytes(&obs_value) > MAX_OBSERVATION_BYTES {
        return Err(ApiError::unprocessable("观察记录过大"));
    }
    attempt.observation_data_json = obs_value.to_string();
    attempt.updated_at = crate::db::now_iso();
    persist_progress(&state.db, &attempt).await?;
    let updated = load_attempt(&state.db, attempt_id).await?;
    Ok(Json(attempt_payload(&state.db, &updated, &user).await?))
}

pub async fn submit_attempt(
    State(state): State<AppState>,
    user: AuthUser,
    Path(attempt_id): Path<i64>,
    ApiJson(payload): ApiJson<Value>,
) -> ApiResult<Json<Value>> {
    let mut attempt = load_attempt(&state.db, attempt_id).await?;
    require_attempt_owner(&attempt, &user)?;
    if attempt.status == "submitted" {
        return Err(ApiError::conflict("实验记录已提交，请新建一次实验记录"));
    }
    let exp = load_experiment(&state.db, attempt.experiment_id).await?;
    let task = match attempt.teaching_task_id {
        Some(task_id) => {
            Some(validate_task_link(&state.db, &user, &exp, task_id, true, Some(attempt.id)).await?)
        }
        None => None,
    };
    let obj = payload
        .as_object()
        .ok_or_else(|| ApiError::unprocessable("请求体必须是 JSON 对象"))?;
    apply_progress(&mut attempt, obj)?;
    let config = parse_config(&attempt.config_snapshot_json);
    let parameter_values = parse_value(&attempt.parameter_values_json, json!({}));
    if let Some(message) = geometry_param_error(&config, &parameter_values) {
        return Err(ApiError::unprocessable(message));
    }
    let prediction_answers = parse_value(&attempt.prediction_answers_json, json!({}));
    let analysis_answers = parse_value(&attempt.analysis_answers_json, json!({}));
    let grade = auto_grade(&config, &prediction_answers, &analysis_answers);
    attempt.score = grade.get("score").and_then(|v| v.as_f64());
    attempt.score_detail_json = Some(grade.to_string());
    let mut result_obj = parse_obj(&attempt.result_json);
    result_obj.insert("auto_grade".into(), grade.clone());
    attempt.result_json = Value::Object(result_obj).to_string();
    let now = crate::db::now_iso();
    attempt.status = "submitted".into();
    attempt.submitted_at = Some(now.clone());
    attempt.updated_at = now.clone();

    let mut tx = state.db.begin().await?;
    sqlx::query(
        "UPDATE experiment_attempts SET parameter_values_json = ?, prediction_answers_json = ?, \
         observation_data_json = ?, analysis_answers_json = ?, result_json = ?, status = 'submitted', \
         score = ?, score_detail_json = ?, submitted_at = ?, updated_at = ? WHERE id = ?",
    )
    .bind(&attempt.parameter_values_json)
    .bind(&attempt.prediction_answers_json)
    .bind(&attempt.observation_data_json)
    .bind(&attempt.analysis_answers_json)
    .bind(&attempt.result_json)
    .bind(attempt.score)
    .bind(&attempt.score_detail_json)
    .bind(&attempt.submitted_at)
    .bind(&attempt.updated_at)
    .bind(attempt.id)
    .execute(&mut *tx)
    .await?;

    if let Some(task) = &task {
        // Experiment auto-grade is 0-100; task submission stores the score on the
        // task's own total_points scale.
        let scaled_score = attempt
            .score
            .map(|score| ((score / 100.0 * task.total_points) * 100.0).round() / 100.0);
        let goal = config
            .get("guide")
            .and_then(|v| v.get("goal"))
            .and_then(|v| v.as_str())
            .unwrap_or("");
        let score_text = match attempt.score {
            Some(score) => format!("{score} 分（百分制，客观题自动比对）"),
            None => "—".to_string(),
        };
        let content_text = format!(
            "【虚拟实验提交】{} / v{}\n实验目标：{}\n自动评分：{}\n参数快照与采样结果见实验记录。",
            attempt.experiment_id, attempt.experiment_version, goal, score_text
        );
        let answer_json = json!({
            "experiment_attempt_id": attempt.id,
            "experiment_id": attempt.experiment_id,
            "experiment_version": attempt.experiment_version,
            "auto_score": attempt.score,
            "auto_grade": grade,
        })
        .to_string();

        let existing_by_attempt: Option<(i64, String)> = sqlx::query_as(
            "SELECT id, status FROM task_submissions WHERE experiment_attempt_id = ? ORDER BY id DESC LIMIT 1",
        )
        .bind(attempt.id)
        .fetch_optional(&mut *tx)
        .await?;
        let (submission_id, submission_no, submission_status) = if let Some((id, status)) =
            existing_by_attempt
        {
            let next_status = if status == "graded" {
                "graded"
            } else {
                "submitted"
            };
            sqlx::query(
                "UPDATE task_submissions SET status = ?, score = ?, max_score = ?, answer_json = ?, \
                 content_text = ?, submitted_at = COALESCE(submitted_at, ?), updated_at = ? WHERE id = ?",
            )
            .bind(next_status)
            .bind(scaled_score)
            .bind(task.total_points)
            .bind(&answer_json)
            .bind(&content_text)
            .bind(&now)
            .bind(&now)
            .bind(id)
            .execute(&mut *tx)
            .await?;
            let attempt_no: i64 =
                sqlx::query_scalar("SELECT attempt_no FROM task_submissions WHERE id = ?")
                    .bind(id)
                    .fetch_one(&mut *tx)
                    .await?;
            (id, attempt_no, next_status.to_string())
        } else {
            let pending: Option<(i64, i64, String)> = sqlx::query_as(
                "SELECT id, attempt_no, status FROM task_submissions \
                 WHERE task_id = ? AND student_id = ? AND experiment_attempt_id IS NULL AND status = 'in_progress' \
                 ORDER BY id DESC LIMIT 1",
            )
            .bind(task.id)
            .bind(attempt.user_id)
            .fetch_optional(&mut *tx)
            .await?;
            if let Some((id, attempt_no, status)) = pending {
                let next_status = if status == "graded" {
                    "graded"
                } else {
                    "submitted"
                };
                sqlx::query(
                    "UPDATE task_submissions SET experiment_attempt_id = ?, status = ?, score = ?, max_score = ?, \
                     answer_json = ?, content_text = ?, submitted_at = COALESCE(submitted_at, ?), updated_at = ? WHERE id = ?",
                )
                .bind(attempt.id)
                .bind(next_status)
                .bind(scaled_score)
                .bind(task.total_points)
                .bind(&answer_json)
                .bind(&content_text)
                .bind(&now)
                .bind(&now)
                .bind(id)
                .execute(&mut *tx)
                .await?;
                (id, attempt_no, next_status.to_string())
            } else {
                let attempt_no: i64 = sqlx::query_scalar(
                    "SELECT COALESCE(MAX(attempt_no), 0) + 1 FROM task_submissions WHERE task_id = ? AND student_id = ?",
                )
                .bind(task.id)
                .bind(attempt.user_id)
                .fetch_one(&mut *tx)
                .await?;
                let res = sqlx::query(
                    "INSERT INTO task_submissions(task_id, student_id, status, attempt_no, content_text, answer_json, \
                     started_at, submitted_at, score, max_score, teacher_score, teacher_feedback, experiment_attempt_id, \
                     created_at, updated_at) \
                     VALUES (?, ?, 'submitted', ?, ?, ?, ?, ?, ?, ?, NULL, '', ?, ?, ?)",
                )
                .bind(task.id)
                .bind(attempt.user_id)
                .bind(attempt_no)
                .bind(&content_text)
                .bind(&answer_json)
                .bind(&attempt.started_at)
                .bind(&now)
                .bind(scaled_score)
                .bind(task.total_points)
                .bind(attempt.id)
                .bind(&now)
                .bind(&now)
                .execute(&mut *tx)
                .await?;
                (res.last_insert_rowid(), attempt_no, "submitted".to_string())
            }
        };
        let _ = submission_status;
        let mut result_obj = parse_obj(&attempt.result_json);
        result_obj.insert("task_submission_id".into(), json!(submission_id));
        result_obj.insert("task_submission_no".into(), json!(submission_no));
        let result_str = Value::Object(result_obj).to_string();
        sqlx::query("UPDATE experiment_attempts SET result_json = ? WHERE id = ?")
            .bind(&result_str)
            .bind(attempt.id)
            .execute(&mut *tx)
            .await?;
    }
    tx.commit().await?;
    let updated = load_attempt(&state.db, attempt_id).await?;
    Ok(Json(attempt_payload(&state.db, &updated, &user).await?))
}

pub async fn get_result(
    State(state): State<AppState>,
    user: AuthUser,
    Path(attempt_id): Path<i64>,
) -> ApiResult<Json<Value>> {
    let attempt = load_attempt(&state.db, attempt_id).await?;
    if !can_view_attempt(&state.db, &attempt, &user).await? {
        return Err(ApiError::forbidden("无权查看该实验记录"));
    }
    let payload = attempt_payload(&state.db, &attempt, &user).await?;
    Ok(Json(json!({
        "attempt_id": payload.get("id").cloned().unwrap_or(Value::Null),
        "status": payload.get("status").cloned().unwrap_or(Value::Null),
        "score": payload.get("score").cloned().unwrap_or(Value::Null),
        "teacher_score": payload.get("teacher_score").cloned().unwrap_or(Value::Null),
        "teacher_feedback": payload.get("teacher_feedback").cloned().unwrap_or(Value::Null),
        "score_detail": payload.get("score_detail").cloned().unwrap_or(Value::Null),
        "result_json": payload.get("result_json").cloned().unwrap_or(json!({})),
        "prediction_answers": payload.get("prediction_answers").cloned().unwrap_or(json!({})),
        "analysis_answers": payload.get("analysis_answers").cloned().unwrap_or(json!({})),
        "observation_data": payload.get("observation_data").cloned().unwrap_or(json!({"entries":[]})),
        "parameter_values": payload.get("parameter_values").cloned().unwrap_or(json!({})),
        "experiment_version": payload.get("experiment_version").cloned().unwrap_or(Value::Null),
        "config_snapshot": payload.get("config_snapshot").cloned().unwrap_or(json!({})),
    })))
}

#[derive(Deserialize)]
pub struct MyAttemptsQuery {
    status: Option<String>,
    experiment_id: Option<i64>,
}

pub async fn my_attempts(
    State(state): State<AppState>,
    user: AuthUser,
    Query(params): Query<MyAttemptsQuery>,
) -> ApiResult<Json<Value>> {
    if let Some(status) = params.status.as_deref() {
        if !matches!(status, "in_progress" | "submitted") {
            return Err(ApiError::unprocessable("状态参数无效"));
        }
    }
    let sql = format!(
        "{ATTEMPT_SELECT} WHERE user_id = ? AND (? IS NULL OR status = ?) AND (? IS NULL OR experiment_id = ?) ORDER BY id DESC"
    );
    let rows = sqlx::query_as::<_, AttemptRow>(&sql)
        .bind(user.id)
        .bind(params.status.clone())
        .bind(params.status.clone())
        .bind(params.experiment_id)
        .bind(params.experiment_id)
        .fetch_all(&state.db)
        .await?;
    let mut attempts = Vec::new();
    for row in rows {
        let mut payload = attempt_payload(&state.db, &row, &user).await?;
        let result_json = payload.get("result_json").cloned().unwrap_or(json!({}));
        let auto_score = result_json
            .get("auto_grade")
            .and_then(|v| v.get("score"))
            .cloned()
            .filter(|v| !v.is_null())
            .or_else(|| {
                payload
                    .get("score_detail")
                    .and_then(|v| v.get("score"))
                    .cloned()
                    .filter(|v| !v.is_null())
            })
            .unwrap_or(Value::Null);
        payload["result_summary"] = json!({
            "auto_score": auto_score,
            "has_curve": truthy(result_json.get("curve")),
            "task_submission_id": result_json.get("task_submission_id").cloned().unwrap_or(Value::Null),
        });
        attempts.push(payload);
    }
    Ok(Json(json!({"count": attempts.len(), "attempts": attempts})))
}

pub async fn list_experiment_attempts(
    State(state): State<AppState>,
    user: AuthUser,
    Path(experiment_id): Path<i64>,
) -> ApiResult<Json<Value>> {
    let exp = load_experiment(&state.db, experiment_id).await?;
    if !can_manage_experiment(&exp, &user) {
        return Err(ApiError::forbidden(
            "只有实验创建者或管理员可以查看全部记录",
        ));
    }
    let sql = format!("{ATTEMPT_SELECT} WHERE experiment_id = ? ORDER BY id DESC");
    let rows = sqlx::query_as::<_, AttemptRow>(&sql)
        .bind(experiment_id)
        .fetch_all(&state.db)
        .await?;
    let mut attempts = Vec::new();
    for row in rows {
        attempts.push(attempt_payload(&state.db, &row, &user).await?);
    }
    Ok(Json(json!({"count": attempts.len(), "attempts": attempts})))
}

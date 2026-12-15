use std::collections::{HashMap, HashSet};

use axum::extract::{Path, Query, State};
use axum::routing::{get, post};
use axum::{Json, Router};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sqlx::{QueryBuilder, Sqlite};

use crate::app::AppState;
use crate::auth::tokens::AuthUser;
use crate::error::{ApiError, ApiJson, ApiResult};
use crate::infra::llm::ChatMessage;
use crate::teaching::offerings::{get_offering_or_404, require_offering_teacher};
use crate::teaching::tasks::{
    get_task_or_404, task_question_rows, QuizQuestionRow, TaskRow,
};
use crate::teaching::{
    effective_final_score, is_future, is_past, lock_transaction_for_write, map_grading_status,
    now_iso,
};

pub fn router() -> Router<AppState> {
    Router::new()
        .route(
            "/teaching/tasks/{task_id}/submissions",
            get(list_task_submissions),
        )
        .route(
            "/offerings/{offering_id}/submissions",
            get(list_offering_submissions),
        )
        .route("/teaching/submissions/{submission_id}", get(get_submission))
        .route(
            "/teaching/submissions/{submission_id}/ai-suggest",
            post(ai_suggest_submission),
        )
        .route(
            "/teaching/submissions/{submission_id}/grade",
            post(grade_submission),
        )
        .route(
            "/my/tasks/{task_id}/submissions",
            get(list_my_task_submissions).post(submit_my_task),
        )
}

#[derive(Debug, Clone, sqlx::FromRow)]
pub struct SubmissionRow {
    pub id: i64,
    pub task_id: i64,
    pub student_id: i64,
    pub status: String,
    pub attempt_no: i64,
    pub content_text: String,
    pub answer_json: String,
    pub started_at: String,
    pub submitted_at: Option<String>,
    pub score: Option<f64>,
    pub max_score: Option<f64>,
    pub teacher_score: Option<f64>,
    pub teacher_feedback: String,
    pub graded_by: Option<i64>,
    pub graded_at: Option<String>,
    pub ai_suggest_json: Option<String>,
    pub experiment_attempt_id: Option<i64>,
    pub created_at: String,
    pub updated_at: String,
}

pub async fn fetch_submission_row(
    pool: &sqlx::SqlitePool,
    submission_id: i64,
) -> ApiResult<SubmissionRow> {
    sqlx::query_as::<_, SubmissionRow>(
        "SELECT id, task_id, student_id, status, attempt_no, content_text, answer_json, started_at, \
         submitted_at, score, max_score, teacher_score, teacher_feedback, graded_by, graded_at, \
         ai_suggest_json, experiment_attempt_id, created_at, updated_at \
         FROM task_submissions WHERE id = ?",
    )
    .bind(submission_id)
    .fetch_optional(pool)
    .await?
    .ok_or_else(|| ApiError::not_found("提交记录不存在"))
}

#[derive(Debug, Clone, Serialize)]
pub struct StudentBrief {
    pub id: Option<i64>,
    pub username: String,
    pub email: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct AttachmentView {
    pub media_uuid: String,
    pub filename: String,
    pub mime: String,
    pub size: i64,
    pub url: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct SubmissionTaskBrief {
    pub id: Option<i64>,
    pub title: String,
    pub task_type: String,
    pub total_points: f64,
    pub rubric_json: Vec<Value>,
    pub description: String,
    pub offering_id: Option<i64>,
    pub offering_name: String,
    pub course_uuid: String,
    pub course_name: String,
    pub allow_resubmission: bool,
    pub max_attempts: i64,
}

#[derive(Debug, Clone, Serialize)]
pub struct AttemptView {
    pub id: i64,
    pub score: f64,
    pub total: f64,
    pub correct: i64,
    pub degraded: bool,
    pub created_at: Option<String>,
    pub details: Vec<Value>,
}

#[derive(Debug, Clone, Serialize)]
pub struct SubmissionResponse {
    pub id: i64,
    pub task_id: i64,
    pub offering_id: Option<i64>,
    pub student_id: i64,
    pub student: StudentBrief,
    pub submission_no: i64,
    pub answer_text: String,
    pub attachment_refs: Vec<String>,
    pub attachments: Vec<AttachmentView>,
    pub submitted_at: Option<String>,
    pub grading_status: String,
    pub ai_score_ratio: Option<f64>,
    pub ai_feedback: String,
    pub ai_suggestion: Option<Value>,
    pub teacher_score_ratio: Option<f64>,
    pub teacher_feedback: String,
    pub teacher_grade: Option<Value>,
    pub score: Option<f64>,
    pub max_score: f64,
    pub final_score: Option<f64>,
    pub rubric_result_json: Value,
    pub graded_by: Option<i64>,
    pub graded_by_name: String,
    pub graded_at: Option<String>,
    pub quiz_attempt_id: Option<i64>,
    pub created_at: String,
    pub task: SubmissionTaskBrief,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub attempt: Option<AttemptView>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub experiment_attempt: Option<Value>,
}

fn round4(value: f64) -> f64 {
    (value * 10000.0).round() / 10000.0
}

fn round2(value: f64) -> f64 {
    (value * 100.0).round() / 100.0
}

fn parse_rubric_json(raw: &str) -> Vec<Value> {
    serde_json::from_str::<Value>(raw)
        .ok()
        .and_then(|v| v.as_array().cloned())
        .unwrap_or_default()
}

fn parse_json_or_empty(raw: Option<&str>) -> Value {
    raw.and_then(|text| serde_json::from_str::<Value>(text).ok())
        .unwrap_or_else(|| json!({}))
}

pub async fn build_submission_payload(
    pool: &sqlx::SqlitePool,
    row: &SubmissionRow,
) -> ApiResult<SubmissionResponse> {
    let task = get_task_or_404(pool, row.task_id).await?;
    let offering = get_offering_or_404(pool, task.offering_id).await?;
    let course: Option<(String, String)> =
        sqlx::query_as("SELECT course_uuid, name FROM courses WHERE id = ?")
            .bind(offering.course_id)
            .fetch_optional(pool)
            .await?;
    let (course_uuid, course_name) = course.unwrap_or_default();
    let student: Option<(String, String)> =
        sqlx::query_as("SELECT username, email FROM users WHERE id = ?")
            .bind(row.student_id)
            .fetch_optional(pool)
            .await?;
    let (student_username, student_email) = student.unwrap_or_default();
    let graded_by_name = if let Some(grader_id) = row.graded_by {
        let row: Option<(String, String)> =
            sqlx::query_as("SELECT username, email FROM users WHERE id = ?")
                .bind(grader_id)
                .fetch_optional(pool)
                .await?;
        row.map(|(username, email)| {
            if username.trim().is_empty() {
                email
            } else {
                username
            }
        })
        .unwrap_or_default()
    } else {
        String::new()
    };
    let attachment_rows: Vec<(String, String, String, i64)> = sqlx::query_as(
        "SELECT m.media_uuid, m.filename, m.mime, m.size FROM submission_attachments sa \
         JOIN media_files m ON m.id = sa.media_id WHERE sa.submission_id = ? ORDER BY m.id ASC",
    )
    .bind(row.id)
    .fetch_all(pool)
    .await?;
    let mut attachment_refs = Vec::new();
    let mut attachments = Vec::new();
    for (media_uuid, filename, mime, size) in attachment_rows {
        attachment_refs.push(media_uuid.clone());
        attachments.push(AttachmentView {
            url: format!("/api/media/{media_uuid}"),
            media_uuid,
            filename,
            mime,
            size,
        });
    }
    let ai_json = parse_json_or_empty(row.ai_suggest_json.as_deref());
    let ai_suggestion = ai_json.get("ai").cloned().or_else(|| {
        if ai_json.get("score_ratio").is_some() || ai_json.get("feedback").is_some() {
            Some(ai_json.clone())
        } else {
            None
        }
    });
    let teacher_grade = ai_json.get("teacher").cloned();
    let ai_score_ratio = ai_suggestion
        .as_ref()
        .and_then(|v| v.get("score_ratio"))
        .and_then(|v| v.as_f64());
    let ai_feedback = ai_suggestion
        .as_ref()
        .and_then(|v| v.get("feedback"))
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let max_score = row.max_score.unwrap_or(task.total_points);
    let teacher_score_ratio = row.teacher_score.map(|score| {
        if max_score > 0.0 {
            round4(score / max_score)
        } else {
            0.0
        }
    });
    let final_score = if row.status == "graded" {
        effective_final_score(&row.status, row.score, row.teacher_score)
    } else {
        None
    };
    let description = if task.description.trim().is_empty() {
        task.assignment_instructions.clone()
    } else {
        task.description.clone()
    };
    let mut attempt: Option<AttemptView> = None;
    if task.task_type == "quiz" {
        let answer_json = parse_json_or_empty(Some(&row.answer_json));
        if let Some(details) = answer_json.get("details").and_then(|v| v.as_array()) {
            let score_ratio = answer_json
                .get("score_ratio")
                .and_then(|v| v.as_f64())
                .or_else(|| row.score.map(|s| s / task.total_points.max(f64::EPSILON)))
                .unwrap_or(0.0);
            let correct = answer_json
                .get("correct")
                .and_then(|v| v.as_i64())
                .unwrap_or_else(|| {
                    details
                        .iter()
                        .filter(|d| d.get("correct").and_then(|v| v.as_bool()) == Some(true))
                        .count() as i64
                });
            let total = answer_json
                .get("total")
                .and_then(|v| v.as_i64())
                .unwrap_or(details.len() as i64) as f64;
            attempt = Some(AttemptView {
                id: row.id,
                score: score_ratio,
                total,
                correct,
                degraded: false,
                created_at: row
                    .submitted_at
                    .clone()
                    .or_else(|| Some(row.created_at.clone())),
                details: details.clone(),
            });
        }
    }
    let mut experiment_attempt: Option<Value> = None;
    if let Some(attempt_id) = row.experiment_attempt_id {
        #[derive(sqlx::FromRow)]
        struct ExperimentAttemptRow {
            id: i64,
            experiment_id: i64,
            user_id: i64,
            teaching_task_id: Option<i64>,
            experiment_version: i64,
            config_snapshot_json: String,
            status: String,
            score: Option<f64>,
            score_detail_json: Option<String>,
            parameter_values_json: String,
            prediction_answers_json: String,
            observation_data_json: String,
            analysis_answers_json: String,
            result_json: String,
            started_at: String,
            submitted_at: Option<String>,
            updated_at: String,
        }
        let exp_row: Option<ExperimentAttemptRow> = sqlx::query_as(
            "SELECT ea.id, ea.experiment_id, ea.user_id, ea.teaching_task_id, ea.experiment_version, \
             ea.config_snapshot_json, ea.status, ea.score, ea.score_detail_json, ea.parameter_values_json, \
             ea.prediction_answers_json, ea.observation_data_json, ea.analysis_answers_json, ea.result_json, \
             ea.started_at, ea.submitted_at, ea.updated_at \
             FROM experiment_attempts ea WHERE ea.id = ?",
        )
        .bind(attempt_id)
        .fetch_optional(pool)
        .await?;
        if let Some(exp) = exp_row {
            let id = exp.id;
            let experiment_id = exp.experiment_id;
            let user_id = exp.user_id;
            let teaching_task_id = exp.teaching_task_id;
            let experiment_version = exp.experiment_version;
            let config_snapshot_json = exp.config_snapshot_json;
            let status = exp.status;
            let score = exp.score;
            let score_detail_json = exp.score_detail_json;
            let parameter_values_json = exp.parameter_values_json;
            let prediction_answers_json = exp.prediction_answers_json;
            let observation_data_json = exp.observation_data_json;
            let analysis_answers_json = exp.analysis_answers_json;
            let result_json = exp.result_json;
            let started_at = exp.started_at;
            let submitted_at = exp.submitted_at;
            let updated_at = exp.updated_at;
            let exp_title: Option<(String,)> =
                sqlx::query_as("SELECT title FROM experiments WHERE id = ?")
                    .bind(experiment_id)
                    .fetch_optional(pool)
                    .await?;
            let experiment_title = exp_title.map(|(t,)| t).unwrap_or_default();
            experiment_attempt = Some(json!({
                "id": id,
                "experiment_id": experiment_id,
                "experiment_title": experiment_title,
                "user_id": user_id,
                "teaching_task_id": teaching_task_id,
                "experiment_version": experiment_version,
                "config_snapshot": serde_json::from_str::<Value>(&config_snapshot_json).unwrap_or(Value::Null),
                "status": status,
                "score": score,
                "score_detail": score_detail_json.as_deref().and_then(|s| serde_json::from_str::<Value>(s).ok()),
                "parameter_values": serde_json::from_str::<Value>(&parameter_values_json).unwrap_or_else(|_| json!({})),
                "prediction_answers": serde_json::from_str::<Value>(&prediction_answers_json).unwrap_or_else(|_| json!({})),
                "observation_data": serde_json::from_str::<Value>(&observation_data_json).unwrap_or_else(|_| json!({})),
                "analysis_answers": serde_json::from_str::<Value>(&analysis_answers_json).unwrap_or_else(|_| json!({})),
                "result": serde_json::from_str::<Value>(&result_json).unwrap_or_else(|_| json!({})),
                "started_at": started_at,
                "submitted_at": submitted_at,
                "updated_at": updated_at,
                "teacher_score": row.teacher_score,
                "teacher_feedback": row.teacher_feedback,
            }));
        }
    }
    Ok(SubmissionResponse {
        id: row.id,
        task_id: row.task_id,
        offering_id: Some(task.offering_id),
        student_id: row.student_id,
        student: StudentBrief {
            id: Some(row.student_id),
            username: student_username,
            email: student_email,
        },
        submission_no: row.attempt_no,
        answer_text: row.content_text.clone(),
        attachment_refs,
        attachments,
        submitted_at: row.submitted_at.clone(),
        grading_status: map_grading_status(&row.status),
        ai_score_ratio,
        ai_feedback,
        ai_suggestion,
        teacher_score_ratio,
        teacher_feedback: row.teacher_feedback.clone(),
        teacher_grade,
        score: row.score,
        max_score,
        final_score,
        rubric_result_json: ai_json,
        graded_by: row.graded_by,
        graded_by_name,
        graded_at: row.graded_at.clone(),
        quiz_attempt_id: None,
        created_at: row.created_at.clone(),
        task: SubmissionTaskBrief {
            id: Some(task.id),
            title: task.title.clone(),
            task_type: task.task_type.clone(),
            total_points: task.total_points,
            rubric_json: parse_rubric_json(&task.rubric_json),
            description,
            offering_id: Some(task.offering_id),
            offering_name: offering.name.clone(),
            course_uuid,
            course_name,
            allow_resubmission: task.allow_resubmission,
            max_attempts: task.max_attempts,
        },
        attempt,
        experiment_attempt,
    })
}

// ---------------------------------------------------------------------------
// Teacher submission list / detail / AI suggestion / grade
// ---------------------------------------------------------------------------

#[derive(Debug, Deserialize)]
struct SubmissionQuery {
    task_id: Option<i64>,
    student_id: Option<i64>,
    grading_status: Option<String>,
    task_type: Option<String>,
}

fn validate_grading_filter(value: Option<&str>) -> ApiResult<Option<String>> {
    match value {
        None => Ok(None),
        Some(v) if v.trim().is_empty() => Ok(None),
        Some(v) if matches!(v.trim(), "pending" | "graded" | "ai_suggested") => {
            Ok(Some(v.trim().to_string()))
        }
        Some(_) => Err(ApiError::unprocessable("批改状态筛选无效")),
    }
}

fn matches_grading_filter(row: &SubmissionRow, filter: Option<&str>) -> bool {
    match filter {
        None => true,
        Some("pending") => row.status != "graded",
        Some("graded") => row.status == "graded",
        Some("ai_suggested") => row.status != "graded" && row.ai_suggest_json.is_some(),
        Some(_) => false,
    }
}

async fn fetch_submissions_for_tasks(
    pool: &sqlx::SqlitePool,
    task_ids: &[i64],
    student_id: Option<i64>,
) -> ApiResult<Vec<SubmissionRow>> {
    if task_ids.is_empty() {
        return Ok(Vec::new());
    }
    let mut qb = QueryBuilder::<Sqlite>::new(
        "SELECT id, task_id, student_id, status, attempt_no, content_text, answer_json, started_at, \
         submitted_at, score, max_score, teacher_score, teacher_feedback, graded_by, graded_at, \
         ai_suggest_json, experiment_attempt_id, created_at, updated_at \
         FROM task_submissions WHERE status IN ('submitted', 'graded') AND task_id IN (",
    );
    {
        let mut sep = qb.separated(", ");
        for id in task_ids {
            sep.push_bind(*id);
        }
    }
    qb.push(")");
    if let Some(sid) = student_id {
        qb.push(" AND student_id = ");
        qb.push_bind(sid);
    }
    qb.push(" ORDER BY COALESCE(submitted_at, updated_at) DESC, id DESC");
    let rows: Vec<SubmissionRow> = qb.build_query_as().fetch_all(pool).await?;
    Ok(rows)
}

async fn list_task_submissions(
    State(state): State<AppState>,
    user: AuthUser,
    Path(task_id): Path<i64>,
    Query(params): Query<SubmissionQuery>,
) -> ApiResult<Json<serde_json::Value>> {
    let task = get_task_or_404(&state.db, task_id).await?;
    let _ = get_offering_or_404(&state.db, task.offering_id).await?;
    require_offering_teacher(&state.db, &user, task.offering_id).await?;
    let grading = validate_grading_filter(params.grading_status.as_deref())?;
    let rows = fetch_submissions_for_tasks(&state.db, &[task.id], params.student_id).await?;
    let mut submissions = Vec::new();
    for row in rows
        .iter()
        .filter(|r| matches_grading_filter(r, grading.as_deref()))
    {
        submissions.push(build_submission_payload(&state.db, row).await?);
    }
    Ok(Json(
        json!({"count": submissions.len(), "submissions": submissions}),
    ))
}

async fn list_offering_submissions(
    State(state): State<AppState>,
    user: AuthUser,
    Path(offering_id): Path<i64>,
    Query(params): Query<SubmissionQuery>,
) -> ApiResult<Json<serde_json::Value>> {
    let _ = get_offering_or_404(&state.db, offering_id).await?;
    require_offering_teacher(&state.db, &user, offering_id).await?;
    let grading = validate_grading_filter(params.grading_status.as_deref())?;
    let type_filter: Option<HashSet<String>> = if let Some(raw) = params.task_type.as_deref() {
        let text = raw.trim();
        if text.is_empty() {
            None
        } else {
            let mut set = HashSet::new();
            for part in text.split(',') {
                let value = part.trim();
                if value.is_empty() {
                    continue;
                }
                if !matches!(value, "chapter" | "quiz" | "assignment" | "experiment") {
                    return Err(ApiError::unprocessable("任务类型筛选无效"));
                }
                set.insert(value.to_string());
            }
            if set.is_empty() {
                None
            } else {
                Some(set)
            }
        }
    } else {
        None
    };
    let tasks: Vec<(i64, String)> = sqlx::query_as(
        "SELECT id, task_type FROM teaching_tasks WHERE offering_id = ? AND (? IS NULL OR id = ?)",
    )
    .bind(offering_id)
    .bind(params.task_id)
    .bind(params.task_id)
    .fetch_all(&state.db)
    .await?;
    let task_ids: Vec<i64> = tasks
        .into_iter()
        .filter(|(_, task_type)| {
            type_filter
                .as_ref()
                .map(|set| set.contains(task_type))
                .unwrap_or(true)
        })
        .map(|(id, _)| id)
        .collect();
    let rows = fetch_submissions_for_tasks(&state.db, &task_ids, params.student_id).await?;
    let mut submissions = Vec::new();
    for row in rows
        .iter()
        .filter(|r| matches_grading_filter(r, grading.as_deref()))
    {
        submissions.push(build_submission_payload(&state.db, row).await?);
    }
    Ok(Json(
        json!({"count": submissions.len(), "submissions": submissions}),
    ))
}

async fn get_submission(
    State(state): State<AppState>,
    user: AuthUser,
    Path(submission_id): Path<i64>,
) -> ApiResult<Json<SubmissionResponse>> {
    let row = fetch_submission_row(&state.db, submission_id).await?;
    let task = get_task_or_404(&state.db, row.task_id).await?;
    let _ = get_offering_or_404(&state.db, task.offering_id).await?;
    require_offering_teacher(&state.db, &user, task.offering_id).await?;
    Ok(Json(build_submission_payload(&state.db, &row).await?))
}

async fn ai_suggest_submission(
    State(state): State<AppState>,
    user: AuthUser,
    Path(submission_id): Path<i64>,
) -> ApiResult<Json<SubmissionResponse>> {
    let row = fetch_submission_row(&state.db, submission_id).await?;
    let task = get_task_or_404(&state.db, row.task_id).await?;
    let _ = get_offering_or_404(&state.db, task.offering_id).await?;
    require_offering_teacher(&state.db, &user, task.offering_id).await?;
    if task.task_type != "assignment" {
        return Err(ApiError::unprocessable("只有工程作业可以生成 AI 评分建议"));
    }
    let now = now_iso();
    let mut suggestion: Option<Value> = None;
    let messages = vec![
        ChatMessage {
            role: "system".to_string(),
            content: "你是一名严谨、公正的机械类专业教学评价助手。只输出 JSON：{\"score_ratio\": 0~1, \"matched_points\": [], \"missing_points\": [], \"feedback\": \"\"}。分数只作为建议，不替代教师最终成绩。".to_string(),
        },
        ChatMessage {
            role: "user".to_string(),
            content: format!(
                "【任务标题】{}\n【任务说明】{}\n【学生提交】{}",
                task.title,
                if task.assignment_instructions.trim().is_empty() { &task.description } else { &task.assignment_instructions },
                if row.content_text.trim().is_empty() { "（学生仅提交了附件，请教师人工复核）" } else { &row.content_text }
            ),
        },
    ];
    if let Ok(response) = state.llm.complete(&state.db, &messages, Some(800)).await {
        let text = response.content;
        if let (Some(start), Some(end)) = (text.find('{'), text.rfind('}')) {
            if start < end {
                if let Ok(parsed) = serde_json::from_str::<Value>(&text[start..=end]) {
                    if let Some(ratio) = parsed.get("score_ratio").and_then(|v| v.as_f64()) {
                        if ratio.is_finite() && (0.0..=1.0).contains(&ratio) {
                            let matched: Vec<String> = parsed
                                .get("matched_points")
                                .and_then(|v| v.as_array())
                                .map(|arr| {
                                    arr.iter()
                                        .filter_map(|v| v.as_str().map(|s| s.to_string()))
                                        .collect()
                                })
                                .unwrap_or_default();
                            let missing: Vec<String> = parsed
                                .get("missing_points")
                                .and_then(|v| v.as_array())
                                .map(|arr| {
                                    arr.iter()
                                        .filter_map(|v| v.as_str().map(|s| s.to_string()))
                                        .collect()
                                })
                                .unwrap_or_default();
                            let feedback = parsed
                                .get("feedback")
                                .and_then(|v| v.as_str())
                                .unwrap_or("")
                                .to_string();
                            let ratio = round4(ratio);
                            suggestion = Some(json!({
                                "score_ratio": ratio,
                                "suggested_score": round2(ratio * task.total_points),
                                "matched_points": matched,
                                "missing_points": missing,
                                "feedback": feedback,
                                "criteria": [],
                                "degraded": false,
                                "generated_at": now,
                            }));
                        }
                    }
                }
            }
        }
    }
    let suggestion = suggestion.unwrap_or_else(|| {
        json!({
            "score_ratio": null,
            "suggested_score": null,
            "matched_points": [],
            "missing_points": [],
            "feedback": "AI 评分建议暂不可用，请教师根据评分要点人工批改。",
            "criteria": [],
            "degraded": true,
            "generated_at": now,
        })
    });
    let mut stored = parse_json_or_empty(row.ai_suggest_json.as_deref());
    if !stored.is_object() {
        stored = json!({});
    }
    if let Some(obj) = stored.as_object_mut() {
        obj.insert("ai".to_string(), suggestion);
    }
    sqlx::query("UPDATE task_submissions SET ai_suggest_json = ?, updated_at = ? WHERE id = ?")
        .bind(stored.to_string())
        .bind(&now)
        .bind(row.id)
        .execute(&state.db)
        .await?;
    let updated = fetch_submission_row(&state.db, row.id).await?;
    Ok(Json(build_submission_payload(&state.db, &updated).await?))
}

#[derive(Debug, Deserialize)]
struct RubricResultInput {
    name: Option<String>,
    score_ratio: Option<f64>,
    score: Option<f64>,
    comment: Option<String>,
}

#[derive(Debug, Deserialize)]
struct GradeRequest {
    teacher_score_ratio: Option<f64>,
    teacher_score: Option<f64>,
    teacher_feedback: Option<String>,
    rubric_results: Option<Vec<RubricResultInput>>,
}

async fn grade_submission(
    State(state): State<AppState>,
    user: AuthUser,
    Path(submission_id): Path<i64>,
    ApiJson(payload): ApiJson<GradeRequest>,
) -> ApiResult<Json<SubmissionResponse>> {
    let row = fetch_submission_row(&state.db, submission_id).await?;
    let task = get_task_or_404(&state.db, row.task_id).await?;
    let _ = get_offering_or_404(&state.db, task.offering_id).await?;
    require_offering_teacher(&state.db, &user, task.offering_id).await?;
    if row.status != "submitted" {
        return Err(ApiError::conflict("只有已提交待批改的记录可以确认成绩"));
    }
    let (ratio, points) = if let Some(ratio) = payload.teacher_score_ratio {
        if !ratio.is_finite() || !(0.0..=1.0).contains(&ratio) {
            return Err(ApiError::unprocessable("教师评分比例必须在 0~1 之间"));
        }
        let ratio = round4(ratio);
        (ratio, round2(ratio * task.total_points))
    } else if let Some(score) = payload.teacher_score {
        if !score.is_finite() || !(0.0..=task.total_points).contains(&score) {
            return Err(ApiError::unprocessable(format!(
                "教师评分必须在 0~{} 之间",
                task.total_points
            )));
        }
        let score = round2(score);
        (round4(score / task.total_points.max(f64::EPSILON)), score)
    } else {
        return Err(ApiError::unprocessable("请提供教师评分"));
    };
    let feedback = payload.teacher_feedback.unwrap_or_default();
    if feedback.chars().count() > 5000 {
        return Err(ApiError::unprocessable("教师反馈不能超过 5000 字"));
    }
    let mut criteria: Vec<Value> = Vec::new();
    if let Some(results) = payload.rubric_results {
        for entry in results {
            let Some(name) = entry
                .name
                .map(|n| n.trim().to_string())
                .filter(|n| !n.is_empty())
            else {
                continue;
            };
            let mut item_ratio = match (entry.score_ratio, entry.score) {
                (Some(v), _) => v,
                (None, Some(v)) => v,
                (None, None) => 0.0,
            };
            if !item_ratio.is_finite() {
                item_ratio = 0.0;
            }
            if item_ratio > 1.0 && item_ratio <= 100.0 {
                item_ratio /= 100.0;
            }
            item_ratio = item_ratio.clamp(0.0, 1.0);
            criteria.push(json!({
                "name": name,
                "score_ratio": round4(item_ratio),
                "comment": entry.comment.unwrap_or_default().trim().to_string(),
            }));
        }
    }
    let now = now_iso();
    let grader_name = if user.username.trim().is_empty() {
        user.email.clone()
    } else {
        user.username.clone()
    };
    let teacher_value = json!({
        "score_ratio": ratio,
        "final_score": points,
        "feedback": feedback,
        "criteria": criteria,
        "graded_by": user.id,
        "graded_by_name": grader_name,
        "graded_at": now,
    });
    let mut stored = parse_json_or_empty(row.ai_suggest_json.as_deref());
    if !stored.is_object() {
        stored = json!({});
    }
    if let Some(obj) = stored.as_object_mut() {
        obj.insert("teacher".to_string(), teacher_value);
    }
    let result = sqlx::query(
        "UPDATE task_submissions SET teacher_score = ?, teacher_feedback = ?, status = 'graded', \
         graded_by = ?, graded_at = ?, ai_suggest_json = ?, updated_at = ? WHERE id = ? AND status = 'submitted'",
    )
    .bind(points)
    .bind(&feedback)
    .bind(user.id)
    .bind(&now)
    .bind(stored.to_string())
    .bind(&now)
    .bind(submission_id)
    .execute(&state.db)
    .await?;
    if result.rows_affected() == 0 {
        return Err(ApiError::conflict("提交状态已变化，请刷新后重试"));
    }
    let updated = fetch_submission_row(&state.db, submission_id).await?;
    Ok(Json(build_submission_payload(&state.db, &updated).await?))
}

// ---------------------------------------------------------------------------
// Student submissions
// ---------------------------------------------------------------------------

async fn list_my_task_submissions(
    State(state): State<AppState>,
    user: AuthUser,
    Path(task_id): Path<i64>,
) -> ApiResult<Json<serde_json::Value>> {
    if user.role != "student" {
        return Err(ApiError::forbidden("只有学生可以查看自己的提交记录"));
    }
    let task = get_task_or_404(&state.db, task_id).await?;
    let offering = get_offering_or_404(&state.db, task.offering_id).await?;
    let member =
        crate::teaching::is_active_offering_member(&state.db, offering.id, user.id).await?;
    if !member {
        return Err(ApiError::forbidden("你未加入该教学班"));
    }
    if !matches!(task.status.as_str(), "published" | "closed") {
        return Err(ApiError::not_found("教学任务不存在"));
    }
    let rows: Vec<SubmissionRow> = sqlx::query_as(
        "SELECT id, task_id, student_id, status, attempt_no, content_text, answer_json, started_at, \
         submitted_at, score, max_score, teacher_score, teacher_feedback, graded_by, graded_at, \
         ai_suggest_json, experiment_attempt_id, created_at, updated_at \
         FROM task_submissions WHERE task_id = ? AND student_id = ? AND status IN ('submitted', 'graded') \
         ORDER BY attempt_no DESC, id DESC",
    )
    .bind(task.id)
    .bind(user.id)
    .fetch_all(&state.db)
    .await?;
    let mut submissions = Vec::new();
    for row in &rows {
        submissions.push(build_submission_payload(&state.db, row).await?);
    }
    Ok(Json(
        json!({"count": submissions.len(), "submissions": submissions}),
    ))
}

#[derive(Debug, Deserialize)]
struct SubmitRequest {
    answer_text: Option<String>,
    content_text: Option<String>,
    attachment_refs: Option<Vec<String>>,
    attachment_uuids: Option<Vec<String>>,
    answers: Option<Value>,
    answer_json: Option<Value>,
    experiment_attempt_id: Option<i64>,
}

async fn submit_my_task(
    State(state): State<AppState>,
    user: AuthUser,
    Path(task_id): Path<i64>,
    ApiJson(payload): ApiJson<SubmitRequest>,
) -> ApiResult<Json<SubmissionResponse>> {
    if user.role != "student" {
        return Err(ApiError::forbidden("只有学生可以提交教学任务"));
    }
    let task = get_task_or_404(&state.db, task_id).await?;
    let offering = get_offering_or_404(&state.db, task.offering_id).await?;
    let member =
        crate::teaching::is_active_offering_member(&state.db, offering.id, user.id).await?;
    if !member {
        return Err(ApiError::forbidden("你未加入该教学班"));
    }
    if matches!(task.status.as_str(), "draft" | "archived") {
        return Err(ApiError::not_found("教学任务不存在"));
    }
    if task.status == "closed" {
        return Err(ApiError::conflict("教学任务已关闭"));
    }
    if task.status != "published" {
        return Err(ApiError::conflict("教学任务未发布或已关闭"));
    }
    if let Some(start_at) = task.start_at.as_deref() {
        if is_future(start_at) {
            return Err(ApiError::unprocessable("教学任务尚未开始"));
        }
    }
    if let Some(due_at) = task.due_at.as_deref() {
        if is_past(due_at) {
            return Err(ApiError::conflict("教学任务已截止"));
        }
    }
    match task.task_type.as_str() {
        "assignment" => submit_assignment(&state, &user, &task, payload).await,
        "quiz" => submit_quiz(&state, &user, &task, payload).await,
        "experiment" => submit_experiment(&state, &user, &task, payload).await,
        "chapter" => Err(ApiError::unprocessable("章节学习任务请使用完成接口")),
        _ => Err(ApiError::unprocessable("任务类型无效")),
    }
}

async fn submit_assignment(
    state: &AppState,
    user: &AuthUser,
    task: &TaskRow,
    payload: SubmitRequest,
) -> ApiResult<Json<SubmissionResponse>> {
    let text = payload
        .content_text
        .or(payload.answer_text)
        .unwrap_or_default()
        .trim()
        .to_string();
    if text.chars().count() > 20000 {
        return Err(ApiError::unprocessable("文字答案不能超过 20000 字"));
    }
    let raw_refs = payload
        .attachment_uuids
        .or(payload.attachment_refs)
        .unwrap_or_default();
    if raw_refs.len() > 10 {
        return Err(ApiError::unprocessable("附件数量不能超过 10 个"));
    }
    let mut refs: Vec<String> = Vec::new();
    for raw in raw_refs {
        let value = raw.trim().to_string();
        if value.is_empty() {
            return Err(ApiError::unprocessable("附件标识无效"));
        }
        if !refs.contains(&value) {
            refs.push(value);
        }
    }
    if text.is_empty() && refs.is_empty() {
        return Err(ApiError::unprocessable("请填写文字答案或上传附件"));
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
    let attempts = rows
        .iter()
        .filter(|(_, status, _)| status != "in_progress")
        .count() as i64;
    if task.max_attempts > 0 && attempts >= task.max_attempts {
        return Err(ApiError::conflict("已达到该任务允许的最大作答次数"));
    }
    if task.task_type == "assignment" && !task.allow_resubmission && attempts >= 1 {
        return Err(ApiError::conflict("该任务不允许重新提交"));
    }
    let in_progress_id = rows
        .iter()
        .find(|(_, status, _)| status == "in_progress")
        .map(|(id, _, _)| *id);
    // Validate attachment ownership/references inside the transaction before any write.
    let media_ids = crate::files::references::validate_attachments_for_student(
        &mut tx,
        user.id,
        &refs,
        in_progress_id,
    )
    .await?;
    let submission_id = if let Some(id) = in_progress_id {
        sqlx::query(
            "UPDATE task_submissions SET status = 'submitted', content_text = ?, answer_json = '{}', \
             submitted_at = ?, score = NULL, max_score = ?, updated_at = ? WHERE id = ?",
        )
        .bind(&text)
        .bind(&now)
        .bind(task.total_points)
        .bind(&now)
        .bind(id)
        .execute(&mut *tx)
        .await?;
        id
    } else {
        let next_no = rows.iter().map(|(_, _, no)| *no).max().unwrap_or(0) + 1;
        let res = sqlx::query(
            "INSERT INTO task_submissions(task_id, student_id, status, attempt_no, content_text, answer_json, \
             started_at, submitted_at, max_score, created_at, updated_at) \
             VALUES (?, ?, 'submitted', ?, ?, '{}', ?, ?, ?, ?, ?)",
        )
        .bind(task.id)
        .bind(user.id)
        .bind(next_no)
        .bind(&text)
        .bind(&now)
        .bind(&now)
        .bind(task.total_points)
        .bind(&now)
        .bind(&now)
        .execute(&mut *tx)
        .await?;
        res.last_insert_rowid()
    };
    sqlx::query("DELETE FROM submission_attachments WHERE submission_id = ?")
        .bind(submission_id)
        .execute(&mut *tx)
        .await?;
    for media_id in media_ids {
        sqlx::query(
            "INSERT OR IGNORE INTO submission_attachments(submission_id, media_id) VALUES (?, ?)",
        )
        .bind(submission_id)
        .bind(media_id)
        .execute(&mut *tx)
        .await?;
    }
    tx.commit().await?;
    let row = fetch_submission_row(&state.db, submission_id).await?;
    Ok(Json(build_submission_payload(&state.db, &row).await?))
}

// ---------------------------------------------------------------------------
// Deterministic objective quiz grading (no keyword fallback for subjective)
// ---------------------------------------------------------------------------

fn normalize_answer_text(value: &str) -> String {
    value
        .trim()
        .to_lowercase()
        .chars()
        .filter(|c| {
            !c.is_whitespace()
                && !matches!(
                    c,
                    '，' | '。'
                        | ','
                        | '.'
                        | ';'
                        | '；'
                        | ':'
                        | '：'
                        | '、'
                        | '"'
                        | '\''
                        | '“'
                        | '”'
                        | '‘'
                        | '’'
                        | '('
                        | ')'
                        | '（'
                        | '）'
                        | '['
                        | ']'
                        | '【'
                        | '】'
                )
        })
        .collect()
}

fn option_key(value: &str, options: &[String]) -> String {
    let raw = normalize_answer_text(value);
    if raw.is_empty() {
        return raw;
    }
    let chars: Vec<char> = raw.chars().collect();
    if chars.len() == 1 && chars[0].is_ascii_alphabetic() && !options.is_empty() {
        let idx = (chars[0] as u8 - b'a') as usize;
        if idx < options.len() {
            return normalize_answer_text(&options[idx]);
        }
    }
    raw
}

fn is_true_word(value: &str) -> Option<bool> {
    match value {
        "true" | "t" | "对" | "正确" | "是" | "yes" | "y" | "1" => Some(true),
        "false" | "f" | "错" | "错误" | "否" | "no" | "n" | "0" => Some(false),
        _ => None,
    }
}

fn grade_objective_question(
    row: &QuizQuestionRow,
    options: &[String],
    given: &str,
) -> (bool, String) {
    let expected = row.answer.as_str();
    match row.question_type.as_str() {
        "true_false" => {
            let given_norm = normalize_answer_text(given);
            let truth_norm = normalize_answer_text(expected);
            let Some(given_bool) = is_true_word(&given_norm) else {
                return (false, format!("答案「{given}」不是有效判断值"));
            };
            let truth_bool = is_true_word(&truth_norm).unwrap_or(false);
            if given_bool == truth_bool {
                (true, "判断正确".to_string())
            } else {
                (false, format!("正确答案是「{expected}」"))
            }
        }
        "multi_choice" => {
            let split = |text: &str| -> HashSet<String> {
                text.split(|c: char| {
                    c == ',' || c == '，' || c == '、' || c == ';' || c == '；' || c.is_whitespace()
                })
                .filter(|part| !part.trim().is_empty())
                .map(|part| option_key(part, options))
                .filter(|v| !v.is_empty())
                .collect()
            };
            let given_set = split(given);
            let truth_set = split(expected);
            if !given_set.is_empty() && given_set == truth_set {
                (true, "选择正确".to_string())
            } else {
                (false, format!("正确答案是「{expected}」"))
            }
        }
        _ => {
            let given_key = option_key(given, options);
            let truth_key = option_key(expected, options);
            if !given_key.is_empty() && given_key == truth_key {
                (true, "选择正确".to_string())
            } else {
                (false, format!("正确答案是「{expected}」"))
            }
        }
    }
}

fn answer_value_to_string(value: &Value) -> String {
    match value {
        Value::Null => String::new(),
        Value::String(s) => s.clone(),
        Value::Bool(b) => b.to_string(),
        Value::Number(n) => n.to_string(),
        Value::Array(arr) => arr
            .iter()
            .map(answer_value_to_string)
            .filter(|s| !s.trim().is_empty())
            .collect::<Vec<_>>()
            .join(","),
        Value::Object(obj) => obj
            .get("answer")
            .map(answer_value_to_string)
            .unwrap_or_else(|| value.to_string()),
    }
}

fn collect_quiz_answers(value: &Value, map: &mut HashMap<i64, String>) -> ApiResult<()> {
    match value {
        Value::Array(items) => {
            for item in items {
                let Some(obj) = item.as_object() else {
                    return Err(ApiError::unprocessable("答案条目格式不正确"));
                };
                let id_value = obj.get("quiz_item_id").cloned().unwrap_or(Value::Null);
                let id = match id_value {
                    Value::Number(n) => n
                        .as_i64()
                        .ok_or_else(|| ApiError::unprocessable("题目 id 无效"))?,
                    Value::String(s) => s
                        .trim()
                        .parse::<i64>()
                        .map_err(|_| ApiError::unprocessable("题目 id 无效"))?,
                    _ => return Err(ApiError::unprocessable("题目 id 无效")),
                };
                if map.contains_key(&id) {
                    return Err(ApiError::unprocessable("同一题不能在一次提交里重复作答"));
                }
                let answer = obj
                    .get("answer")
                    .map(answer_value_to_string)
                    .unwrap_or_default();
                map.insert(id, answer);
            }
        }
        Value::Object(obj) => {
            if let Some(inner) = obj.get("answers") {
                return collect_quiz_answers(inner, map);
            }
            for (key, value) in obj {
                let id = key
                    .trim()
                    .parse::<i64>()
                    .map_err(|_| ApiError::unprocessable("答案格式不正确"))?;
                if map.contains_key(&id) {
                    return Err(ApiError::unprocessable("同一题不能在一次提交里重复作答"));
                }
                map.insert(id, answer_value_to_string(value));
            }
        }
        _ => return Err(ApiError::unprocessable("答案格式不正确")),
    }
    Ok(())
}

async fn submit_quiz(
    state: &AppState,
    user: &AuthUser,
    task: &TaskRow,
    payload: SubmitRequest,
) -> ApiResult<Json<SubmissionResponse>> {
    let answer_source = payload
        .answers
        .or(payload.answer_json)
        .ok_or_else(|| ApiError::unprocessable("请提供作答答案"))?;
    let mut given: HashMap<i64, String> = HashMap::new();
    collect_quiz_answers(&answer_source, &mut given)?;
    let qrows = task_question_rows(&state.db, task.id).await?;
    if qrows.is_empty() {
        return Err(ApiError::unprocessable("测验任务没有题目"));
    }
    let task_item_ids: HashSet<i64> = qrows.iter().map(|r| r.quiz_item_id).collect();
    for id in given.keys() {
        if !task_item_ids.contains(id) {
            return Err(ApiError::unprocessable(format!(
                "题目 {id} 不属于该教学任务"
            )));
        }
    }
    let total_questions = qrows.len() as f64;
    let mut objective_correct = 0i64;
    let mut has_subjective = false;
    let mut details: Vec<Value> = Vec::new();
    let mut earned_points = 0.0f64;
    let mut total_question_points = 0.0f64;
    for row in &qrows {
        let options = crate::teaching::tasks::parse_options(&row.options_json);
        let answer = given.get(&row.quiz_item_id).cloned().unwrap_or_default();
        let question_points = if row.points.is_finite() && row.points > 0.0 {
            row.points
        } else {
            1.0
        };
        total_question_points += question_points;
        if row.question_type == "short_answer" {
            has_subjective = true;
            details.push(json!({
                "quiz_item_id": row.quiz_item_id,
                "kp_id": row.kp_id,
                "question_type": row.question_type,
                "stem": row.stem,
                "answer": answer,
                "correct": Value::Null,
                "points": question_points,
                "score": 0.0,
                "score_ratio": 0.0,
                "explanation": row.explanation,
                "feedback": "简答题由教师评阅",
                "pending_review": true,
            }));
        } else {
            let (correct, feedback) = grade_objective_question(row, &options, &answer);
            if correct {
                objective_correct += 1;
                earned_points += question_points;
            }
            let ratio = if correct {
                question_points / question_points
            } else {
                0.0
            };
            details.push(json!({
                "quiz_item_id": row.quiz_item_id,
                "kp_id": row.kp_id,
                "question_type": row.question_type,
                "stem": row.stem,
                "answer": answer,
                "correct": correct,
                "points": question_points,
                "score": if correct { question_points } else { 0.0 },
                "score_ratio": ratio,
                "explanation": row.explanation,
                "feedback": feedback,
                "pending_review": false,
            }));
        }
    }
    let _ = total_questions;
    // Score = earned question points scaled to the task's total points; with default
    // points (1 per question) this equals correct/total * total_points.
    let score_ratio = if total_question_points > 0.0 {
        earned_points / total_question_points
    } else {
        0.0
    };
    let score = round2(score_ratio * task.total_points);
    let score_ratio = round4(score_ratio);
    let answer_json = json!({
        "source": "auto_quiz",
        "score_ratio": score_ratio,
        "score": score,
        "max_score": task.total_points,
        "correct": objective_correct,
        "total": qrows.len(),
        "earned_points": round2(earned_points),
        "total_question_points": round2(total_question_points),
        "subjective_pending": has_subjective,
        "details": details,
    });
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
    let attempts = rows
        .iter()
        .filter(|(_, status, _)| status != "in_progress")
        .count() as i64;
    if task.max_attempts > 0 && attempts >= task.max_attempts {
        return Err(ApiError::conflict("已达到该任务允许的最大作答次数"));
    }
    if task.task_type == "assignment" && !task.allow_resubmission && attempts >= 1 {
        return Err(ApiError::conflict("该任务不允许重新提交"));
    }
    let in_progress_id = rows
        .iter()
        .find(|(_, status, _)| status == "in_progress")
        .map(|(id, _, _)| *id);
    let status = if has_subjective {
        "submitted"
    } else {
        "graded"
    };
    let graded_at = if has_subjective {
        None
    } else {
        Some(now.clone())
    };
    let submission_id = if let Some(id) = in_progress_id {
        sqlx::query(
            "UPDATE task_submissions SET status = ?, content_text = '', answer_json = ?, submitted_at = ?, \
             score = ?, max_score = ?, graded_at = ?, updated_at = ? WHERE id = ?",
        )
        .bind(status)
        .bind(answer_json.to_string())
        .bind(&now)
        .bind(score)
        .bind(task.total_points)
        .bind(&graded_at)
        .bind(&now)
        .bind(id)
        .execute(&mut *tx)
        .await?;
        id
    } else {
        let next_no = rows.iter().map(|(_, _, no)| *no).max().unwrap_or(0) + 1;
        let res = sqlx::query(
            "INSERT INTO task_submissions(task_id, student_id, status, attempt_no, content_text, answer_json, \
             started_at, submitted_at, score, max_score, graded_at, created_at, updated_at) \
             VALUES (?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?)",
        )
        .bind(task.id)
        .bind(user.id)
        .bind(status)
        .bind(next_no)
        .bind(answer_json.to_string())
        .bind(&now)
        .bind(&now)
        .bind(score)
        .bind(task.total_points)
        .bind(&graded_at)
        .bind(&now)
        .bind(&now)
        .execute(&mut *tx)
        .await?;
        res.last_insert_rowid()
    };
    tx.commit().await?;
    let row = fetch_submission_row(&state.db, submission_id).await?;
    Ok(Json(build_submission_payload(&state.db, &row).await?))
}

async fn submit_experiment(
    state: &AppState,
    user: &AuthUser,
    task: &TaskRow,
    payload: SubmitRequest,
) -> ApiResult<Json<SubmissionResponse>> {
    let Some(attempt_id) = payload.experiment_attempt_id else {
        return Err(ApiError::unprocessable(
            "实验任务必须提供 experiment_attempt_id",
        ));
    };
    let now = now_iso();
    let mut tx = state.db.begin().await?;
    lock_transaction_for_write(&mut tx, user.id).await?;
    let attempt: Option<(i64, i64, i64, String, Option<f64>, Option<String>)> = sqlx::query_as(
        "SELECT id, experiment_id, user_id, status, score, submitted_at FROM experiment_attempts WHERE id = ?",
    )
    .bind(attempt_id)
    .fetch_optional(&mut *tx)
    .await?;
    let Some((_, experiment_id, owner_id, attempt_status, attempt_score, attempt_submitted_at)) =
        attempt
    else {
        return Err(ApiError::not_found("实验记录不存在"));
    };
    if owner_id != user.id {
        return Err(ApiError::forbidden("无权使用该实验记录"));
    }
    if task.experiment_id != Some(experiment_id) {
        return Err(ApiError::unprocessable("实验记录与教学任务不匹配"));
    }
    if attempt_status != "submitted" {
        return Err(ApiError::conflict("实验尚未提交，不能提交教学任务"));
    }
    let linked: Option<(i64,)> =
        sqlx::query_as("SELECT id FROM task_submissions WHERE experiment_attempt_id = ? LIMIT 1")
            .bind(attempt_id)
            .fetch_optional(&mut *tx)
            .await?;
    if linked.is_some() {
        return Err(ApiError::conflict("该实验记录已提交"));
    }
    let rows: Vec<(i64, String, i64)> = sqlx::query_as(
        "SELECT id, status, attempt_no FROM task_submissions WHERE task_id = ? AND student_id = ? ORDER BY attempt_no ASC, id ASC",
    )
    .bind(task.id)
    .bind(user.id)
    .fetch_all(&mut *tx)
    .await?;
    let attempts = rows
        .iter()
        .filter(|(_, status, _)| status != "in_progress")
        .count() as i64;
    if task.max_attempts > 0 && attempts >= task.max_attempts {
        return Err(ApiError::conflict("已达到该任务允许的最大作答次数"));
    }
    if task.task_type == "assignment" && !task.allow_resubmission && attempts >= 1 {
        return Err(ApiError::conflict("该任务不允许重新提交"));
    }
    let in_progress_id = rows
        .iter()
        .find(|(_, status, _)| status == "in_progress")
        .map(|(id, _, _)| *id);
    let submitted_at = attempt_submitted_at.unwrap_or_else(|| now.clone());
    let submission_id = if let Some(id) = in_progress_id {
        sqlx::query(
            "UPDATE task_submissions SET status = 'submitted', content_text = '', answer_json = '{}', \
             experiment_attempt_id = ?, score = ?, max_score = ?, submitted_at = ?, updated_at = ? WHERE id = ?",
        )
        .bind(attempt_id)
        .bind(attempt_score.map(|s| round2(s / 100.0 * task.total_points)))
        .bind(task.total_points)
        .bind(&submitted_at)
        .bind(&now)
        .bind(id)
        .execute(&mut *tx)
        .await?;
        id
    } else {
        let next_no = rows.iter().map(|(_, _, no)| *no).max().unwrap_or(0) + 1;
        let res = sqlx::query(
            "INSERT INTO task_submissions(task_id, student_id, status, attempt_no, content_text, answer_json, \
             started_at, submitted_at, score, max_score, experiment_attempt_id, created_at, updated_at) \
             VALUES (?, ?, 'submitted', ?, '', '{}', ?, ?, ?, ?, ?, ?, ?)",
        )
        .bind(task.id)
        .bind(user.id)
        .bind(next_no)
        .bind(&now)
        .bind(&submitted_at)
        .bind(attempt_score.map(|s| round2(s / 100.0 * task.total_points)))
        .bind(task.total_points)
        .bind(attempt_id)
        .bind(&now)
        .bind(&now)
        .execute(&mut *tx)
        .await?;
        res.last_insert_rowid()
    };
    tx.commit().await?;
    let row = fetch_submission_row(&state.db, submission_id).await?;
    Ok(Json(build_submission_payload(&state.db, &row).await?))
}

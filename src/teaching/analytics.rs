use std::cmp::Ordering;
use std::collections::{HashMap, HashSet};

use axum::extract::{Path, State};
use axum::routing::get;
use axum::{Json, Router};
use serde::Serialize;
use serde_json::Value;
use sqlx::{QueryBuilder, Sqlite};

use crate::app::AppState;
use crate::auth::tokens::AuthUser;
use crate::error::{ApiError, ApiResult};
use crate::teaching::effective_final_score;
use crate::teaching::offerings::{get_offering_or_404, require_offering_teacher};
use crate::teaching::submissions::SubmissionRow;
use crate::teaching::tasks::{
    parse_options, task_question_rows, task_stats, TaskRow, TaskStats,
};

pub fn router() -> Router<AppState> {
    Router::new()
        .route(
            "/offerings/{offering_id}/analytics/overview",
            get(analytics_overview),
        )
        .route(
            "/offerings/{offering_id}/analytics/tasks",
            get(analytics_tasks),
        )
        .route(
            "/offerings/{offering_id}/analytics/quizzes",
            get(analytics_quizzes),
        )
        .route(
            "/offerings/{offering_id}/analytics/knowledge",
            get(analytics_knowledge),
        )
        .route(
            "/offerings/{offering_id}/analytics/students/{student_id}",
            get(analytics_student),
        )
}

fn round4(value: f64) -> f64 {
    (value * 10000.0).round() / 10000.0
}

async fn active_member_ids(pool: &sqlx::SqlitePool, offering_id: i64) -> ApiResult<Vec<i64>> {
    let rows: Vec<(i64,)> = sqlx::query_as(
        "SELECT student_id FROM offering_members WHERE offering_id = ? AND status = 'active' ORDER BY student_id ASC",
    )
    .bind(offering_id)
    .fetch_all(pool)
    .await?;
    Ok(rows.into_iter().map(|(id,)| id).collect())
}

async fn members_map(
    pool: &sqlx::SqlitePool,
    member_ids: &[i64],
) -> ApiResult<HashMap<i64, (String, String)>> {
    let mut map = HashMap::new();
    if member_ids.is_empty() {
        return Ok(map);
    }
    let mut qb = QueryBuilder::<Sqlite>::new("SELECT id, username, email FROM users WHERE id IN (");
    {
        let mut sep = qb.separated(", ");
        for id in member_ids {
            sep.push_bind(*id);
        }
    }
    qb.push(")");
    let rows: Vec<(i64, String, String)> = qb.build_query_as().fetch_all(pool).await?;
    for (id, username, email) in rows {
        map.insert(id, (username, email));
    }
    Ok(map)
}

async fn offering_tasks(
    pool: &sqlx::SqlitePool,
    offering_id: i64,
    include_draft: bool,
) -> ApiResult<Vec<TaskRow>> {
    let rows: Vec<TaskRow> = sqlx::query_as(
        "SELECT id, offering_id, task_type, title, description, chapter_kp_id, quiz_resource_id, \
         assignment_instructions, max_attempts, total_points, rubric_json, CAST(allow_resubmission AS INTEGER) != 0 AS allow_resubmission, \
         start_at, due_at, status, experiment_id, created_by, created_at, updated_at \
         FROM teaching_tasks WHERE offering_id = ? AND (? = 1 OR status != 'draft') ORDER BY id ASC",
    )
    .bind(offering_id)
    .bind(if include_draft { 1 } else { 0 })
    .fetch_all(pool)
    .await?;
    Ok(rows)
}

async fn latest_submissions_map(
    pool: &sqlx::SqlitePool,
    task_ids: &[i64],
    member_ids: &[i64],
) -> ApiResult<HashMap<(i64, i64), SubmissionRow>> {
    let mut map = HashMap::new();
    if task_ids.is_empty() || member_ids.is_empty() {
        return Ok(map);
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
    qb.push(") AND student_id IN (");
    {
        let mut sep = qb.separated(", ");
        for id in member_ids {
            sep.push_bind(*id);
        }
    }
    qb.push(") ORDER BY attempt_no ASC, id ASC");
    let rows: Vec<SubmissionRow> = qb.build_query_as().fetch_all(pool).await?;
    for row in rows {
        map.insert((row.task_id, row.student_id), row);
    }
    Ok(map)
}

// ---------------------------------------------------------------------------
// Overview
// ---------------------------------------------------------------------------

#[derive(Debug, Serialize)]
struct AnalyticsOverviewResponse {
    offering_id: i64,
    member_count: usize,
    task_count: usize,
    published_task_count: usize,
    draft_task_count: usize,
    pending_grading_count: i64,
    chapter_task_count: usize,
    quiz_task_count: usize,
    assignment_task_count: usize,
    experiment_task_count: usize,
}

async fn analytics_overview(
    State(state): State<AppState>,
    user: AuthUser,
    Path(offering_id): Path<i64>,
) -> ApiResult<Json<AnalyticsOverviewResponse>> {
    let _ = get_offering_or_404(&state.db, offering_id).await?;
    require_offering_teacher(&state.db, &user, offering_id).await?;
    let member_ids = active_member_ids(&state.db, offering_id).await?;
    let tasks = offering_tasks(&state.db, offering_id, true).await?;
    let active_tasks: Vec<&TaskRow> = tasks.iter().filter(|t| t.status != "draft").collect();
    let assignment_task_ids: Vec<i64> = tasks
        .iter()
        .filter(|t| matches!(t.task_type.as_str(), "assignment" | "experiment"))
        .map(|t| t.id)
        .collect();
    let latest = latest_submissions_map(&state.db, &assignment_task_ids, &member_ids).await?;
    let pending_grading_count = latest
        .values()
        .filter(|sub| sub.status == "submitted")
        .count() as i64;
    Ok(Json(AnalyticsOverviewResponse {
        offering_id,
        member_count: member_ids.len(),
        task_count: active_tasks.len(),
        published_task_count: tasks.iter().filter(|t| t.status == "published").count(),
        draft_task_count: tasks.iter().filter(|t| t.status == "draft").count(),
        pending_grading_count,
        chapter_task_count: active_tasks
            .iter()
            .filter(|t| t.task_type == "chapter")
            .count(),
        quiz_task_count: active_tasks
            .iter()
            .filter(|t| t.task_type == "quiz")
            .count(),
        assignment_task_count: active_tasks
            .iter()
            .filter(|t| t.task_type == "assignment")
            .count(),
        experiment_task_count: active_tasks
            .iter()
            .filter(|t| t.task_type == "experiment")
            .count(),
    }))
}

// ---------------------------------------------------------------------------
// Task analytics
// ---------------------------------------------------------------------------

#[derive(Debug, Serialize)]
struct TaskAnalyticsRow {
    id: i64,
    task_id: i64,
    offering_id: i64,
    title: String,
    task_type: String,
    status: String,
    description: String,
    knowledge_point_id: Option<i64>,
    experiment_id: Option<i64>,
    max_attempts: i64,
    start_at: Option<String>,
    due_at: Option<String>,
    total_points: f64,
    stats: TaskStats,
}

#[derive(Debug, Serialize)]
struct TaskAnalyticsSummary {
    task_count: i64,
    expected_total: i64,
    completed_total: i64,
    submitted_total: i64,
    completion_rate: f64,
}

#[derive(Debug, Serialize)]
struct TaskAnalyticsResponse {
    offering_id: i64,
    tasks: Vec<TaskAnalyticsRow>,
    summary: TaskAnalyticsSummary,
}

async fn analytics_tasks(
    State(state): State<AppState>,
    user: AuthUser,
    Path(offering_id): Path<i64>,
) -> ApiResult<Json<TaskAnalyticsResponse>> {
    let _ = get_offering_or_404(&state.db, offering_id).await?;
    require_offering_teacher(&state.db, &user, offering_id).await?;
    let tasks = offering_tasks(&state.db, offering_id, false).await?;
    let mut rows = Vec::with_capacity(tasks.len());
    let mut expected_total = 0i64;
    let mut completed_total = 0i64;
    let mut submitted_total = 0i64;
    for task in &tasks {
        let stats = task_stats(&state.db, task).await?;
        expected_total += stats.expected;
        completed_total += stats.completed;
        submitted_total += stats.submitted;
        rows.push(TaskAnalyticsRow {
            id: task.id,
            task_id: task.id,
            offering_id: task.offering_id,
            title: task.title.clone(),
            task_type: task.task_type.clone(),
            status: task.status.clone(),
            description: task.description.clone(),
            knowledge_point_id: task.chapter_kp_id,
            experiment_id: task.experiment_id,
            max_attempts: task.max_attempts,
            start_at: task.start_at.clone(),
            due_at: task.due_at.clone(),
            total_points: task.total_points,
            stats,
        });
    }
    let summary = TaskAnalyticsSummary {
        task_count: tasks.len() as i64,
        expected_total,
        completed_total,
        submitted_total,
        completion_rate: if expected_total > 0 {
            round4(completed_total as f64 / expected_total as f64)
        } else {
            0.0
        },
    };
    Ok(Json(TaskAnalyticsResponse {
        offering_id,
        tasks: rows,
        summary,
    }))
}

// ---------------------------------------------------------------------------
// Quiz analytics
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, Serialize)]
struct AnswerCount {
    answer: String,
    count: i64,
}

#[derive(Debug, Clone, Serialize)]
struct PointCount {
    point: String,
    count: i64,
}

#[derive(Debug, Clone, Serialize)]
struct QuizQuestionAnalytics {
    quiz_item_id: i64,
    order_index: i64,
    points: f64,
    stem: String,
    question_type: String,
    options: Vec<String>,
    kp_id: Option<i64>,
    answered_count: i64,
    correct_count: i64,
    correct_flag_count: i64,
    correct_rate: Option<f64>,
    wrong_option_distribution: Vec<AnswerCount>,
    option_distribution: Vec<AnswerCount>,
    rubric_matched_points: Vec<PointCount>,
    rubric_missing_points: Vec<PointCount>,
    has_rubric_feedback: bool,
}

#[derive(Debug, Clone, Serialize)]
struct ScoreBucket {
    label: String,
    min: f64,
    max: f64,
    count: i64,
}

#[derive(Debug, Clone, Serialize)]
struct QuizStudentRow {
    student_id: i64,
    username: String,
    email: String,
    attempt_id: Option<i64>,
    score_ratio: Option<f64>,
    final_score: Option<f64>,
    submitted_at: Option<String>,
}

#[derive(Debug, Serialize)]
struct QuizAnalyticsRow {
    task_id: i64,
    title: String,
    status: String,
    total_points: f64,
    attempt_count: i64,
    expected_count: i64,
    avg_score_ratio: Option<f64>,
    avg_final_score: Option<f64>,
    max_score_ratio: Option<f64>,
    min_score_ratio: Option<f64>,
    score_distribution: Vec<ScoreBucket>,
    students: Vec<QuizStudentRow>,
    questions: Vec<QuizQuestionAnalytics>,
    high_error_questions: Vec<QuizQuestionAnalytics>,
}

#[derive(Debug, Serialize)]
struct HighErrorQuestion {
    #[serde(flatten)]
    question: QuizQuestionAnalytics,
    task_id: i64,
    task_title: String,
}

#[derive(Debug, Serialize)]
struct QuizAnalyticsResponse {
    offering_id: i64,
    quizzes: Vec<QuizAnalyticsRow>,
    high_error_questions: Vec<HighErrorQuestion>,
    has_data: bool,
}

struct QuestionAccum {
    row: crate::teaching::tasks::QuizQuestionRow,
    options: Vec<String>,
    answered: i64,
    correct: i64,
    correct_flag: i64,
    wrong_answers: HashMap<String, i64>,
    all_answers: HashMap<String, i64>,
}

async fn analytics_quizzes(
    State(state): State<AppState>,
    user: AuthUser,
    Path(offering_id): Path<i64>,
) -> ApiResult<Json<QuizAnalyticsResponse>> {
    let _ = get_offering_or_404(&state.db, offering_id).await?;
    require_offering_teacher(&state.db, &user, offering_id).await?;
    let member_ids = active_member_ids(&state.db, offering_id).await?;
    let members = members_map(&state.db, &member_ids).await?;
    let tasks: Vec<TaskRow> = offering_tasks(&state.db, offering_id, false)
        .await?
        .into_iter()
        .filter(|t| t.task_type == "quiz")
        .collect();
    if tasks.is_empty() || member_ids.is_empty() {
        return Ok(Json(QuizAnalyticsResponse {
            offering_id,
            quizzes: Vec::new(),
            high_error_questions: Vec::new(),
            has_data: false,
        }));
    }
    let task_ids: Vec<i64> = tasks.iter().map(|t| t.id).collect();
    let latest = latest_submissions_map(&state.db, &task_ids, &member_ids).await?;
    let mut quizzes = Vec::new();
    let mut all_high_error: Vec<HighErrorQuestion> = Vec::new();
    for task in &tasks {
        let qrows = task_question_rows(&state.db, task.id).await?;
        let mut accum: Vec<QuestionAccum> = qrows
            .iter()
            .map(|row| QuestionAccum {
                row: row.clone(),
                options: parse_options(&row.options_json),
                answered: 0,
                correct: 0,
                correct_flag: 0,
                wrong_answers: HashMap::new(),
                all_answers: HashMap::new(),
            })
            .collect();
        let mut index_by_item: HashMap<i64, usize> = HashMap::new();
        for (idx, acc) in accum.iter().enumerate() {
            index_by_item.insert(acc.row.quiz_item_id, idx);
        }
        let mut buckets = vec![
            ScoreBucket {
                label: "0-59".to_string(),
                min: 0.0,
                max: 0.6,
                count: 0,
            },
            ScoreBucket {
                label: "60-69".to_string(),
                min: 0.6,
                max: 0.7,
                count: 0,
            },
            ScoreBucket {
                label: "70-79".to_string(),
                min: 0.7,
                max: 0.8,
                count: 0,
            },
            ScoreBucket {
                label: "80-89".to_string(),
                min: 0.8,
                max: 0.9,
                count: 0,
            },
            ScoreBucket {
                label: "90-100".to_string(),
                min: 0.9,
                max: 1.0001,
                count: 0,
            },
        ];
        let mut scores: Vec<f64> = Vec::new();
        let mut final_scores: Vec<f64> = Vec::new();
        let mut attempt_count = 0i64;
        let mut students = Vec::new();
        for student_id in &member_ids {
            let (username, email) = members.get(student_id).cloned().unwrap_or_default();
            let sub = latest.get(&(task.id, *student_id));
            let mut score_ratio: Option<f64> = None;
            let mut final_score: Option<f64> = None;
            if let Some(sub) = sub {
                let answer_json: Value = serde_json::from_str(&sub.answer_json)
                    .unwrap_or_else(|_| serde_json::json!({}));
                if let Some(details) = answer_json.get("details").and_then(|v| v.as_array()) {
                    attempt_count += 1;
                    let ratio = answer_json
                        .get("score_ratio")
                        .and_then(|v| v.as_f64())
                        .or_else(|| sub.score.map(|s| s / task.total_points.max(f64::EPSILON)))
                        .unwrap_or(0.0)
                        .clamp(0.0, 1.0);
                    score_ratio = Some(round4(ratio));
                    scores.push(ratio);
                    for bucket in buckets.iter_mut() {
                        if ratio >= bucket.min && ratio < bucket.max {
                            bucket.count += 1;
                            break;
                        }
                    }
                    if sub.status == "graded" {
                        if let Some(score) =
                            effective_final_score(&sub.status, sub.score, sub.teacher_score)
                        {
                            let value = round2(score);
                            final_score = Some(value);
                            final_scores.push(value);
                        }
                    }
                    for detail in details {
                        let Some(item_id) = detail.get("quiz_item_id").and_then(|v| v.as_i64())
                        else {
                            continue;
                        };
                        let Some(idx) = index_by_item.get(&item_id).copied() else {
                            continue;
                        };
                        let question_type = detail
                            .get("question_type")
                            .and_then(|v| v.as_str())
                            .unwrap_or(accum[idx].row.question_type.as_str());
                        if question_type == "short_answer" {
                            continue;
                        }
                        let correct = detail.get("correct").and_then(|v| v.as_bool());
                        let Some(correct) = correct else {
                            continue;
                        };
                        let ratio = detail
                            .get("score_ratio")
                            .and_then(|v| v.as_f64())
                            .unwrap_or(if correct { 1.0 } else { 0.0 })
                            .clamp(0.0, 1.0);
                        let answer_text = detail
                            .get("answer")
                            .and_then(|v| v.as_str())
                            .map(|s| s.trim())
                            .filter(|s| !s.is_empty())
                            .unwrap_or("（未作答）")
                            .to_string();
                        let acc = &mut accum[idx];
                        acc.answered += 1;
                        acc.all_answers
                            .entry(answer_text.clone())
                            .and_modify(|c| *c += 1)
                            .or_insert(1);
                        let full = correct && ratio >= 0.999;
                        if correct {
                            acc.correct_flag += 1;
                        }
                        if full {
                            acc.correct += 1;
                        } else {
                            acc.wrong_answers
                                .entry(answer_text)
                                .and_modify(|c| *c += 1)
                                .or_insert(1);
                        }
                    }
                }
            }
            students.push(QuizStudentRow {
                student_id: *student_id,
                username,
                email,
                attempt_id: sub.map(|s| s.id),
                score_ratio,
                final_score,
                submitted_at: sub.and_then(|s| s.submitted_at.clone()),
            });
        }
        let mut questions: Vec<QuizQuestionAnalytics> = Vec::new();
        let mut high_error: Vec<QuizQuestionAnalytics> = Vec::new();
        for acc in accum {
            let correct_rate = if acc.answered > 0 {
                Some(round4(acc.correct as f64 / acc.answered as f64))
            } else {
                None
            };
            let mut wrong_dist: Vec<AnswerCount> = acc
                .wrong_answers
                .into_iter()
                .map(|(answer, count)| AnswerCount { answer, count })
                .collect();
            wrong_dist.sort_by(|a, b| b.count.cmp(&a.count).then(a.answer.cmp(&b.answer)));
            let mut all_dist: Vec<AnswerCount> = acc
                .all_answers
                .into_iter()
                .map(|(answer, count)| AnswerCount { answer, count })
                .collect();
            all_dist.sort_by(|a, b| b.count.cmp(&a.count).then(a.answer.cmp(&b.answer)));
            let item = QuizQuestionAnalytics {
                quiz_item_id: acc.row.quiz_item_id,
                order_index: acc.row.order_index,
                points: 1.0,
                stem: acc.row.stem.clone(),
                question_type: acc.row.question_type.clone(),
                options: acc.options,
                kp_id: acc.row.kp_id,
                answered_count: acc.answered,
                correct_count: acc.correct,
                correct_flag_count: acc.correct_flag,
                correct_rate,
                wrong_option_distribution: wrong_dist,
                option_distribution: all_dist,
                rubric_matched_points: Vec::new(),
                rubric_missing_points: Vec::new(),
                has_rubric_feedback: false,
            };
            if correct_rate.map(|r| r < 0.6).unwrap_or(false) {
                high_error.push(item.clone());
            }
            questions.push(item);
        }
        for item in &high_error {
            all_high_error.push(HighErrorQuestion {
                question: item.clone(),
                task_id: task.id,
                task_title: task.title.clone(),
            });
        }
        let avg_score_ratio = if scores.is_empty() {
            None
        } else {
            Some(round4(scores.iter().sum::<f64>() / scores.len() as f64))
        };
        let avg_final_score = if final_scores.is_empty() {
            None
        } else {
            Some(round2(
                final_scores.iter().sum::<f64>() / final_scores.len() as f64,
            ))
        };
        let max_score_ratio = scores.iter().cloned().reduce(f64::max).map(round4);
        let min_score_ratio = scores.iter().cloned().reduce(f64::min).map(round4);
        quizzes.push(QuizAnalyticsRow {
            task_id: task.id,
            title: task.title.clone(),
            status: task.status.clone(),
            total_points: task.total_points,
            attempt_count,
            expected_count: member_ids.len() as i64,
            avg_score_ratio,
            avg_final_score,
            max_score_ratio,
            min_score_ratio,
            score_distribution: buckets,
            students,
            questions,
            high_error_questions: high_error,
        });
    }
    all_high_error.sort_by(|a, b| cmp_f64_opt(a.question.correct_rate, b.question.correct_rate));
    let has_data = quizzes.iter().any(|q| q.attempt_count > 0);
    Ok(Json(QuizAnalyticsResponse {
        offering_id,
        quizzes,
        high_error_questions: all_high_error,
        has_data,
    }))
}

fn round2(value: f64) -> f64 {
    (value * 100.0).round() / 100.0
}

fn cmp_f64_opt(a: Option<f64>, b: Option<f64>) -> Ordering {
    let av = a.unwrap_or(1.0);
    let bv = b.unwrap_or(1.0);
    av.partial_cmp(&bv).unwrap_or(Ordering::Equal)
}

// ---------------------------------------------------------------------------
// Knowledge analytics
// ---------------------------------------------------------------------------

#[derive(Debug, Default)]
struct KpAccum {
    chapter_task_count: i64,
    chapter_expected: i64,
    chapter_completed: i64,
    assignment_count: i64,
    assignment_ratio_sum: f64,
    correct_count: i64,
    full_correct_count: i64,
    answered_count: i64,
    score_sum: f64,
}

#[derive(Debug, Clone, Serialize)]
struct KnowledgeAnalyticsRow {
    kp_id: i64,
    kp_code: String,
    kp_title: String,
    chapter_no: Option<i64>,
    course_uuid: String,
    course_name: String,
    chapter_task_count: i64,
    chapter_expected: i64,
    chapter_completed: i64,
    chapter_completion_rate: Option<f64>,
    quiz_and_assignment_answered: i64,
    correct_count: i64,
    full_correct_count: i64,
    accuracy: Option<f64>,
    avg_score_ratio: Option<f64>,
    assignment_count: i64,
    assignment_avg_ratio: Option<f64>,
    weak: bool,
}

#[derive(Debug, Serialize)]
struct FocusChapter {
    kp_id: i64,
    kp_title: String,
    kp_code: String,
    chapter_no: Option<i64>,
    course_uuid: String,
    reasons: Vec<String>,
    reason: String,
}

#[derive(Debug, Serialize)]
struct StudentDifference {
    student_id: i64,
    username: String,
    email: String,
    completed_tasks: i64,
    expected_tasks: i64,
    completion_rate: f64,
    graded_work_count: i64,
    avg_score_ratio: Option<f64>,
    weak_kp_ids: Vec<i64>,
    weak_kp_titles: Vec<String>,
}

#[derive(Debug, Serialize)]
struct KnowledgeAnalyticsResponse {
    offering_id: i64,
    knowledge_points: Vec<KnowledgeAnalyticsRow>,
    weak_points: Vec<KnowledgeAnalyticsRow>,
    focus_chapters: Vec<FocusChapter>,
    student_differences: Vec<StudentDifference>,
    has_data: bool,
}

async fn kp_info_map(
    pool: &sqlx::SqlitePool,
    kp_ids: &HashSet<i64>,
) -> ApiResult<HashMap<i64, (String, String, Option<i64>, String, String)>> {
    let mut map = HashMap::new();
    if kp_ids.is_empty() {
        return Ok(map);
    }
    let mut qb = QueryBuilder::<Sqlite>::new(
        "SELECT kp.id, kp.code, kp.title, kp.chapter_no, COALESCE(c.course_uuid, ''), COALESCE(c.name, '') \
         FROM knowledge_points kp LEFT JOIN courses c ON c.id = kp.course_id WHERE kp.id IN (",
    );
    {
        let mut sep = qb.separated(", ");
        for id in kp_ids {
            sep.push_bind(*id);
        }
    }
    qb.push(")");
    let rows: Vec<(i64, String, String, i64, String, String)> =
        qb.build_query_as().fetch_all(pool).await?;
    for (id, code, title, chapter_no, course_uuid, course_name) in rows {
        map.insert(
            id,
            (code, title, Some(chapter_no), course_uuid, course_name),
        );
    }
    Ok(map)
}

async fn analytics_knowledge(
    State(state): State<AppState>,
    user: AuthUser,
    Path(offering_id): Path<i64>,
) -> ApiResult<Json<KnowledgeAnalyticsResponse>> {
    let _ = get_offering_or_404(&state.db, offering_id).await?;
    require_offering_teacher(&state.db, &user, offering_id).await?;
    let member_ids = active_member_ids(&state.db, offering_id).await?;
    let members = members_map(&state.db, &member_ids).await?;
    let tasks = offering_tasks(&state.db, offering_id, false).await?;
    if tasks.is_empty() || member_ids.is_empty() {
        return Ok(Json(KnowledgeAnalyticsResponse {
            offering_id,
            knowledge_points: Vec::new(),
            weak_points: Vec::new(),
            focus_chapters: Vec::new(),
            student_differences: Vec::new(),
            has_data: false,
        }));
    }
    let task_ids: Vec<i64> = tasks.iter().map(|t| t.id).collect();
    let latest = latest_submissions_map(&state.db, &task_ids, &member_ids).await?;
    let mut stats: HashMap<i64, KpAccum> = HashMap::new();
    let mut student_weak_kp: HashMap<i64, HashSet<i64>> = member_ids
        .iter()
        .map(|sid| (*sid, HashSet::new()))
        .collect();
    let mut student_score_sum: HashMap<i64, f64> =
        member_ids.iter().map(|sid| (*sid, 0.0)).collect();
    let mut student_score_count: HashMap<i64, i64> =
        member_ids.iter().map(|sid| (*sid, 0)).collect();
    let mut student_completed: HashMap<i64, i64> = member_ids.iter().map(|sid| (*sid, 0)).collect();

    for task in &tasks {
        match task.task_type.as_str() {
            "chapter" => {
                let Some(kp_id) = task.chapter_kp_id else {
                    continue;
                };
                let item = stats.entry(kp_id).or_default();
                item.chapter_task_count += 1;
                item.chapter_expected += member_ids.len() as i64;
                for sid in &member_ids {
                    if let Some(sub) = latest.get(&(task.id, *sid)) {
                        if sub.status == "graded" {
                            item.chapter_completed += 1;
                            *student_completed.entry(*sid).or_insert(0) += 1;
                        }
                    }
                }
            }
            "assignment" => {
                let Some(kp_id) = task.chapter_kp_id else {
                    continue;
                };
                for sid in &member_ids {
                    let Some(sub) = latest.get(&(task.id, *sid)) else {
                        continue;
                    };
                    if sub.status != "graded" {
                        continue;
                    }
                    *student_completed.entry(*sid).or_insert(0) += 1;
                    let Some(final_score) =
                        effective_final_score(&sub.status, sub.score, sub.teacher_score)
                    else {
                        continue;
                    };
                    let ratio = (final_score / task.total_points.max(f64::EPSILON)).clamp(0.0, 1.0);
                    let item = stats.entry(kp_id).or_default();
                    item.assignment_count += 1;
                    item.assignment_ratio_sum += ratio;
                    item.answered_count += 1;
                    item.score_sum += ratio;
                    if ratio >= 0.6 {
                        item.correct_count += 1;
                    }
                    if ratio >= 0.999 {
                        item.full_correct_count += 1;
                    } else {
                        student_weak_kp.entry(*sid).or_default().insert(kp_id);
                    }
                    *student_score_sum.entry(*sid).or_insert(0.0) += ratio;
                    *student_score_count.entry(*sid).or_insert(0) += 1;
                }
            }
            "quiz" => {
                let qrows = task_question_rows(&state.db, task.id).await?;
                let item_map: HashMap<i64, crate::teaching::tasks::QuizQuestionRow> =
                    qrows.into_iter().map(|r| (r.quiz_item_id, r)).collect();
                for sid in &member_ids {
                    let Some(sub) = latest.get(&(task.id, *sid)) else {
                        continue;
                    };
                    if sub.status == "graded" {
                        *student_completed.entry(*sid).or_insert(0) += 1;
                    }
                    if let Some(score) = sub.score {
                        let ratio = (score / task.total_points.max(f64::EPSILON)).clamp(0.0, 1.0);
                        *student_score_sum.entry(*sid).or_insert(0.0) += ratio;
                        *student_score_count.entry(*sid).or_insert(0) += 1;
                    }
                    let answer_json: Value = serde_json::from_str(&sub.answer_json)
                        .unwrap_or_else(|_| serde_json::json!({}));
                    let Some(details) = answer_json.get("details").and_then(|v| v.as_array())
                    else {
                        continue;
                    };
                    for detail in details {
                        let Some(item_id) = detail.get("quiz_item_id").and_then(|v| v.as_i64())
                        else {
                            continue;
                        };
                        let Some(qrow) = item_map.get(&item_id) else {
                            continue;
                        };
                        if qrow.question_type == "short_answer" {
                            continue;
                        }
                        let Some(correct) = detail.get("correct").and_then(|v| v.as_bool()) else {
                            continue;
                        };
                        let Some(kp_id) = qrow.kp_id else {
                            continue;
                        };
                        let ratio = detail
                            .get("score_ratio")
                            .and_then(|v| v.as_f64())
                            .unwrap_or(if correct { 1.0 } else { 0.0 })
                            .clamp(0.0, 1.0);
                        let item = stats.entry(kp_id).or_default();
                        item.answered_count += 1;
                        item.score_sum += ratio;
                        if correct {
                            item.correct_count += 1;
                        }
                        if correct && ratio >= 0.999 {
                            item.full_correct_count += 1;
                        } else {
                            student_weak_kp.entry(*sid).or_default().insert(kp_id);
                        }
                    }
                }
            }
            _ => {}
        }
    }
    let kp_ids: HashSet<i64> = stats.keys().copied().collect();
    let info = kp_info_map(&state.db, &kp_ids).await?;
    let mut knowledge_points: Vec<KnowledgeAnalyticsRow> = Vec::new();
    for (kp_id, item) in &stats {
        let (kp_code, kp_title, chapter_no, course_uuid, course_name) =
            info.get(kp_id).cloned().unwrap_or_else(|| {
                (
                    String::new(),
                    String::new(),
                    None,
                    String::new(),
                    String::new(),
                )
            });
        let chapter_rate = if item.chapter_expected > 0 {
            Some(round4(
                item.chapter_completed as f64 / item.chapter_expected as f64,
            ))
        } else {
            None
        };
        let accuracy = if item.answered_count > 0 {
            Some(round4(
                item.correct_count as f64 / item.answered_count as f64,
            ))
        } else {
            None
        };
        let avg_ratio = if item.answered_count > 0 {
            Some(round4(item.score_sum / item.answered_count as f64))
        } else {
            None
        };
        let assignment_avg = if item.assignment_count > 0 {
            Some(round4(
                item.assignment_ratio_sum / item.assignment_count as f64,
            ))
        } else {
            None
        };
        let mut weak = false;
        if item.answered_count > 0 {
            if accuracy.map(|v| v < 0.6).unwrap_or(false)
                || avg_ratio.map(|v| v < 0.6).unwrap_or(false)
            {
                weak = true;
            }
        }
        if chapter_rate.map(|v| v < 0.6).unwrap_or(false) {
            weak = true;
        }
        knowledge_points.push(KnowledgeAnalyticsRow {
            kp_id: *kp_id,
            kp_code,
            kp_title,
            chapter_no,
            course_uuid,
            course_name,
            chapter_task_count: item.chapter_task_count,
            chapter_expected: item.chapter_expected,
            chapter_completed: item.chapter_completed,
            chapter_completion_rate: chapter_rate,
            quiz_and_assignment_answered: item.answered_count,
            correct_count: item.correct_count,
            full_correct_count: item.full_correct_count,
            accuracy,
            avg_score_ratio: avg_ratio,
            assignment_count: item.assignment_count,
            assignment_avg_ratio: assignment_avg,
            weak,
        });
    }
    knowledge_points.sort_by(|a, b| {
        let ca = a.chapter_no.unwrap_or(1_000_000);
        let cb = b.chapter_no.unwrap_or(1_000_000);
        ca.cmp(&cb).then(a.kp_id.cmp(&b.kp_id))
    });
    let mut weak_points: Vec<KnowledgeAnalyticsRow> = knowledge_points
        .iter()
        .filter(|r| r.weak)
        .cloned()
        .collect();
    weak_points.sort_by(|a, b| {
        let a1 = a.avg_score_ratio.unwrap_or(1.0);
        let b1 = b.avg_score_ratio.unwrap_or(1.0);
        let a2 = a.chapter_completion_rate.unwrap_or(1.0);
        let b2 = b.chapter_completion_rate.unwrap_or(1.0);
        let a3 = a.accuracy.unwrap_or(1.0);
        let b3 = b.accuracy.unwrap_or(1.0);
        a1.partial_cmp(&b1)
            .unwrap_or(Ordering::Equal)
            .then(a2.partial_cmp(&b2).unwrap_or(Ordering::Equal))
            .then(a3.partial_cmp(&b3).unwrap_or(Ordering::Equal))
    });
    let mut focus_chapters = Vec::new();
    for row in weak_points.iter().take(5) {
        let mut reasons = Vec::new();
        if let Some(acc) = row.accuracy {
            if acc < 0.6 {
                reasons.push(format!("测验正确率 {:.0}%", acc * 100.0));
            }
        }
        if let Some(avg) = row.avg_score_ratio {
            if avg < 0.6 {
                reasons.push(format!("平均得分率 {:.0}%", avg * 100.0));
            }
        }
        if let Some(rate) = row.chapter_completion_rate {
            if rate < 0.6 {
                reasons.push(format!("章节任务完成率 {:.0}%", rate * 100.0));
            }
        }
        focus_chapters.push(FocusChapter {
            kp_id: row.kp_id,
            kp_title: row.kp_title.clone(),
            kp_code: row.kp_code.clone(),
            chapter_no: row.chapter_no,
            course_uuid: row.course_uuid.clone(),
            reason: reasons.join("；"),
            reasons,
        });
    }
    let mut student_differences = Vec::new();
    let expected_tasks = tasks.len() as i64;
    for sid in &member_ids {
        let (username, email) = members.get(sid).cloned().unwrap_or_default();
        let count = *student_score_count.get(sid).unwrap_or(&0);
        let weak_ids: Vec<i64> = {
            let mut ids: Vec<i64> = student_weak_kp
                .get(sid)
                .map(|set| set.iter().copied().collect())
                .unwrap_or_default();
            ids.sort();
            ids
        };
        let weak_titles: Vec<String> = weak_ids
            .iter()
            .map(|id| info.get(id).map(|v| v.1.clone()).unwrap_or_default())
            .collect();
        let completed = *student_completed.get(sid).unwrap_or(&0);
        student_differences.push(StudentDifference {
            student_id: *sid,
            username,
            email,
            completed_tasks: completed,
            expected_tasks,
            completion_rate: if expected_tasks > 0 {
                round4(completed as f64 / expected_tasks as f64)
            } else {
                0.0
            },
            graded_work_count: count,
            avg_score_ratio: if count > 0 {
                Some(round4(
                    *student_score_sum.get(sid).unwrap_or(&0.0) / count as f64,
                ))
            } else {
                None
            },
            weak_kp_ids: weak_ids,
            weak_kp_titles: weak_titles,
        });
    }
    let has_data = knowledge_points
        .iter()
        .any(|row| row.quiz_and_assignment_answered > 0 || row.chapter_completed > 0);
    Ok(Json(KnowledgeAnalyticsResponse {
        offering_id,
        knowledge_points,
        weak_points,
        focus_chapters,
        student_differences,
        has_data,
    }))
}

// ---------------------------------------------------------------------------
// Student performance within offering
// ---------------------------------------------------------------------------

#[derive(Debug, Serialize)]
struct StudentPerformanceTask {
    task_id: i64,
    title: String,
    task_type: String,
    status: String,
    total_points: f64,
    due_at: Option<String>,
    participation_status: String,
    started_at: Option<String>,
    submitted_at: Option<String>,
    completed_at: Option<String>,
    submission_count: i64,
    latest_submission_id: Option<i64>,
    grading_status: Option<String>,
    final_score: Option<f64>,
    score_ratio: Option<f64>,
}

#[derive(Debug, Serialize)]
struct StudentPerformanceKp {
    kp_id: i64,
    kp_code: String,
    kp_title: String,
    chapter_no: Option<i64>,
    course_uuid: String,
    course_name: String,
    answered: i64,
    correct: i64,
    accuracy: Option<f64>,
    avg_score_ratio: Option<f64>,
}

#[derive(Debug, Serialize)]
struct StudentBriefAnalytics {
    id: i64,
    username: String,
    email: String,
}

#[derive(Debug, Serialize)]
struct StudentMembership {
    enrollment_source: String,
    enrolled_at: String,
}

#[derive(Debug, Serialize)]
struct StudentPerformanceSummary {
    expected_tasks: i64,
    completed_tasks: i64,
    completion_rate: f64,
    avg_score_ratio: Option<f64>,
    graded_work_count: i64,
}

#[derive(Debug, Serialize)]
struct StudentPerformanceResponse {
    offering_id: i64,
    student: StudentBriefAnalytics,
    membership: StudentMembership,
    summary: StudentPerformanceSummary,
    tasks: Vec<StudentPerformanceTask>,
    knowledge_points: Vec<StudentPerformanceKp>,
}

#[derive(Debug, Clone, sqlx::FromRow)]
struct StudentTaskSubmissionRow {
    id: i64,
    task_id: i64,
    status: String,
    answer_json: String,
    started_at: String,
    submitted_at: Option<String>,
    score: Option<f64>,
    teacher_score: Option<f64>,
    graded_at: Option<String>,
}

async fn analytics_student(
    State(state): State<AppState>,
    user: AuthUser,
    Path((offering_id, student_id)): Path<(i64, i64)>,
) -> ApiResult<Json<StudentPerformanceResponse>> {
    let _ = get_offering_or_404(&state.db, offering_id).await?;
    require_offering_teacher(&state.db, &user, offering_id).await?;
    let membership: Option<(i64, String)> = sqlx::query_as(
        "SELECT id, joined_at FROM offering_members WHERE offering_id = ? AND student_id = ? AND status = 'active' ORDER BY id DESC LIMIT 1",
    )
    .bind(offering_id)
    .bind(student_id)
    .fetch_optional(&state.db)
    .await?;
    let Some((_, joined_at)) = membership else {
        return Err(ApiError::not_found("该学生不在当前教学班"));
    };
    let student: Option<(String, String)> =
        sqlx::query_as("SELECT username, email FROM users WHERE id = ?")
            .bind(student_id)
            .fetch_optional(&state.db)
            .await?;
    let Some((username, email)) = student else {
        return Err(ApiError::not_found("学生不存在"));
    };
    let tasks = offering_tasks(&state.db, offering_id, false).await?;
    let task_ids: Vec<i64> = tasks.iter().map(|t| t.id).collect();
    let mut rows_by_task: HashMap<i64, Vec<StudentTaskSubmissionRow>> = HashMap::new();
    if !task_ids.is_empty() {
        let mut qb = QueryBuilder::<Sqlite>::new(
            "SELECT id, task_id, status, answer_json, started_at, submitted_at, score, teacher_score, graded_at \
             FROM task_submissions WHERE student_id = ",
        );
        qb.push_bind(student_id);
        qb.push(" AND task_id IN (");
        {
            let mut sep = qb.separated(", ");
            for id in &task_ids {
                sep.push_bind(*id);
            }
        }
        qb.push(") ORDER BY attempt_no ASC, id ASC");
        let rows: Vec<StudentTaskSubmissionRow> = qb.build_query_as().fetch_all(&state.db).await?;
        for row in rows {
            rows_by_task.entry(row.task_id).or_default().push(row);
        }
    }
    let mut task_rows = Vec::new();
    let mut completed = 0i64;
    let mut scores: Vec<f64> = Vec::new();
    let mut kp_stats: HashMap<i64, (i64, i64, f64)> = HashMap::new();
    for task in &tasks {
        let rows = rows_by_task.get(&task.id).cloned().unwrap_or_default();
        let attempts: Vec<&StudentTaskSubmissionRow> =
            rows.iter().filter(|r| r.status != "in_progress").collect();
        let latest = attempts.last().copied();
        let any_in_progress = rows.iter().any(|r| r.status == "in_progress");
        let participation_status = if latest.map(|r| r.status == "graded").unwrap_or(false) {
            "completed"
        } else if latest.map(|r| r.status == "submitted").unwrap_or(false) {
            "submitted"
        } else if any_in_progress {
            "in_progress"
        } else {
            "not_started"
        };
        if participation_status == "completed" {
            completed += 1;
        }
        let final_score = latest.and_then(|r| {
            if r.status == "graded" {
                effective_final_score(&r.status, r.score, r.teacher_score)
            } else {
                None
            }
        });
        let mut score_ratio: Option<f64> = None;
        if task.task_type == "quiz" {
            if let Some(sub) = latest {
                if let Some(score) = sub.score {
                    let ratio = (score / task.total_points.max(f64::EPSILON)).clamp(0.0, 1.0);
                    score_ratio = Some(round4(ratio));
                    scores.push(ratio);
                } else {
                    let answer_json: Value = serde_json::from_str(&sub.answer_json)
                        .unwrap_or_else(|_| serde_json::json!({}));
                    if let Some(ratio) = answer_json.get("score_ratio").and_then(|v| v.as_f64()) {
                        let ratio = ratio.clamp(0.0, 1.0);
                        score_ratio = Some(round4(ratio));
                        scores.push(ratio);
                    }
                }
                let answer_json: Value = serde_json::from_str(&sub.answer_json)
                    .unwrap_or_else(|_| serde_json::json!({}));
                if let Some(details) = answer_json.get("details").and_then(|v| v.as_array()) {
                    let qrows = task_question_rows(&state.db, task.id).await?;
                    let item_map: HashMap<i64, crate::teaching::tasks::QuizQuestionRow> =
                        qrows.into_iter().map(|r| (r.quiz_item_id, r)).collect();
                    for detail in details {
                        let Some(item_id) = detail.get("quiz_item_id").and_then(|v| v.as_i64())
                        else {
                            continue;
                        };
                        let Some(qrow) = item_map.get(&item_id) else {
                            continue;
                        };
                        if qrow.question_type == "short_answer" {
                            continue;
                        }
                        let Some(correct) = detail.get("correct").and_then(|v| v.as_bool()) else {
                            continue;
                        };
                        let Some(kp_id) = qrow.kp_id else {
                            continue;
                        };
                        let ratio = detail
                            .get("score_ratio")
                            .and_then(|v| v.as_f64())
                            .unwrap_or(if correct { 1.0 } else { 0.0 })
                            .clamp(0.0, 1.0);
                        let entry = kp_stats.entry(kp_id).or_insert((0, 0, 0.0));
                        entry.0 += 1;
                        if correct {
                            entry.1 += 1;
                        }
                        entry.2 += ratio;
                    }
                }
            }
        } else if matches!(task.task_type.as_str(), "assignment" | "experiment") {
            if let Some(sub) = latest {
                if sub.status == "graded" {
                    if let Some(score) =
                        effective_final_score(&sub.status, sub.score, sub.teacher_score)
                    {
                        let ratio = (score / task.total_points.max(f64::EPSILON)).clamp(0.0, 1.0);
                        score_ratio = Some(round4(ratio));
                        scores.push(ratio);
                        if let Some(kp_id) = task.chapter_kp_id {
                            let entry = kp_stats.entry(kp_id).or_insert((0, 0, 0.0));
                            entry.0 += 1;
                            if ratio >= 0.6 {
                                entry.1 += 1;
                            }
                            entry.2 += ratio;
                        }
                    }
                }
            }
        }
        task_rows.push(StudentPerformanceTask {
            task_id: task.id,
            title: task.title.clone(),
            task_type: task.task_type.clone(),
            status: task.status.clone(),
            total_points: task.total_points,
            due_at: task.due_at.clone(),
            participation_status: participation_status.to_string(),
            started_at: rows.iter().map(|r| r.started_at.clone()).min(),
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
            grading_status: latest.map(|r| crate::teaching::map_grading_status(&r.status)),
            final_score,
            score_ratio,
        });
    }
    let kp_ids: HashSet<i64> = kp_stats.keys().copied().collect();
    let info = kp_info_map(&state.db, &kp_ids).await?;
    let mut knowledge_points = Vec::new();
    for (kp_id, (answered, correct, score_sum)) in kp_stats {
        let (kp_code, kp_title, chapter_no, course_uuid, course_name) =
            info.get(&kp_id).cloned().unwrap_or_else(|| {
                (
                    String::new(),
                    String::new(),
                    None,
                    String::new(),
                    String::new(),
                )
            });
        knowledge_points.push(StudentPerformanceKp {
            kp_id,
            kp_code,
            kp_title,
            chapter_no,
            course_uuid,
            course_name,
            answered,
            correct,
            accuracy: if answered > 0 {
                Some(round4(correct as f64 / answered as f64))
            } else {
                None
            },
            avg_score_ratio: if answered > 0 {
                Some(round4(score_sum / answered as f64))
            } else {
                None
            },
        });
    }
    knowledge_points.sort_by_key(|row| (row.chapter_no.unwrap_or(1_000_000), row.kp_id));
    let expected_tasks = tasks.len() as i64;
    let avg_score_ratio = if scores.is_empty() {
        None
    } else {
        Some(round4(scores.iter().sum::<f64>() / scores.len() as f64))
    };
    // Derive enrollment source from linked active cohorts for display compatibility.
    let synced: Option<(i64,)> = sqlx::query_as(
        "SELECT 1 FROM offering_cohorts oc JOIN cohort_members cm ON cm.cohort_id = oc.cohort_id \
         WHERE oc.offering_id = ? AND cm.student_id = ? AND cm.status = 'active' LIMIT 1",
    )
    .bind(offering_id)
    .bind(student_id)
    .fetch_optional(&state.db)
    .await?;
    Ok(Json(StudentPerformanceResponse {
        offering_id,
        student: StudentBriefAnalytics {
            id: student_id,
            username,
            email,
        },
        membership: StudentMembership {
            enrollment_source: if synced.is_some() {
                "cohort_sync".to_string()
            } else {
                "manual".to_string()
            },
            enrolled_at: joined_at,
        },
        summary: StudentPerformanceSummary {
            expected_tasks,
            completed_tasks: completed,
            completion_rate: if expected_tasks > 0 {
                round4(completed as f64 / expected_tasks as f64)
            } else {
                0.0
            },
            avg_score_ratio,
            graded_work_count: scores.len() as i64,
        },
        tasks: task_rows,
        knowledge_points,
    }))
}

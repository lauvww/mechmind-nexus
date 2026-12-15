use std::collections::{BTreeMap, BTreeSet, HashMap};

use axum::extract::{Path, Query, State};
use axum::routing::{get, post};
use axum::{Json, Router};
use chrono::{DateTime, NaiveDate, TimeZone, Utc};
use serde::Deserialize;
use serde_json::{json, Value};

use crate::app::AppState;
use crate::auth::tokens::AuthUser;
use crate::courses::Course;
use crate::error::{ApiError, ApiJson, ApiResult};
use crate::learning::assessment::{fetch_quiz_item, run_assessment, AnswerInput, QuizItemRow};
use crate::learning::progress::{get_point_row, KpRow};

const FULL_SCORE_RATIO: f64 = 0.999;

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/wrong-questions", get(list_wrong_questions))
        .route("/wrong-questions/stats", get(wrong_questions_stats))
        .route("/wrong-questions/{wrong_id}", get(wrong_question_detail))
        .route(
            "/wrong-questions/{wrong_id}/attempts",
            get(wrong_question_attempts),
        )
        .route(
            "/wrong-questions/{wrong_id}/practice",
            post(practice_wrong_question),
        )
}

#[derive(Debug, Clone, sqlx::FromRow)]
struct WrongRow {
    id: i64,
    user_id: i64,
    quiz_item_id: i64,
    status: String,
    error_count: i64,
    correct_streak: i64,
    last_wrong_at: String,
    last_practiced_at: Option<String>,
    created_at: String,
    updated_at: String,
}

#[derive(Debug, Clone, sqlx::FromRow)]
struct ResourceInfo {
    course_id: i64,
    resource_type: String,
    status: String,
}

#[derive(Debug, Clone)]
struct HistoryEntry {
    attempt_id: i64,
    created_at: String,
    attempt_score: f64,
    attempt_total: f64,
    detail: Value,
}

fn state_payload(row: &WrongRow) -> Value {
    let mastered_at = if row.status == "mastered" {
        row.last_practiced_at.clone()
    } else {
        None
    };
    json!({
        "id": row.id,
        "quiz_item_id": row.quiz_item_id,
        "wrong_count": row.error_count,
        "consecutive_correct_count": row.correct_streak,
        "review_status": row.status,
        "first_wrong_at": row.created_at,
        "last_wrong_at": row.last_wrong_at,
        "last_reviewed_at": row.last_practiced_at,
        "mastered_at": mastered_at,
        "updated_at": row.updated_at,
    })
}

async fn fetch_wrong_row(pool: &sqlx::SqlitePool, wrong_id: i64) -> ApiResult<Option<WrongRow>> {
    let row = sqlx::query_as::<_, WrongRow>(
        "SELECT id, user_id, quiz_item_id, status, error_count, correct_streak, \
                last_wrong_at, last_practiced_at, created_at, updated_at \
         FROM wrong_questions WHERE id = ?",
    )
    .bind(wrong_id)
    .fetch_optional(pool)
    .await?;
    Ok(row)
}

async fn fetch_resource_info(
    pool: &sqlx::SqlitePool,
    resource_id: i64,
) -> ApiResult<Option<ResourceInfo>> {
    let row = sqlx::query_as::<_, ResourceInfo>(
        "SELECT course_id, resource_type, status FROM resources WHERE id = ?",
    )
    .bind(resource_id)
    .fetch_optional(pool)
    .await?;
    Ok(row)
}

async fn fetch_course_by_id(pool: &sqlx::SqlitePool, course_id: i64) -> ApiResult<Option<Course>> {
    let row = sqlx::query_as::<_, Course>(
        "SELECT id, course_uuid, name, category, description, sort_order, status, owner_id, created_at, updated_at FROM courses WHERE id = ?",
    )
    .bind(course_id)
    .fetch_optional(pool)
    .await?;
    Ok(row)
}

async fn ensure_item_readable(
    pool: &sqlx::SqlitePool,
    user: &AuthUser,
    item: &QuizItemRow,
) -> ApiResult<ResourceInfo> {
    let Some(resource_id) = item.resource_id else {
        return Err(ApiError::not_found("原题目已不存在"));
    };
    let Some(resource) = fetch_resource_info(pool, resource_id).await? else {
        return Err(ApiError::not_found("原题目已不存在"));
    };
    if resource.resource_type != "quiz" {
        return Err(ApiError::not_found("原题目已不存在"));
    }
    if user.role == "student" && resource.status != "approved" {
        return Err(ApiError::not_found("原题目已不存在"));
    }
    Ok(resource)
}

fn parse_details(detail_json: &str) -> Vec<Value> {
    serde_json::from_str::<Vec<Value>>(detail_json).unwrap_or_default()
}

async fn load_history_index(
    pool: &sqlx::SqlitePool,
    user_id: i64,
    filter_item_id: Option<i64>,
) -> ApiResult<HashMap<i64, Vec<HistoryEntry>>> {
    #[derive(sqlx::FromRow)]
    struct AttemptRow {
        id: i64,
        score: f64,
        total: f64,
        detail_json: String,
        created_at: String,
    }
    let attempts = sqlx::query_as::<_, AttemptRow>(
        "SELECT id, score, total, detail_json, created_at FROM assessment_attempts WHERE user_id = ? ORDER BY id DESC",
    )
    .bind(user_id)
    .fetch_all(pool)
    .await?;
    let mut index: HashMap<i64, Vec<HistoryEntry>> = HashMap::new();
    for attempt in attempts {
        for detail in parse_details(&attempt.detail_json) {
            let Some(item_id) = detail.get("quiz_item_id").and_then(|v| v.as_i64()) else {
                continue;
            };
            if let Some(filter) = filter_item_id {
                if item_id != filter {
                    continue;
                }
            }
            index.entry(item_id).or_default().push(HistoryEntry {
                attempt_id: attempt.id,
                created_at: attempt.created_at.clone(),
                attempt_score: attempt.score,
                attempt_total: attempt.total,
                detail,
            });
        }
    }
    Ok(index)
}

fn detail_brief(detail: &Value) -> Value {
    json!({
        "answer": detail.get("answer").and_then(|v| v.as_str()).unwrap_or(""),
        "score": detail.get("score").cloned().unwrap_or(Value::Null),
        "correct": detail.get("correct").and_then(|v| v.as_bool()).unwrap_or(false),
        "feedback": detail.get("feedback").and_then(|v| v.as_str()).unwrap_or(""),
        "matched_points": detail.get("matched_points").cloned().unwrap_or_else(|| json!([])),
        "missing_points": detail.get("missing_points").cloned().unwrap_or_else(|| json!([])),
        "degraded": detail.get("degraded").and_then(|v| v.as_bool()).unwrap_or(false),
    })
}

fn history_item(entry: &HistoryEntry) -> Value {
    let detail = &entry.detail;
    let score = detail.get("score").and_then(|v| v.as_f64());
    let correct = detail
        .get("correct")
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    let fully_correct = correct && score.map(|s| s >= FULL_SCORE_RATIO).unwrap_or(false);
    json!({
        "attempt_id": entry.attempt_id,
        "created_at": entry.created_at,
        "answer": detail.get("answer").and_then(|v| v.as_str()).unwrap_or(""),
        "score": detail.get("score").cloned().unwrap_or(json!(0.0)),
        "correct": correct,
        "fully_correct": fully_correct,
        "matched_points": detail.get("matched_points").cloned().unwrap_or_else(|| json!([])),
        "missing_points": detail.get("missing_points").cloned().unwrap_or_else(|| json!([])),
        "feedback": detail.get("feedback").and_then(|v| v.as_str()).unwrap_or(""),
        "explanation": detail.get("explanation").and_then(|v| v.as_str()).unwrap_or(""),
        "degraded": detail.get("degraded").and_then(|v| v.as_bool()).unwrap_or(false),
        "attempt_score": entry.attempt_score,
        "attempt_total": entry.attempt_total,
    })
}

fn parse_time_bound(value: &str, end: bool) -> Result<DateTime<Utc>, ApiError> {
    let text = value.trim();
    if text.len() == 10 {
        let date = NaiveDate::parse_from_str(text, "%Y-%m-%d")
            .map_err(|_| ApiError::unprocessable("时间筛选格式无效"))?;
        let datetime = if end {
            date.and_hms_milli_opt(23, 59, 59, 999)
        } else {
            date.and_hms_opt(0, 0, 0)
        }
        .ok_or_else(|| ApiError::unprocessable("时间筛选格式无效"))?;
        return Ok(Utc.from_utc_datetime(&datetime));
    }
    DateTime::parse_from_rfc3339(text)
        .map(|dt| dt.with_timezone(&Utc))
        .map_err(|_| ApiError::unprocessable("时间筛选格式无效"))
}

#[derive(Deserialize)]
struct ListQuery {
    course_uuid: Option<String>,
    kp_id: Option<i64>,
    question_type: Option<String>,
    review_status: Option<String>,
    wrong_since: Option<String>,
    wrong_until: Option<String>,
    sort: Option<String>,
}

async fn build_list(state: &AppState, user: &AuthUser, params: &ListQuery) -> ApiResult<Value> {
    let sort = params.sort.clone().unwrap_or_else(|| "recent".to_string());
    if !matches!(sort.as_str(), "recent" | "wrong_count" | "status") {
        return Err(ApiError::unprocessable(
            "sort 必须是 recent、wrong_count 或 status",
        ));
    }
    if let Some(status) = &params.review_status {
        if !matches!(status.as_str(), "new" | "reviewing" | "mastered") {
            return Err(ApiError::unprocessable("review_status 无效"));
        }
    }
    let since = match &params.wrong_since {
        Some(v) if !v.trim().is_empty() => Some(parse_time_bound(v, false)?),
        _ => None,
    };
    let until = match &params.wrong_until {
        Some(v) if !v.trim().is_empty() => Some(parse_time_bound(v, true)?),
        _ => None,
    };

    let rows = sqlx::query_as::<_, WrongRow>(
        "SELECT id, user_id, quiz_item_id, status, error_count, correct_streak, \
                last_wrong_at, last_practiced_at, created_at, updated_at \
         FROM wrong_questions WHERE user_id = ? ORDER BY id DESC",
    )
    .bind(user.id)
    .fetch_all(&state.db)
    .await?;
    let item_ids: BTreeSet<i64> = rows.iter().map(|r| r.quiz_item_id).collect();
    let mut items: HashMap<i64, QuizItemRow> = HashMap::new();
    for item_id in &item_ids {
        if let Some(item) = fetch_quiz_item(&state.db, *item_id).await? {
            items.insert(*item_id, item);
        }
    }
    let history_index = load_history_index(&state.db, user.id, None).await?;
    let mut point_cache: HashMap<i64, Option<KpRow>> = HashMap::new();
    let mut course_cache: HashMap<i64, Option<Course>> = HashMap::new();
    let mut resource_cache: HashMap<i64, Option<ResourceInfo>> = HashMap::new();

    let mut enriched: Vec<(WrongRow, Value)> = Vec::new();
    let mut course_options: BTreeMap<String, String> = BTreeMap::new();
    let mut kp_options: BTreeMap<i64, Value> = BTreeMap::new();
    let mut question_types: BTreeSet<String> = BTreeSet::new();

    for row in rows {
        let Some(item) = items.get(&row.quiz_item_id) else {
            continue;
        };
        let mut course: Option<Course> = None;
        let mut resource: Option<ResourceInfo> = None;
        if let Some(rid) = item.resource_id {
            if !resource_cache.contains_key(&rid) {
                let info = fetch_resource_info(&state.db, rid).await?;
                resource_cache.insert(rid, info);
            }
            resource = resource_cache.get(&rid).cloned().flatten();
            if let Some(res) = &resource {
                if !course_cache.contains_key(&res.course_id) {
                    let c = fetch_course_by_id(&state.db, res.course_id).await?;
                    course_cache.insert(res.course_id, c);
                }
                course = course_cache.get(&res.course_id).cloned().flatten();
            }
        }
        let point = if let Some(kp_id) = item.kp_id {
            if !point_cache.contains_key(&kp_id) {
                let p = get_point_row(&state.db, kp_id).await?;
                point_cache.insert(kp_id, p);
            }
            point_cache.get(&kp_id).cloned().flatten()
        } else {
            None
        };
        if course.is_none() {
            if let Some(p) = &point {
                if !course_cache.contains_key(&p.course_id) {
                    let c = fetch_course_by_id(&state.db, p.course_id).await?;
                    course_cache.insert(p.course_id, c);
                }
                course = course_cache.get(&p.course_id).cloned().flatten();
            }
        }
        let _ = resource;
        let history = history_index
            .get(&row.quiz_item_id)
            .cloned()
            .unwrap_or_default();
        let latest = history.first();
        if let Some(c) = &course {
            course_options.insert(c.course_uuid.clone(), c.name.clone());
        }
        if let Some(p) = &point {
            kp_options.insert(
                p.id,
                json!({"kp_id": p.id, "title": p.title, "code": p.code}),
            );
        }
        question_types.insert(item.question_type.clone());
        let latest_detail = latest.map(|e| &e.detail);
        let item_payload = json!({
            "id": row.id,
            "quiz_item_id": row.quiz_item_id,
            "stem": item.stem,
            "question_type": item.question_type,
            "options": item.options(),
            "course_uuid": course.as_ref().map(|c| c.course_uuid.clone()).unwrap_or_default(),
            "course_name": course.as_ref().map(|c| c.name.clone()).unwrap_or_default(),
            "kp_id": point.as_ref().map(|p| p.id),
            "kp_title": point.as_ref().map(|p| p.title.clone()).unwrap_or_default(),
            "kp_code": point.as_ref().map(|p| p.code.clone()).unwrap_or_default(),
            "chapter_no": point.as_ref().map(|p| p.chapter_no),
            "wrong_count": row.error_count,
            "consecutive_correct_count": row.correct_streak,
            "review_status": row.status,
            "first_wrong_at": row.created_at,
            "last_wrong_at": row.last_wrong_at,
            "last_reviewed_at": row.last_practiced_at,
            "mastered_at": if row.status == "mastered" { row.last_practiced_at.clone() } else { None },
            "latest_attempt_id": latest.map(|e| e.attempt_id),
            "latest_answer": latest_detail.and_then(|d| d.get("answer")).and_then(|v| v.as_str()).unwrap_or(""),
            "latest_score": latest_detail.and_then(|d| d.get("score")).cloned().unwrap_or(Value::Null),
            "latest_correct": latest_detail.and_then(|d| d.get("correct")).and_then(|v| v.as_bool()).unwrap_or(false),
            "latest_feedback": latest_detail.and_then(|d| d.get("feedback")).and_then(|v| v.as_str()).unwrap_or(""),
            "latest_matched_points": latest_detail.and_then(|d| d.get("matched_points")).cloned().unwrap_or_else(|| json!([])),
            "latest_missing_points": latest_detail.and_then(|d| d.get("missing_points")).cloned().unwrap_or_else(|| json!([])),
        });
        enriched.push((row, item_payload));
    }

    let stats = json!({
        "total": enriched.len(),
        "new": enriched.iter().filter(|(r, _)| r.status == "new").count(),
        "reviewing": enriched.iter().filter(|(r, _)| r.status == "reviewing").count(),
        "mastered": enriched.iter().filter(|(r, _)| r.status == "mastered").count(),
        "knowledge_point_count": enriched
            .iter()
            .filter_map(|(_, v)| v.get("kp_id").and_then(|x| x.as_i64()))
            .collect::<BTreeSet<_>>()
            .len(),
    });
    let mut kp_list: Vec<Value> = kp_options.into_values().collect();
    kp_list.sort_by(|a, b| {
        let ac = a["code"].as_str().unwrap_or("");
        let bc = b["code"].as_str().unwrap_or("");
        ac.cmp(bc).then_with(|| {
            let at = a["title"].as_str().unwrap_or("");
            let bt = b["title"].as_str().unwrap_or("");
            at.cmp(bt)
        })
    });
    let mut course_list: Vec<Value> = course_options
        .iter()
        .map(|(uuid, name)| json!({"course_uuid": uuid, "course_name": name}))
        .collect();
    course_list.sort_by(|a, b| {
        a["course_name"]
            .as_str()
            .unwrap_or("")
            .cmp(b["course_name"].as_str().unwrap_or(""))
    });
    let filters = json!({
        "courses": course_list,
        "knowledge_points": kp_list,
        "question_types": question_types.into_iter().collect::<Vec<_>>(),
    });

    let mut filtered: Vec<(WrongRow, Value)> = Vec::new();
    for (row, payload) in enriched {
        if let Some(course_uuid) = &params.course_uuid {
            if !course_uuid.trim().is_empty()
                && payload["course_uuid"].as_str().unwrap_or("") != course_uuid
            {
                continue;
            }
        }
        if let Some(kp_id) = params.kp_id {
            if payload["kp_id"].as_i64() != Some(kp_id) {
                continue;
            }
        }
        if let Some(qt) = &params.question_type {
            if !qt.is_empty() && payload["question_type"].as_str().unwrap_or("") != qt {
                continue;
            }
        }
        if let Some(rs) = &params.review_status {
            if !rs.is_empty() && payload["review_status"].as_str().unwrap_or("") != rs {
                continue;
            }
        }
        if since.is_some() || until.is_some() {
            if let Ok(dt) = DateTime::parse_from_rfc3339(&row.last_wrong_at) {
                let dt = dt.with_timezone(&Utc);
                if let Some(since) = since {
                    if dt < since {
                        continue;
                    }
                }
                if let Some(until) = until {
                    if dt > until {
                        continue;
                    }
                }
            }
        }
        filtered.push((row, payload));
    }
    match sort.as_str() {
        "wrong_count" => filtered.sort_by(|a, b| {
            b.0.error_count
                .cmp(&a.0.error_count)
                .then_with(|| b.0.id.cmp(&a.0.id))
        }),
        "status" => {
            let order = |status: &str| match status {
                "new" => 0,
                "reviewing" => 1,
                "mastered" => 2,
                _ => 9,
            };
            filtered.sort_by(|a, b| {
                order(&a.0.status)
                    .cmp(&order(&b.0.status))
                    .then_with(|| b.0.id.cmp(&a.0.id))
            });
        }
        _ => filtered.sort_by(|a, b| {
            b.0.last_wrong_at
                .cmp(&a.0.last_wrong_at)
                .then_with(|| b.0.id.cmp(&a.0.id))
        }),
    }
    let items_payload: Vec<Value> = filtered.into_iter().map(|(_, v)| v).collect();
    Ok(json!({
        "count": items_payload.len(),
        "stats": stats,
        "filters": filters,
        "items": items_payload,
    }))
}

async fn list_wrong_questions(
    State(state): State<AppState>,
    user: AuthUser,
    Query(params): Query<ListQuery>,
) -> ApiResult<Json<Value>> {
    Ok(Json(build_list(&state, &user, &params).await?))
}

async fn wrong_questions_stats(
    State(state): State<AppState>,
    user: AuthUser,
) -> ApiResult<Json<Value>> {
    let params = ListQuery {
        course_uuid: None,
        kp_id: None,
        question_type: None,
        review_status: None,
        wrong_since: None,
        wrong_until: None,
        sort: None,
    };
    let data = build_list(&state, &user, &params).await?;
    Ok(Json(
        json!({"stats": data["stats"], "filters": data["filters"]}),
    ))
}

async fn wrong_question_detail(
    State(state): State<AppState>,
    user: AuthUser,
    Path(wrong_id): Path<i64>,
) -> ApiResult<Json<Value>> {
    let row = fetch_wrong_row(&state.db, wrong_id)
        .await?
        .ok_or_else(|| ApiError::not_found("错题记录不存在"))?;
    if row.user_id != user.id {
        return Err(ApiError::forbidden("无权访问其他学生的错题本"));
    }
    let item = fetch_quiz_item(&state.db, row.quiz_item_id)
        .await?
        .ok_or_else(|| ApiError::not_found("原题目已不存在"))?;
    let resource = ensure_item_readable(&state.db, &user, &item).await?;
    let course = fetch_course_by_id(&state.db, resource.course_id).await?;
    let point = match item.kp_id {
        Some(kp_id) => get_point_row(&state.db, kp_id).await?,
        None => None,
    };
    let history_index = load_history_index(&state.db, user.id, Some(item.id)).await?;
    let history = history_index.get(&item.id).cloned().unwrap_or_default();
    // 最近一次“未完整答对”的作答作为最近错误记录；没有错误记录时回退到最近一次作答
    let latest_wrong = history
        .iter()
        .find(|entry| {
            let correct = entry
                .detail
                .get("correct")
                .and_then(|v| v.as_bool())
                .unwrap_or(false);
            let score = entry
                .detail
                .get("score")
                .and_then(|v| v.as_f64())
                .unwrap_or(0.0);
            !(correct && score >= FULL_SCORE_RATIO)
        })
        .or_else(|| history.first());
    let latest_detail = latest_wrong
        .map(|e| e.detail.clone())
        .unwrap_or_else(|| json!({}));
    let history_payload: Vec<Value> = history.iter().map(history_item).collect();

    let mut excerpts: Vec<Value> = Vec::new();
    if let Some(p) = &point {
        #[derive(sqlx::FromRow)]
        struct ChunkRow {
            title: String,
            content: String,
        }
        let chunks = sqlx::query_as::<_, ChunkRow>(
            "SELECT kc.title AS title, kc.content AS content \
             FROM knowledge_chunks kc JOIN chunk_knowledge_points ckp ON ckp.chunk_id = kc.id \
             WHERE ckp.kp_id = ? AND ckp.relation_type = 'core' \
               AND kc.status = 'published' AND kc.quality_status = 'approved' \
             ORDER BY ckp.order_index ASC, ckp.chunk_id ASC LIMIT 3",
        )
        .bind(p.id)
        .fetch_all(&state.db)
        .await?;
        for chunk in chunks {
            excerpts.push(json!({
                "title": if chunk.title.trim().is_empty() { "知识点内容" } else { chunk.title.as_str() },
                "excerpt": chunk.content.chars().take(500).collect::<String>(),
            }));
        }
    }

    let state_fields = state_payload(&row);
    let mut payload = state_fields.as_object().cloned().unwrap_or_default();
    payload.insert(
        "question".into(),
        json!({
            "quiz_item_id": item.id,
            "stem": item.stem,
            "question_type": item.question_type,
            "options": item.options(),
            "difficulty": item.difficulty,
            "correct_answer": item.answer,
            "reference_answer": item.answer,
            "explanation": item.explanation,
            "rubric": [],
            "resource_id": item.resource_id,
        }),
    );
    payload.insert(
        "course".into(),
        json!({
            "course_uuid": course.as_ref().map(|c| c.course_uuid.clone()).unwrap_or_default(),
            "course_name": course.as_ref().map(|c| c.name.clone()).unwrap_or_default(),
        }),
    );
    payload.insert(
        "knowledge_point".into(),
        json!({
            "kp_id": point.as_ref().map(|p| p.id),
            "kp_code": point.as_ref().map(|p| p.code.clone()).unwrap_or_default(),
            "kp_title": point.as_ref().map(|p| p.title.clone()).unwrap_or_default(),
            "chapter_no": point.as_ref().map(|p| p.chapter_no),
        }),
    );
    payload.insert(
        "latest_wrong_attempt_id".into(),
        json!(latest_wrong.map(|e| e.attempt_id)),
    );
    payload.insert("latest_wrong".into(), detail_brief(&latest_detail));
    payload.insert("history".into(), json!(history_payload));
    payload.insert("knowledge_excerpts".into(), json!(excerpts));
    Ok(Json(Value::Object(payload)))
}

async fn wrong_question_attempts(
    State(state): State<AppState>,
    user: AuthUser,
    Path(wrong_id): Path<i64>,
) -> ApiResult<Json<Value>> {
    let row = fetch_wrong_row(&state.db, wrong_id)
        .await?
        .ok_or_else(|| ApiError::not_found("错题记录不存在"))?;
    if row.user_id != user.id {
        return Err(ApiError::forbidden("无权访问其他学生的错题本"));
    }
    let history_index = load_history_index(&state.db, user.id, Some(row.quiz_item_id)).await?;
    let history = history_index
        .get(&row.quiz_item_id)
        .cloned()
        .unwrap_or_default();
    let history_payload: Vec<Value> = history.iter().map(history_item).collect();
    Ok(Json(json!({
        "wrong_question_id": row.id,
        "quiz_item_id": row.quiz_item_id,
        "history": history_payload,
    })))
}

#[derive(Deserialize)]
struct PracticeRequest {
    #[serde(default)]
    answer: String,
}

async fn practice_wrong_question(
    State(state): State<AppState>,
    user: AuthUser,
    Path(wrong_id): Path<i64>,
    ApiJson(payload): ApiJson<PracticeRequest>,
) -> ApiResult<Json<Value>> {
    if payload.answer.chars().count() > 4000 {
        return Err(ApiError::unprocessable("答案长度不能超过 4000 字"));
    }
    let row = fetch_wrong_row(&state.db, wrong_id)
        .await?
        .ok_or_else(|| ApiError::not_found("错题记录不存在"))?;
    if row.user_id != user.id {
        return Err(ApiError::forbidden("无权访问其他学生的错题本"));
    }
    let item = fetch_quiz_item(&state.db, row.quiz_item_id)
        .await?
        .ok_or_else(|| ApiError::not_found("原题目已不存在"))?;
    let resource = ensure_item_readable(&state.db, &user, &item).await?;
    let course = fetch_course_by_id(&state.db, resource.course_id)
        .await?
        .ok_or_else(|| ApiError::not_found("原题目已不存在"))?;
    let answers = vec![AnswerInput {
        quiz_item_id: item.id,
        answer: payload.answer,
    }];
    let mut result =
        run_assessment(&state, &user, &course, None, &answers, "practice", true).await?;
    let updated = fetch_wrong_row(&state.db, wrong_id)
        .await?
        .ok_or_else(|| ApiError::not_found("错题记录不存在"))?;
    if let Some(obj) = result.as_object_mut() {
        obj.insert("wrong_question".into(), state_payload(&updated));
    }
    Ok(Json(result))
}

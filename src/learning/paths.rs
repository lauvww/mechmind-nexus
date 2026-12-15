use std::collections::{HashMap, HashSet};
use std::time::Instant;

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
use crate::learning::progress::{
    complete_progress_on, ordered_points, KpRow, ProgressRow, WEAK_MASTERY,
};

const DEFAULT_STEP_MINUTES: i64 = 35;

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/paths/generate", post(generate_path))
        .route("/paths/current", get(current_path))
        .route("/paths", get(list_paths))
        .route("/paths/steps/{step_id}/complete", post(complete_step))
}

#[derive(Debug, Clone, FromRow)]
pub(crate) struct PathRow {
    pub id: i64,
    pub user_id: i64,
    pub course_id: i64,
    pub goal: String,
    pub rationale: String,
    pub status: String,
    pub degraded: bool,
    pub created_at: String,
    #[allow(dead_code)]
    pub updated_at: String,
}

#[derive(Debug, FromRow)]
struct StepRow {
    id: i64,
    order_index: i64,
    kp_id: i64,
    kp_code: String,
    kp_title: String,
    action: String,
    est_minutes: i64,
    reason: String,
    resource_id: Option<i64>,
    status: String,
    completed_at: Option<String>,
}

fn step_payload(row: &StepRow) -> Value {
    json!({
        "id": row.id,
        "order_index": row.order_index,
        "kp_id": row.kp_id,
        "kp_code": row.kp_code,
        "kp_title": row.kp_title,
        "action": row.action,
        "est_minutes": row.est_minutes,
        "reason": row.reason,
        "resource_id": row.resource_id,
        "status": row.status,
        "completed_at": row.completed_at,
    })
}

async fn course_uuid_for_id(pool: &SqlitePool, course_id: i64) -> ApiResult<String> {
    let row: Option<(String,)> = sqlx::query_as("SELECT course_uuid FROM courses WHERE id = ?")
        .bind(course_id)
        .fetch_optional(pool)
        .await?;
    Ok(row.map(|(v,)| v).unwrap_or_default())
}

pub(crate) async fn load_path_payload(
    pool: &SqlitePool,
    path: &PathRow,
    course_uuid: &str,
) -> ApiResult<Value> {
    let steps = sqlx::query_as::<_, StepRow>(
        "SELECT s.id, s.order_index, s.kp_id, COALESCE(kp.code, '') AS kp_code, \
                COALESCE(kp.title, '') AS kp_title, s.action, s.est_minutes, s.reason, \
                s.resource_id, s.status, s.completed_at \
         FROM learning_path_steps s LEFT JOIN knowledge_points kp ON kp.id = s.kp_id \
         WHERE s.path_id = ? ORDER BY s.order_index ASC, s.id ASC",
    )
    .bind(path.id)
    .fetch_all(pool)
    .await?;
    let completed_steps = steps.iter().filter(|s| s.status == "completed").count();
    let total_steps = steps.len();
    let payload_steps: Vec<Value> = steps.iter().map(step_payload).collect();
    Ok(json!({
        "id": path.id,
        "user_id": path.user_id,
        "course_uuid": course_uuid,
        "goal": path.goal,
        "rationale": path.rationale,
        "status": path.status,
        "degraded": path.degraded,
        "created_at": path.created_at,
        "steps": payload_steps,
        "completed_steps": completed_steps,
        "total_steps": total_steps,
    }))
}

pub(crate) async fn active_path_for_course(
    pool: &SqlitePool,
    user_id: i64,
    course: &Course,
) -> ApiResult<Option<Value>> {
    let mut path = sqlx::query_as::<_, PathRow>(
        "SELECT id, user_id, course_id, goal, rationale, status, \
                CAST(degraded AS INTEGER) != 0 AS degraded, created_at, updated_at \
         FROM learning_paths WHERE user_id = ? AND course_id = ? AND status = 'active' \
         ORDER BY id DESC LIMIT 1",
    )
    .bind(user_id)
    .bind(course.id)
    .fetch_optional(pool)
    .await?;
    if path.is_none() {
        path = sqlx::query_as::<_, PathRow>(
            "SELECT id, user_id, course_id, goal, rationale, status, \
                    CAST(degraded AS INTEGER) != 0 AS degraded, created_at, updated_at \
             FROM learning_paths WHERE user_id = ? AND course_id = ? AND status = 'completed' \
             ORDER BY id DESC LIMIT 1",
        )
        .bind(user_id)
        .bind(course.id)
        .fetch_optional(pool)
        .await?;
    }
    let Some(path) = path else { return Ok(None) };
    let mut payload = load_path_payload(pool, &path, &course.course_uuid).await?;
    let next_step = payload
        .get("steps")
        .and_then(|v| v.as_array())
        .and_then(|steps| steps.iter().find(|s| s["status"] != "completed").cloned())
        .unwrap_or(Value::Null);
    if let Some(obj) = payload.as_object_mut() {
        obj.insert("next_step".into(), next_step);
    }
    Ok(Some(payload))
}

#[derive(Deserialize)]
struct PathGenerateRequest {
    course_uuid: Option<String>,
    goal: Option<String>,
}

struct PlanStep {
    kp_id: i64,
    action: String,
    est_minutes: i64,
    reason: String,
}

struct RulePlan {
    goal: String,
    rationale: String,
    steps: Vec<PlanStep>,
}

fn goal_matches(title: &str, goal_text: &str, goal_terms: &[String], generic: &[&str]) -> bool {
    if goal_text.is_empty() || title.is_empty() {
        return false;
    }
    if title.contains(goal_text) || goal_text.contains(title) {
        return true;
    }
    if goal_terms.iter().any(|term| title.contains(term.as_str())) {
        return true;
    }
    let chars: Vec<char> = title.chars().collect();
    if chars.len() >= 2 {
        for pair in chars.windows(2) {
            let text: String = pair.iter().collect();
            if !generic.contains(&text.as_str()) && goal_text.contains(&text) {
                return true;
            }
        }
    }
    false
}

fn build_rule_plan(
    points: &[KpRow],
    mastery: &HashMap<i64, f64>,
    progress: &HashMap<i64, ProgressRow>,
    prereqs: &HashMap<i64, Vec<i64>>,
    profile_dims: &Value,
    goal: &str,
) -> RulePlan {
    let weakness_text = match profile_dims.get("weaknesses") {
        Some(Value::Array(items)) => items
            .iter()
            .filter_map(|v| v.as_str())
            .collect::<Vec<_>>()
            .join(" "),
        Some(Value::String(s)) => s.clone(),
        _ => String::new(),
    };
    let mut goal_text = goal.trim().to_string();
    if goal_text.is_empty() {
        if let Some(value) = profile_dims.get("goal") {
            match value {
                Value::String(s) => goal_text = s.trim().to_string(),
                Value::Array(items) => {
                    goal_text = items
                        .iter()
                        .filter_map(|v| v.as_str())
                        .collect::<Vec<_>>()
                        .join(" ");
                }
                _ => {}
            }
        }
    }
    let goal_terms: Vec<String> = goal_text
        .split(|c: char| c.is_whitespace() || matches!(c, ',' | '，' | '、' | ';' | '；' | '/'))
        .filter(|term| term.chars().count() >= 2)
        .map(|term| term.to_string())
        .collect();
    let generic = [
        "机构", "传动", "设计", "机械", "原理", "零件", "系统", "分析", "计算", "方法", "概述",
        "绪论",
    ];
    let point_ids: HashSet<i64> = points.iter().map(|p| p.id).collect();

    let mut ordered: Vec<&KpRow> = points.iter().collect();
    ordered.sort_by(|a, b| {
        let a_weak =
            if !weakness_text.is_empty() && !a.title.is_empty() && weakness_text.contains(&a.title)
            {
                0
            } else {
                1
            };
        let b_weak =
            if !weakness_text.is_empty() && !b.title.is_empty() && weakness_text.contains(&b.title)
            {
                0
            } else {
                1
            };
        let a_goal = if goal_matches(&a.title, &goal_text, &goal_terms, &generic) {
            0
        } else {
            1
        };
        let b_goal = if goal_matches(&b.title, &goal_text, &goal_terms, &generic) {
            0
        } else {
            1
        };
        let a_prog = match progress.get(&a.id).map(|r| r.status.as_str()) {
            Some("in_progress") => 0,
            Some("completed") => 2,
            _ => 1,
        };
        let b_prog = match progress.get(&b.id).map(|r| r.status.as_str()) {
            Some("in_progress") => 0,
            Some("completed") => 2,
            _ => 1,
        };
        let a_mastery = mastery.get(&a.id).copied().unwrap_or(0.0);
        let b_mastery = mastery.get(&b.id).copied().unwrap_or(0.0);
        let a_unmet = prereqs
            .get(&a.id)
            .map(|list| {
                list.iter().any(|src| {
                    point_ids.contains(src)
                        && progress.get(src).map(|r| r.status.as_str()) != Some("completed")
                })
            })
            .unwrap_or(false) as i32;
        let b_unmet = prereqs
            .get(&b.id)
            .map(|list| {
                list.iter().any(|src| {
                    point_ids.contains(src)
                        && progress.get(src).map(|r| r.status.as_str()) != Some("completed")
                })
            })
            .unwrap_or(false) as i32;
        (a_weak, a_goal, a_prog, a_unmet)
            .cmp(&(b_weak, b_goal, b_prog, b_unmet))
            .then_with(|| {
                a_mastery
                    .partial_cmp(&b_mastery)
                    .unwrap_or(std::cmp::Ordering::Equal)
            })
            .then_with(|| a.sort_order.cmp(&b.sort_order))
            .then_with(|| a.id.cmp(&b.id))
    });

    let mut steps: Vec<PlanStep> = Vec::new();
    for point in ordered {
        if steps.len() >= 12 {
            break;
        }
        let score = mastery.get(&point.id).copied();
        if let Some(s) = score {
            if s >= 0.8 {
                continue;
            }
        }
        let progress_status = progress.get(&point.id).map(|r| r.status.as_str());
        let (action, reason) = match score {
            Some(s) if s >= WEAK_MASTERY => {
                ("review", format!("当前掌握度 {s:.2}，需巩固提升，安排复习"))
            }
            Some(s) if s > 0.0 => (
                "practice",
                format!("当前掌握度 {s:.2}，属于薄弱环节，安排练习"),
            ),
            Some(s) => ("learn", format!("当前掌握度 {s:.2}，从基础开始学习")),
            None if progress_status == Some("completed") => (
                "review",
                "已完成本章且暂无掌握度记录，安排复习巩固".to_string(),
            ),
            None if progress_status == Some("in_progress") => {
                ("learn", "上次学到这一章，继续完成学习".to_string())
            }
            None => ("learn", "尚未学习，按课程顺序推进".to_string()),
        };
        let mut reason = reason;
        if let Some(list) = prereqs.get(&point.id) {
            let unmet: Vec<&KpRow> = list
                .iter()
                .filter(|src| {
                    point_ids.contains(src)
                        && progress.get(src).map(|r| r.status.as_str()) != Some("completed")
                })
                .filter_map(|src| points.iter().find(|p| p.id == *src))
                .collect();
            if !unmet.is_empty() {
                let names: Vec<String> = unmet.iter().map(|p| p.title.clone()).collect();
                reason.push_str(&format!("；建议先完成前置章节：{}", names.join("、")));
            }
        }
        steps.push(PlanStep {
            kp_id: point.id,
            action: action.to_string(),
            est_minutes: DEFAULT_STEP_MINUTES,
            reason: reason.chars().take(500).collect(),
        });
    }

    if steps.len() < 2 {
        let first = &points[0];
        let last = &points[points.len() - 1];
        steps = vec![
            PlanStep {
                kp_id: first.id,
                action: "review".into(),
                est_minutes: 20,
                reason: "整体掌握良好，安排一次系统复习".into(),
            },
            PlanStep {
                kp_id: last.id,
                action: "assess".into(),
                est_minutes: 30,
                reason: "通过测评确认掌握度是否稳定".into(),
            },
        ];
    }

    let plan_goal = if goal.trim().is_empty() {
        format!(
            "完成《{}》等 {} 个知识点的学习与巩固",
            points[0].title,
            steps.len()
        )
    } else {
        goal.trim().chars().take(500).collect()
    };
    RulePlan {
        goal: plan_goal,
        rationale: "根据学习进度、掌握度、前置知识与画像安排，优先补齐薄弱环节。".into(),
        steps,
    }
}

async fn load_prereq_map(pool: &SqlitePool, course_id: i64) -> ApiResult<HashMap<i64, Vec<i64>>> {
    let rows: Vec<(i64, i64)> = sqlx::query_as(
        "SELECT r.target_kp_id, r.source_kp_id FROM knowledge_point_relations r \
         JOIN knowledge_points t ON t.id = r.target_kp_id \
         JOIN knowledge_points s ON s.id = r.source_kp_id \
         WHERE r.relation_type = 'prerequisite' AND t.course_id = ? AND s.course_id = ?",
    )
    .bind(course_id)
    .bind(course_id)
    .fetch_all(pool)
    .await?;
    let mut map: HashMap<i64, Vec<i64>> = HashMap::new();
    for (target, source) in rows {
        map.entry(target).or_default().push(source);
    }
    Ok(map)
}

async fn generate_path(
    State(state): State<AppState>,
    user: AuthUser,
    ApiJson(payload): ApiJson<PathGenerateRequest>,
) -> ApiResult<Json<Value>> {
    let course_uuid = payload.course_uuid.unwrap_or_default().trim().to_string();
    if course_uuid.is_empty() {
        return Err(ApiError::unprocessable("course_uuid 必填"));
    }
    let goal = payload.goal.unwrap_or_default();
    if goal.chars().count() > 500 {
        return Err(ApiError::unprocessable("goal 最多 500 字"));
    }
    let course = get_course_by_uuid(&state.db, &course_uuid).await?;
    ensure_course_visible(&state.db, &user, &course).await?;

    let started = Instant::now();
    let now = now_iso();
    let run_res = sqlx::query(
        "INSERT INTO agent_runs(user_id, run_type, status, question, created_at) VALUES (?, 'path', 'running', ?, ?)",
    )
    .bind(user.id)
    .bind(&goal)
    .bind(&now)
    .execute(&state.db)
    .await?;
    let run_id = run_res.last_insert_rowid();

    let points = ordered_points(&state.db, &user, &course).await?;
    if points.is_empty() {
        let finished = now_iso();
        sqlx::query(
            "UPDATE agent_runs SET status = 'error', error = ?, elapsed_ms = ?, completed_at = ? WHERE id = ?",
        )
        .bind("课程没有知识点")
        .bind(started.elapsed().as_millis() as i64)
        .bind(&finished)
        .bind(run_id)
        .execute(&state.db)
        .await?;
        return Ok(Json(json!({
            "path": null,
            "path_id": null,
            "degraded": false,
            "reason": "该课程还没有知识点，请先创建知识点",
            "run_id": run_id,
            "trace": [],
        })));
    }

    let mastery_rows =
        crate::learning::progress::load_mastery_rows(&state.db, user.id, course.id).await?;
    let mastery: HashMap<i64, f64> = mastery_rows
        .into_iter()
        .map(|r| (r.kp_id, r.mastery))
        .collect();
    let progress =
        crate::learning::progress::load_progress_map(&state.db, user.id, course.id).await?;
    let profile_dims: Value = {
        let row: Option<(String,)> =
            sqlx::query_as("SELECT dimensions_json FROM learning_profiles WHERE user_id = ?")
                .bind(user.id)
                .fetch_optional(&state.db)
                .await?;
        row.and_then(|(s,)| serde_json::from_str(&s).ok())
            .unwrap_or_else(|| json!({}))
    };
    let prereqs = load_prereq_map(&state.db, course.id).await?;
    let plan = build_rule_plan(&points, &mastery, &progress, &prereqs, &profile_dims, &goal);

    let mut tx = state.db.begin().await?;
    sqlx::query("UPDATE learning_paths SET status = 'archived', updated_at = ? WHERE user_id = ? AND course_id = ? AND status = 'active'")
        .bind(&now)
        .bind(user.id)
        .bind(course.id)
        .execute(&mut *tx)
        .await?;
    let path_res = sqlx::query(
        "INSERT INTO learning_paths(user_id, course_id, goal, rationale, status, degraded, created_at, updated_at) \
         VALUES (?, ?, ?, ?, 'active', 1, ?, ?)",
    )
    .bind(user.id)
    .bind(course.id)
    .bind(&plan.goal)
    .bind(&plan.rationale)
    .bind(&now)
    .bind(&now)
    .execute(&mut *tx)
    .await?;
    let path_id = path_res.last_insert_rowid();
    let mut steps_payload: Vec<Value> = Vec::new();
    for (index, step) in plan.steps.iter().enumerate() {
        let order_index = index as i64 + 1;
        let res = sqlx::query(
            "INSERT INTO learning_path_steps(path_id, order_index, kp_id, action, est_minutes, resource_id, status, completed_at, reason) \
             VALUES (?, ?, ?, ?, ?, NULL, 'pending', NULL, ?)",
        )
        .bind(path_id)
        .bind(order_index)
        .bind(step.kp_id)
        .bind(&step.action)
        .bind(step.est_minutes)
        .bind(&step.reason)
        .execute(&mut *tx)
        .await?;
        let point = points.iter().find(|p| p.id == step.kp_id);
        steps_payload.push(json!({
            "id": res.last_insert_rowid(),
            "order_index": order_index,
            "kp_id": step.kp_id,
            "kp_code": point.map(|p| p.code.clone()).unwrap_or_default(),
            "kp_title": point.map(|p| p.title.clone()).unwrap_or_default(),
            "action": step.action,
            "est_minutes": step.est_minutes,
            "reason": step.reason,
            "resource_id": null,
            "status": "pending",
            "completed_at": null,
        }));
    }
    tx.commit().await?;

    let finished = now_iso();
    let elapsed_ms = started.elapsed().as_millis() as i64;
    sqlx::query(
        "UPDATE agent_runs SET status = 'completed', answer = ?, elapsed_ms = ?, completed_at = ? WHERE id = ?",
    )
    .bind(&plan.goal)
    .bind(elapsed_ms)
    .bind(&finished)
    .bind(run_id)
    .execute(&state.db)
    .await?;

    let total_steps = steps_payload.len();
    Ok(Json(json!({
        "path_id": path_id,
        "goal": plan.goal,
        "rationale": plan.rationale,
        "degraded": true,
        "steps": steps_payload,
        "completed_steps": 0,
        "total_steps": total_steps,
        "run_id": run_id,
        "trace": [],
    })))
}

#[derive(Deserialize)]
struct CurrentQuery {
    course_uuid: Option<String>,
}

async fn current_path(
    State(state): State<AppState>,
    user: AuthUser,
    Query(params): Query<CurrentQuery>,
) -> ApiResult<Json<Value>> {
    let course_uuid = params.course_uuid.filter(|v| !v.trim().is_empty());
    let path = sqlx::query_as::<_, PathRow>(
        "SELECT lp.id, lp.user_id, lp.course_id, lp.goal, lp.rationale, lp.status, \
                CAST(lp.degraded AS INTEGER) != 0 AS degraded, lp.created_at, lp.updated_at \
         FROM learning_paths lp JOIN courses c ON c.id = lp.course_id \
         WHERE lp.user_id = ? AND (? IS NULL OR c.course_uuid = ?) \
         ORDER BY lp.id DESC LIMIT 1",
    )
    .bind(user.id)
    .bind(&course_uuid)
    .bind(&course_uuid)
    .fetch_optional(&state.db)
    .await?;
    let Some(path) = path else {
        return Ok(Json(json!({"exists": false, "path": null})));
    };
    let uuid = course_uuid_for_id(&state.db, path.course_id).await?;
    let payload = load_path_payload(&state.db, &path, &uuid).await?;
    Ok(Json(json!({"exists": true, "path": payload})))
}

#[derive(Deserialize)]
struct ListQuery {
    course_uuid: Option<String>,
    limit: Option<i64>,
}

async fn list_paths(
    State(state): State<AppState>,
    user: AuthUser,
    Query(params): Query<ListQuery>,
) -> ApiResult<Json<Value>> {
    let limit = params.limit.unwrap_or(20);
    if !(1..=100).contains(&limit) {
        return Err(ApiError::unprocessable("limit 必须在 1~100 之间"));
    }
    let course_uuid = params.course_uuid.filter(|v| !v.trim().is_empty());
    let rows = sqlx::query_as::<_, PathRow>(
        "SELECT lp.id, lp.user_id, lp.course_id, lp.goal, lp.rationale, lp.status, \
                CAST(lp.degraded AS INTEGER) != 0 AS degraded, lp.created_at, lp.updated_at \
         FROM learning_paths lp JOIN courses c ON c.id = lp.course_id \
         WHERE lp.user_id = ? AND (? IS NULL OR c.course_uuid = ?) \
         ORDER BY lp.id DESC LIMIT ?",
    )
    .bind(user.id)
    .bind(&course_uuid)
    .bind(&course_uuid)
    .bind(limit)
    .fetch_all(&state.db)
    .await?;
    let mut paths = Vec::new();
    for row in &rows {
        let uuid = course_uuid_for_id(&state.db, row.course_id).await?;
        paths.push(load_path_payload(&state.db, row, &uuid).await?);
    }
    Ok(Json(json!({"count": paths.len(), "paths": paths})))
}

#[derive(FromRow)]
struct StepActionRow {
    id: i64,
    path_id: i64,
    kp_id: i64,
    status: String,
    completed_at: Option<String>,
}

async fn complete_step(
    State(state): State<AppState>,
    user: AuthUser,
    Path(step_id): Path<i64>,
) -> ApiResult<Json<Value>> {
    let step = sqlx::query_as::<_, StepActionRow>(
        "SELECT id, path_id, kp_id, status, completed_at FROM learning_path_steps WHERE id = ?",
    )
    .bind(step_id)
    .fetch_optional(&state.db)
    .await?
    .ok_or_else(|| ApiError::not_found("路径步骤不存在"))?;
    let path = sqlx::query_as::<_, PathRow>(
        "SELECT id, user_id, course_id, goal, rationale, status, \
                CAST(degraded AS INTEGER) != 0 AS degraded, created_at, updated_at \
         FROM learning_paths WHERE id = ?",
    )
    .bind(step.path_id)
    .fetch_optional(&state.db)
    .await?;
    let Some(path) = path else {
        return Err(ApiError::forbidden("只能操作自己的学习路径"));
    };
    if path.user_id != user.id {
        return Err(ApiError::forbidden("只能操作自己的学习路径"));
    }
    if path.status != "active" {
        return Err(ApiError::conflict("该学习路径已结束，不能继续完成步骤"));
    }
    let point = sqlx::query_as::<_, KpRow>(
        "SELECT id, course_id, code, title, chapter_no, sort_order, group_label, status FROM knowledge_points WHERE id = ?",
    )
    .bind(step.kp_id)
    .fetch_optional(&state.db)
    .await?
    .ok_or_else(|| ApiError::not_found("路径步骤对应的章节不存在"))?;
    let course = sqlx::query_as::<_, Course>(
        "SELECT id, course_uuid, name, category, description, sort_order, status, owner_id, created_at, updated_at FROM courses WHERE id = ?",
    )
    .bind(point.course_id)
    .fetch_optional(&state.db)
    .await?
    .ok_or_else(|| ApiError::not_found("路径步骤对应的章节不存在"))?;
    if point.status != "published" && !can_edit_course(&state.db, &user, &course).await? {
        return Err(ApiError::not_found("路径步骤对应的章节已下架"));
    }
    ensure_course_visible(&state.db, &user, &course).await?;

    if step.status == "completed" {
        let (pending_count,): (i64,) = sqlx::query_as(
            "SELECT COUNT(*) FROM learning_path_steps WHERE path_id = ? AND status != 'completed'",
        )
        .bind(path.id)
        .fetch_one(&state.db)
        .await?;
        return Ok(Json(json!({
            "step_id": step.id,
            "status": step.status,
            "completed_at": step.completed_at,
            "path_status": path.status,
            "pending_steps": pending_count,
        })));
    }

    let now = now_iso();
    let mut tx = state.db.begin().await?;
    sqlx::query(
        "UPDATE learning_path_steps SET status = 'completed', completed_at = ? WHERE id = ?",
    )
    .bind(&now)
    .bind(step.id)
    .execute(&mut *tx)
    .await?;
    let (pending_count,): (i64,) = sqlx::query_as(
        "SELECT COUNT(*) FROM learning_path_steps WHERE path_id = ? AND status != 'completed'",
    )
    .bind(path.id)
    .fetch_one(&mut *tx)
    .await?;
    let mut path_status = path.status.clone();
    if pending_count == 0 {
        sqlx::query("UPDATE learning_paths SET status = 'completed', updated_at = ? WHERE id = ? AND status = 'active'")
            .bind(&now)
            .bind(path.id)
            .execute(&mut *tx)
            .await?;
        path_status = "completed".into();
    }
    complete_progress_on(&mut *tx, user.id, step.kp_id, &now).await?;
    tx.commit().await?;
    Ok(Json(json!({
        "step_id": step.id,
        "status": "completed",
        "completed_at": now,
        "path_status": path_status,
        "pending_steps": pending_count,
    })))
}

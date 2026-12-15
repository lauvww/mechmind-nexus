pub mod attempts;
pub mod builtins;
pub mod config;
mod grading;

use std::path::Path as FsPath;

use axum::extract::{Path, Query, State};
use axum::http::StatusCode;
use axum::routing::{get, post};
use axum::{Json, Router};
use serde::Deserialize;
use serde_json::{json, Map, Value};
use sqlx::SqlitePool;

use crate::app::AppState;
use crate::assets::{asset_manifest, asset_visible_to, load_asset_by_id};
use crate::auth::tokens::AuthUser;
use crate::courses::can_edit_course;
use crate::courses::Course;
use crate::error::{ApiError, ApiJson, ApiResult};
use crate::experiments::config::{
    config_for_student, is_difficulty, is_experiment_type, normalize_config,
    validate_experiment_config, ValidationReport,
};

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/experiments/catalog", get(list_catalog))
        .route("/experiments/manage", get(list_manage))
        .route("/experiments/validate-config", post(validate_config))
        .route("/experiments/my/attempts", get(attempts::my_attempts))
        .route(
            "/experiments/attempts/{attempt_id}",
            get(attempts::get_attempt).patch(attempts::save_progress),
        )
        .route(
            "/experiments/attempts/{attempt_id}/result",
            get(attempts::get_result),
        )
        .route(
            "/experiments/attempts/{attempt_id}/observations",
            post(attempts::add_observation),
        )
        .route(
            "/experiments/attempts/{attempt_id}/submit",
            post(attempts::submit_attempt),
        )
        .route(
            "/experiments/{experiment_id}/attempts",
            get(attempts::list_experiment_attempts).post(attempts::create_attempt),
        )
        .route(
            "/experiments/{experiment_id}/preview",
            get(preview_experiment),
        )
        .route(
            "/experiments/{experiment_id}/publish",
            post(publish_experiment),
        )
        .route(
            "/experiments/{experiment_id}/offline",
            post(offline_experiment),
        )
        .route("/experiments", post(create_experiment))
        .route(
            "/experiments/{experiment_id}",
            get(get_experiment).patch(update_experiment),
        )
}

#[derive(Debug, Clone, sqlx::FromRow)]
pub struct ExperimentRow {
    pub id: i64,
    pub asset_id: i64,
    pub title: String,
    pub description: String,
    pub experiment_type: String,
    pub difficulty: String,
    pub config_version: i64,
    pub config_json: String,
    pub status: String,
    pub created_by: Option<i64>,
    pub created_at: String,
    pub updated_at: String,
    pub published_at: Option<String>,
}

const EXPERIMENT_SELECT: &str = "SELECT id, asset_id, title, description, experiment_type, difficulty, \
    config_version, config_json, status, created_by, created_at, updated_at, published_at FROM experiments";

pub async fn load_experiment(pool: &SqlitePool, experiment_id: i64) -> ApiResult<ExperimentRow> {
    let sql = format!("{EXPERIMENT_SELECT} WHERE id = ?");
    sqlx::query_as::<_, ExperimentRow>(&sql)
        .bind(experiment_id)
        .fetch_optional(pool)
        .await?
        .ok_or_else(|| ApiError::not_found("实验不存在"))
}

pub fn can_manage_experiment(exp: &ExperimentRow, user: &AuthUser) -> bool {
    if user.is_admin() {
        return true;
    }
    user.role == "teacher" && exp.created_by == Some(user.id)
}

pub async fn experiment_consumable(
    pool: &SqlitePool,
    exp: &ExperimentRow,
    user: &AuthUser,
) -> ApiResult<bool> {
    if exp.status != "published" {
        return Ok(false);
    }
    let asset = match load_asset_by_id(pool, exp.asset_id).await {
        Ok(asset) => asset,
        Err(err) if err.status == StatusCode::NOT_FOUND => return Ok(false),
        Err(err) => return Err(err),
    };
    if asset.status != "published" {
        return Ok(false);
    }
    if let Some(course_id) = asset.course_id {
        let course: Option<Course> = sqlx::query_as(
            "SELECT id, course_uuid, name, category, description, sort_order, status, owner_id, created_at, updated_at FROM courses WHERE id = ?",
        )
        .bind(course_id)
        .fetch_optional(pool)
        .await?;
        let Some(course) = course else {
            return Ok(false);
        };
        if course.status != "published" && !can_edit_course(pool, user, &course).await? {
            return Ok(false);
        }
    }
    Ok(true)
}

pub async fn experiment_knowledge_points(
    pool: &SqlitePool,
    experiment_id: i64,
    include_unpublished: bool,
) -> ApiResult<Vec<Value>> {
    let rows: Vec<(
        i64,
        String,
        String,
        i64,
        i64,
        String,
        String,
        String,
        String,
        i64,
    )> = sqlx::query_as(
        "SELECT kp.id, kp.title, kp.code, kp.chapter_no, kp.course_id, c.course_uuid, c.name, \
         kp.status, c.status, ekp.display_order \
         FROM experiment_knowledge_points ekp \
         JOIN knowledge_points kp ON kp.id = ekp.kp_id \
         JOIN courses c ON c.id = kp.course_id \
         WHERE ekp.experiment_id = ? \
         ORDER BY ekp.display_order ASC, kp.id ASC",
    )
    .bind(experiment_id)
    .fetch_all(pool)
    .await?;
    let mut result: Vec<Value> = Vec::new();
    for (
        id,
        title,
        code,
        chapter_no,
        course_id,
        course_uuid,
        course_name,
        kp_status,
        course_status,
        _order,
    ) in rows
    {
        if !include_unpublished && (kp_status != "published" || course_status != "published") {
            continue;
        }
        let is_primary = result.is_empty();
        result.push(json!({
            "id": id,
            "title": title,
            "code": code,
            "chapter_no": chapter_no,
            "course_id": course_id,
            "course_uuid": course_uuid,
            "course_name": course_name,
            "is_primary": is_primary,
        }));
    }
    Ok(result)
}

fn parse_config_object(raw: &str) -> Value {
    serde_json::from_str::<Value>(raw)
        .ok()
        .filter(|v| v.is_object())
        .unwrap_or_else(|| json!({}))
}

fn difficulty_label(difficulty: &str) -> &'static str {
    match difficulty {
        "intermediate" => "进阶",
        "advanced" => "综合",
        _ => "基础",
    }
}

pub async fn experiment_payload(
    pool: &SqlitePool,
    exp: &ExperimentRow,
    viewer: &AuthUser,
    _detail: bool,
    include_manifest: bool,
    full_config: bool,
    attempt_counts: Option<(i64, i64)>,
) -> ApiResult<Value> {
    let asset = match load_asset_by_id(pool, exp.asset_id).await {
        Ok(asset) => Some(asset),
        Err(err) if err.status == StatusCode::NOT_FOUND => None,
        Err(err) => return Err(err),
    };
    let config = parse_config_object(&exp.config_json);
    let exposed_config = if full_config {
        config.clone()
    } else {
        config_for_student(&config)
    };
    let manager = can_manage_experiment(exp, viewer);
    let kps = experiment_knowledge_points(pool, exp.id, manager).await?;
    let creator_name: String = match exp.created_by {
        Some(id) => {
            let row: Option<(String, String)> =
                sqlx::query_as("SELECT username, email FROM users WHERE id = ?")
                    .bind(id)
                    .fetch_optional(pool)
                    .await?;
            row.map(|(name, email)| if name.is_empty() { email } else { name })
                .unwrap_or_default()
        }
        None => String::new(),
    };
    let difficulty = if !exp.difficulty.trim().is_empty() {
        exp.difficulty.clone()
    } else {
        config
            .get("difficulty")
            .and_then(|v| v.as_str())
            .unwrap_or("basic")
            .to_string()
    };
    let goal = exposed_config
        .get("guide")
        .and_then(|v| v.get("goal"))
        .and_then(|v| v.as_str())
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| exp.description.clone());
    let motion_system = exposed_config
        .get("model_binding")
        .and_then(|v| v.get("motion_system"))
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let parameter_count = exposed_config
        .get("parameters")
        .and_then(|v| v.as_array())
        .map(|a| a.len())
        .unwrap_or(0);
    let output_count = exposed_config
        .get("outputs")
        .and_then(|v| v.as_array())
        .map(|a| a.len())
        .unwrap_or(0);
    let mut payload = json!({
        "id": exp.id,
        "asset_id": exp.asset_id,
        "asset_name": asset.as_ref().map(|a| a.name.clone()).unwrap_or_default(),
        "asset_glb_path": asset.as_ref().map(|a| a.glb_path.clone()).unwrap_or_default(),
        "asset_status": asset.as_ref().map(|a| a.status.clone()).unwrap_or_default(),
        "asset_has_manifest": asset.as_ref().map(|a| !asset_manifest(a).as_object().map(|m| m.is_empty()).unwrap_or(true)).unwrap_or(false),
        "title": exp.title,
        "description": exp.description,
        "experiment_type": exp.experiment_type,
        "difficulty": difficulty,
        "difficulty_label": difficulty_label(&difficulty),
        "config_version": exp.config_version,
        "status": exp.status,
        "created_by": exp.created_by,
        "creator_name": creator_name,
        "can_edit": manager,
        "knowledge_points": kps,
        "created_at": exp.created_at,
        "updated_at": exp.updated_at,
        "published_at": exp.published_at,
        "goal": goal,
        "motion_system": motion_system,
        "parameter_count": parameter_count,
        "output_count": output_count,
        "config": exposed_config,
    });
    if let Some((total, submitted)) = attempt_counts {
        payload["attempt_count"] = json!(total);
        payload["submitted_count"] = json!(submitted);
    }
    if include_manifest {
        if let Some(asset) = asset.as_ref() {
            let manifest = asset_manifest(asset);
            let dimensions = manifest
                .get("dimensions_mm")
                .cloned()
                .unwrap_or(Value::Null);
            payload["asset"] = json!({
                "id": asset.id,
                "name": asset.name,
                "glb_path": asset.glb_path.clone(),
                "manifest": manifest,
                "dimensions_mm": dimensions,
                "status": asset.status,
            });
        } else {
            payload["asset"] = json!({
                "id": null,
                "name": "",
                "glb_path": "",
                "manifest": {},
                "dimensions_mm": null,
                "status": "",
            });
        }
    }
    Ok(payload)
}

pub(crate) async fn validate_config_for_asset(
    pool: &SqlitePool,
    assets_dir: &FsPath,
    config_value: &Value,
    asset_id: i64,
    require_ready: bool,
) -> ApiResult<Value> {
    let asset = match load_asset_by_id(pool, asset_id).await {
        Ok(asset) => asset,
        Err(err) if err.status == StatusCode::NOT_FOUND => {
            return Ok(json!({
                "valid": false,
                "errors": ["关联三维资产不存在"],
                "warnings": [],
                "stats": {},
            }));
        }
        Err(err) => return Err(err),
    };
    let manifest = asset_manifest(&asset);
    let glb_path = asset.glb_path.clone();
    let mut report: ValidationReport = validate_experiment_config(
        config_value,
        &manifest,
        Some(asset.id),
        Some(&asset.status),
        &glb_path,
        require_ready,
    );
    if require_ready && !glb_path.trim().is_empty() {
        match crate::assets::validate_glb_path_in(assets_dir, &glb_path) {
            Ok(()) => {}
            Err(message) => report.errors.push(message),
        }
    }
    report.valid = report.errors.is_empty();
    Ok(serde_json::to_value(report).unwrap_or_else(
        |_| json!({"valid": false, "errors": ["校验结果序列化失败"], "warnings": [], "stats": {}}),
    ))
}

fn report_errors(report: &Value) -> Vec<String> {
    report
        .get("errors")
        .and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|v| v.as_str().map(|s| s.to_string()))
                .collect()
        })
        .unwrap_or_default()
}

async fn normalize_kp_ids(
    pool: &SqlitePool,
    raw: Option<&Value>,
    user: &AuthUser,
) -> ApiResult<Vec<i64>> {
    let Some(raw) = raw else {
        return Ok(Vec::new());
    };
    if raw.is_null() {
        return Ok(Vec::new());
    }
    let Some(items) = raw.as_array() else {
        return Err(ApiError::unprocessable("knowledge_point_ids 必须是数组"));
    };
    let mut cleaned: Vec<i64> = Vec::new();
    for item in items {
        let kp_id = match item {
            Value::Number(n) => n
                .as_i64()
                .ok_or_else(|| ApiError::unprocessable("知识点编号无效"))?,
            Value::String(s) => s
                .trim()
                .parse::<i64>()
                .map_err(|_| ApiError::unprocessable("知识点编号无效"))?,
            _ => return Err(ApiError::unprocessable("知识点编号无效")),
        };
        if cleaned.contains(&kp_id) {
            continue;
        }
        let kp_row: Option<(i64,)> =
            sqlx::query_as("SELECT course_id FROM knowledge_points WHERE id = ?")
                .bind(kp_id)
                .fetch_optional(pool)
                .await?;
        let Some((course_id,)) = kp_row else {
            return Err(ApiError::unprocessable(format!("知识点不存在：{kp_id}")));
        };
        let course: Option<Course> = sqlx::query_as(
            "SELECT id, course_uuid, name, category, description, sort_order, status, owner_id, created_at, updated_at FROM courses WHERE id = ?",
        )
        .bind(course_id)
        .fetch_optional(pool)
        .await?;
        let Some(course) = course else {
            return Err(ApiError::unprocessable(format!(
                "知识点所属课程不存在：{kp_id}"
            )));
        };
        if !can_edit_course(pool, user, &course).await? {
            return Err(ApiError::forbidden("无权维护该知识点所属课程"));
        }
        cleaned.push(kp_id);
    }
    if cleaned.len() > 10 {
        return Err(ApiError::unprocessable("关联知识点不能超过 10 个"));
    }
    Ok(cleaned)
}

async fn set_experiment_kps(
    pool: &SqlitePool,
    experiment_id: i64,
    kp_ids: &[i64],
) -> ApiResult<()> {
    let existing: Vec<(i64,)> =
        sqlx::query_as("SELECT kp_id FROM experiment_knowledge_points WHERE experiment_id = ?")
            .bind(experiment_id)
            .fetch_all(pool)
            .await?;
    for (kp_id,) in existing {
        if !kp_ids.contains(&kp_id) {
            sqlx::query(
                "DELETE FROM experiment_knowledge_points WHERE experiment_id = ? AND kp_id = ?",
            )
            .bind(experiment_id)
            .bind(kp_id)
            .execute(pool)
            .await?;
        }
    }
    let existing_links: Vec<(i64,)> =
        sqlx::query_as("SELECT kp_id FROM kp_experiment_links WHERE experiment_id = ?")
            .bind(experiment_id)
            .fetch_all(pool)
            .await?;
    for (kp_id,) in existing_links {
        if !kp_ids.contains(&kp_id) {
            sqlx::query("DELETE FROM kp_experiment_links WHERE experiment_id = ? AND kp_id = ?")
                .bind(experiment_id)
                .bind(kp_id)
                .execute(pool)
                .await?;
        }
    }
    for (index, kp_id) in kp_ids.iter().enumerate() {
        let order = ((index + 1) * 10) as i64;
        sqlx::query(
            "INSERT INTO experiment_knowledge_points(experiment_id, kp_id, display_order, learning_note) \
             VALUES (?, ?, ?, '') ON CONFLICT(experiment_id, kp_id) DO UPDATE SET display_order = excluded.display_order",
        )
        .bind(experiment_id)
        .bind(kp_id)
        .bind(order)
        .execute(pool)
        .await?;
        sqlx::query(
            "INSERT INTO kp_experiment_links(kp_id, experiment_id, display_order, learning_note) \
             VALUES (?, ?, ?, '') ON CONFLICT(kp_id, experiment_id) DO UPDATE SET display_order = excluded.display_order",
        )
        .bind(kp_id)
        .bind(experiment_id)
        .bind(order)
        .execute(pool)
        .await?;
    }
    Ok(())
}

fn extract_config_input<'a>(obj: &'a Map<String, Value>) -> Option<&'a Value> {
    if let Some(v) = obj.get("config") {
        if !v.is_null() {
            return Some(v);
        }
    }
    if let Some(v) = obj.get("config_json") {
        if !v.is_null() {
            return Some(v);
        }
    }
    None
}

fn extract_difficulty(obj: &Map<String, Value>, config: &Value) -> Result<String, ApiError> {
    let difficulty = obj
        .get("difficulty")
        .and_then(|v| v.as_str())
        .or_else(|| config.get("difficulty").and_then(|v| v.as_str()))
        .unwrap_or("basic")
        .to_string();
    if !is_difficulty(&difficulty) {
        return Err(ApiError::unprocessable(
            "difficulty 必须是 basic/intermediate/advanced",
        ));
    }
    Ok(difficulty)
}

// ---------------------------------------------------------------------------
// Catalog / manage
// ---------------------------------------------------------------------------

#[derive(Deserialize)]
struct CatalogQuery {
    course_uuid: Option<String>,
    knowledge_point_id: Option<i64>,
    experiment_type: Option<String>,
    difficulty: Option<String>,
    keyword: Option<String>,
}

async fn list_catalog(
    State(state): State<AppState>,
    user: AuthUser,
    Query(params): Query<CatalogQuery>,
) -> ApiResult<Json<Value>> {
    let sql =
        format!("{EXPERIMENT_SELECT} WHERE status = 'published' ORDER BY updated_at DESC, id DESC");
    let rows = sqlx::query_as::<_, ExperimentRow>(&sql)
        .fetch_all(&state.db)
        .await?;
    let mut result: Vec<Value> = Vec::new();
    for exp in rows {
        if !experiment_consumable(&state.db, &exp, &user).await? {
            continue;
        }
        let config = parse_config_object(&exp.config_json);
        let difficulty = if !exp.difficulty.trim().is_empty() {
            exp.difficulty.clone()
        } else {
            config
                .get("difficulty")
                .and_then(|v| v.as_str())
                .unwrap_or("basic")
                .to_string()
        };
        if let Some(filter) = params.difficulty.as_deref().filter(|s| !s.is_empty()) {
            if difficulty != filter {
                continue;
            }
        }
        if let Some(filter) = params.experiment_type.as_deref().filter(|s| !s.is_empty()) {
            if exp.experiment_type != filter {
                continue;
            }
        }
        let (total, submitted): (i64, i64) = sqlx::query_as(
            "SELECT COUNT(*), COALESCE(SUM(CASE WHEN status = 'submitted' THEN 1 ELSE 0 END), 0) \
             FROM experiment_attempts WHERE experiment_id = ? AND user_id = ?",
        )
        .bind(exp.id)
        .bind(user.id)
        .fetch_one(&state.db)
        .await?;
        let mut payload = experiment_payload(
            &state.db,
            &exp,
            &user,
            false,
            false,
            false,
            Some((total, submitted)),
        )
        .await?;
        let kps = payload
            .get("knowledge_points")
            .and_then(|v| v.as_array())
            .cloned()
            .unwrap_or_default();
        if let Some(course_uuid) = params.course_uuid.as_deref().filter(|s| !s.is_empty()) {
            if !kps
                .iter()
                .any(|kp| kp.get("course_uuid").and_then(|v| v.as_str()) == Some(course_uuid))
            {
                continue;
            }
        }
        if let Some(kp_id) = params.knowledge_point_id {
            if !kps
                .iter()
                .any(|kp| kp.get("id").and_then(|v| v.as_i64()) == Some(kp_id))
            {
                continue;
            }
        }
        if let Some(keyword) = params
            .keyword
            .as_deref()
            .map(|s| s.trim())
            .filter(|s| !s.is_empty())
        {
            let needle = keyword.to_lowercase();
            let mut haystack = vec![
                payload
                    .get("title")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string(),
                payload
                    .get("description")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string(),
                payload
                    .get("goal")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string(),
                payload
                    .get("asset_name")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string(),
            ];
            for kp in &kps {
                haystack.push(
                    kp.get("title")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_string(),
                );
                haystack.push(
                    kp.get("course_name")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_string(),
                );
            }
            let joined = haystack.join(" ").to_lowercase();
            if !joined.contains(&needle) {
                continue;
            }
        }
        let latest = attempts::latest_attempt_brief(&state.db, user.id, exp.id).await?;
        payload["my_latest_attempt"] = latest.unwrap_or(Value::Null);
        result.push(payload);
    }
    Ok(Json(json!({"count": result.len(), "experiments": result})))
}

#[derive(Deserialize)]
struct ManageQuery {
    status: Option<String>,
}

async fn list_manage(
    State(state): State<AppState>,
    user: AuthUser,
    Query(params): Query<ManageQuery>,
) -> ApiResult<Json<Value>> {
    user.require_teacher()?;
    if let Some(status) = params.status.as_deref().filter(|s| !s.is_empty()) {
        if !matches!(status, "draft" | "published" | "offline") {
            return Err(ApiError::unprocessable("实验状态无效"));
        }
    }
    let is_admin = user.is_admin();
    let sql = format!(
        "{EXPERIMENT_SELECT} WHERE (? = 1 OR created_by = ?) AND (? IS NULL OR status = ?) \
         ORDER BY updated_at DESC, id DESC"
    );
    let rows = sqlx::query_as::<_, ExperimentRow>(&sql)
        .bind(if is_admin { 1i64 } else { 0i64 })
        .bind(user.id)
        .bind(params.status.clone().filter(|s| !s.is_empty()))
        .bind(params.status.clone().filter(|s| !s.is_empty()))
        .fetch_all(&state.db)
        .await?;
    let mut result = Vec::new();
    for exp in rows {
        let (total, submitted): (i64, i64) = sqlx::query_as(
            "SELECT COUNT(*), COALESCE(SUM(CASE WHEN status = 'submitted' THEN 1 ELSE 0 END), 0) \
             FROM experiment_attempts WHERE experiment_id = ?",
        )
        .bind(exp.id)
        .fetch_one(&state.db)
        .await?;
        let payload = experiment_payload(
            &state.db,
            &exp,
            &user,
            false,
            false,
            true,
            Some((total, submitted)),
        )
        .await?;
        result.push(payload);
    }
    Ok(Json(json!({"count": result.len(), "experiments": result})))
}

// ---------------------------------------------------------------------------
// Validate / create / update / preview / publish / offline
// ---------------------------------------------------------------------------

async fn validate_config(
    State(state): State<AppState>,
    user: AuthUser,
    ApiJson(payload): ApiJson<Value>,
) -> ApiResult<Json<Value>> {
    user.require_teacher()?;
    let obj = payload
        .as_object()
        .ok_or_else(|| ApiError::unprocessable("请求体必须是 JSON 对象"))?;
    let asset_id = obj
        .get("asset_id")
        .and_then(|v| v.as_i64())
        .filter(|v| *v >= 1)
        .ok_or_else(|| ApiError::unprocessable("asset_id 必填"))?;
    let experiment_type = obj
        .get("experiment_type")
        .and_then(|v| v.as_str())
        .filter(|s| is_experiment_type(s))
        .ok_or_else(|| ApiError::unprocessable("实验类型无效"))?;
    let config_value = extract_config_input(obj)
        .filter(|v| v.is_object())
        .ok_or_else(|| ApiError::unprocessable("实验配置必须是 JSON 对象"))?;
    let difficulty = extract_difficulty(obj, config_value)?;
    let asset = match load_asset_by_id(&state.db, asset_id).await {
        Ok(asset) => asset,
        Err(err) if err.status == StatusCode::NOT_FOUND => {
            return Ok(Json(json!({
                "valid": false,
                "errors": ["关联三维资产不存在"],
                "warnings": [],
                "stats": {},
            })));
        }
        Err(err) => return Err(err),
    };
    if !asset_visible_to(&state.db, &user, &asset).await? {
        return Err(ApiError::not_found("三维资产不存在"));
    }
    let normalized = normalize_config(asset_id, experiment_type, &difficulty, config_value)
        .map_err(ApiError::unprocessable)?;
    let report = validate_config_for_asset(
        &state.db,
        &state.config.assets_dir,
        &normalized,
        asset_id,
        true,
    )
    .await?;
    Ok(Json(report))
}

async fn create_experiment(
    State(state): State<AppState>,
    user: AuthUser,
    ApiJson(payload): ApiJson<Value>,
) -> ApiResult<Json<Value>> {
    user.require_teacher()?;
    let obj = payload
        .as_object()
        .ok_or_else(|| ApiError::unprocessable("请求体必须是 JSON 对象"))?;
    let asset_id = obj
        .get("asset_id")
        .and_then(|v| v.as_i64())
        .filter(|v| *v >= 1)
        .ok_or_else(|| ApiError::unprocessable("asset_id 必填"))?;
    let title = obj
        .get("title")
        .and_then(|v| v.as_str())
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .ok_or_else(|| ApiError::unprocessable("实验名称不能为空"))?;
    if title.chars().count() > 300 {
        return Err(ApiError::unprocessable("实验名称不能超过 300 字"));
    }
    let description = obj
        .get("description")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let experiment_type = obj
        .get("experiment_type")
        .and_then(|v| v.as_str())
        .filter(|s| is_experiment_type(s))
        .ok_or_else(|| ApiError::unprocessable("实验类型无效"))?;
    let config_value = extract_config_input(obj)
        .filter(|v| v.is_object())
        .ok_or_else(|| ApiError::unprocessable("实验配置必须是 JSON 对象"))?;
    let difficulty = extract_difficulty(obj, config_value)?;
    let asset = load_asset_by_id(&state.db, asset_id)
        .await
        .map_err(|_| ApiError::unprocessable("关联三维资产不存在"))?;
    if !user.is_admin() && asset.status != "published" && asset.owner_id != Some(user.id) {
        return Err(ApiError::forbidden("无权使用他人未发布的三维资产"));
    }
    let normalized = normalize_config(asset_id, experiment_type, &difficulty, config_value)
        .map_err(ApiError::unprocessable)?;
    let report = validate_config_for_asset(
        &state.db,
        &state.config.assets_dir,
        &normalized,
        asset_id,
        false,
    )
    .await?;
    let valid = report
        .get("valid")
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    if !valid {
        let errors = report_errors(&report);
        return Err(ApiError::unprocessable(errors.join("；")));
    }
    let kp_ids = normalize_kp_ids(&state.db, obj.get("knowledge_point_ids"), &user).await?;
    let now = crate::db::now_iso();
    let config_json = normalized.to_string();
    let res = sqlx::query(
        "INSERT INTO experiments(asset_id, title, description, experiment_type, difficulty, config_version, \
         config_json, status, created_by, created_at, updated_at) VALUES (?, ?, ?, ?, ?, 1, ?, 'draft', ?, ?, ?)",
    )
    .bind(asset_id)
    .bind(&title)
    .bind(&description)
    .bind(experiment_type)
    .bind(&difficulty)
    .bind(&config_json)
    .bind(user.id)
    .bind(&now)
    .bind(&now)
    .execute(&state.db)
    .await?;
    let experiment_id = res.last_insert_rowid();
    set_experiment_kps(&state.db, experiment_id, &kp_ids).await?;
    let exp = load_experiment(&state.db, experiment_id).await?;
    Ok(Json(
        experiment_payload(&state.db, &exp, &user, true, true, true, None).await?,
    ))
}

async fn update_experiment(
    State(state): State<AppState>,
    user: AuthUser,
    Path(experiment_id): Path<i64>,
    ApiJson(payload): ApiJson<Value>,
) -> ApiResult<Json<Value>> {
    let exp = load_experiment(&state.db, experiment_id).await?;
    if !can_manage_experiment(&exp, &user) {
        return Err(ApiError::forbidden("无权管理该实验（仅创建者或管理员）"));
    }
    let obj = payload
        .as_object()
        .ok_or_else(|| ApiError::unprocessable("请求体必须是 JSON 对象"))?;
    let mut asset_id = exp.asset_id;
    if let Some(v) = obj.get("asset_id") {
        if !v.is_null() {
            let new_asset_id = v
                .as_i64()
                .filter(|v| *v >= 1)
                .ok_or_else(|| ApiError::unprocessable("asset_id 无效"))?;
            let asset = load_asset_by_id(&state.db, new_asset_id)
                .await
                .map_err(|_| ApiError::unprocessable("关联三维资产不存在"))?;
            if !user.is_admin() && asset.status != "published" && asset.owner_id != Some(user.id) {
                return Err(ApiError::forbidden("无权使用他人未发布的三维资产"));
            }
            asset_id = new_asset_id;
        }
    }
    let mut title = exp.title.clone();
    if let Some(v) = obj.get("title") {
        if !v.is_null() {
            let Some(s) = v.as_str() else {
                return Err(ApiError::unprocessable("实验名称必须为字符串"));
            };
            let trimmed = s.trim();
            if trimmed.is_empty() {
                return Err(ApiError::unprocessable("实验名称不能为空"));
            }
            if trimmed.chars().count() > 300 {
                return Err(ApiError::unprocessable("实验名称不能超过 300 字"));
            }
            title = trimmed.to_string();
        }
    }
    let mut description = exp.description.clone();
    if let Some(v) = obj.get("description") {
        if !v.is_null() {
            let Some(s) = v.as_str() else {
                return Err(ApiError::unprocessable("description 必须为字符串"));
            };
            description = s.to_string();
        }
    }
    let mut experiment_type = exp.experiment_type.clone();
    if let Some(v) = obj.get("experiment_type") {
        if !v.is_null() {
            let Some(s) = v.as_str().filter(|s| is_experiment_type(s)) else {
                return Err(ApiError::unprocessable("实验类型无效"));
            };
            experiment_type = s.to_string();
        }
    }
    let old_config = parse_config_object(&exp.config_json);
    let config_input = extract_config_input(obj);
    let base_config = match config_input {
        Some(v) if v.is_object() => v.clone(),
        Some(_) => return Err(ApiError::unprocessable("实验配置必须是 JSON 对象")),
        None => old_config.clone(),
    };
    let difficulty = if let Some(v) = obj.get("difficulty").and_then(|v| v.as_str()) {
        if !is_difficulty(v) {
            return Err(ApiError::unprocessable(
                "difficulty 必须是 basic/intermediate/advanced",
            ));
        }
        v.to_string()
    } else if let Some(v) = base_config.get("difficulty").and_then(|v| v.as_str()) {
        if !is_difficulty(v) {
            return Err(ApiError::unprocessable(
                "difficulty 必须是 basic/intermediate/advanced",
            ));
        }
        if config_input.is_some() {
            v.to_string()
        } else if is_difficulty(&exp.difficulty) {
            exp.difficulty.clone()
        } else {
            v.to_string()
        }
    } else if is_difficulty(&exp.difficulty) {
        exp.difficulty.clone()
    } else {
        "basic".to_string()
    };
    let normalized = normalize_config(asset_id, &experiment_type, &difficulty, &base_config)
        .map_err(ApiError::unprocessable)?;
    let require_ready = exp.status == "published";
    let report = validate_config_for_asset(
        &state.db,
        &state.config.assets_dir,
        &normalized,
        asset_id,
        require_ready,
    )
    .await?;
    let valid = report
        .get("valid")
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    if !valid {
        let errors = report_errors(&report);
        return Err(ApiError::unprocessable(errors.join("；")));
    }
    let config_changed = normalized != old_config;
    let config_version = if config_changed {
        exp.config_version + 1
    } else {
        exp.config_version
    };
    let now = crate::db::now_iso();
    let config_json = normalized.to_string();
    sqlx::query(
        "UPDATE experiments SET asset_id = ?, title = ?, description = ?, experiment_type = ?, \
         difficulty = ?, config_version = ?, config_json = ?, updated_at = ? WHERE id = ?",
    )
    .bind(asset_id)
    .bind(&title)
    .bind(&description)
    .bind(&experiment_type)
    .bind(&difficulty)
    .bind(config_version)
    .bind(&config_json)
    .bind(&now)
    .bind(experiment_id)
    .execute(&state.db)
    .await?;
    if let Some(kp_raw) = obj.get("knowledge_point_ids") {
        if !kp_raw.is_null() {
            let kp_ids = normalize_kp_ids(&state.db, Some(kp_raw), &user).await?;
            set_experiment_kps(&state.db, experiment_id, &kp_ids).await?;
        }
    }
    let updated = load_experiment(&state.db, experiment_id).await?;
    Ok(Json(
        experiment_payload(&state.db, &updated, &user, true, true, true, None).await?,
    ))
}

async fn get_experiment(
    State(state): State<AppState>,
    user: AuthUser,
    Path(experiment_id): Path<i64>,
) -> ApiResult<Json<Value>> {
    let exp = load_experiment(&state.db, experiment_id).await?;
    let manager = can_manage_experiment(&exp, &user);
    if exp.status != "published" && !manager {
        return Err(ApiError::not_found("实验不存在或未发布"));
    }
    if !manager && !experiment_consumable(&state.db, &exp, &user).await? {
        return Err(ApiError::not_found("实验不存在或未发布"));
    }
    Ok(Json(
        experiment_payload(&state.db, &exp, &user, true, true, manager, None).await?,
    ))
}

async fn preview_experiment(
    State(state): State<AppState>,
    user: AuthUser,
    Path(experiment_id): Path<i64>,
) -> ApiResult<Json<Value>> {
    let exp = load_experiment(&state.db, experiment_id).await?;
    if !can_manage_experiment(&exp, &user) {
        return Err(ApiError::forbidden("无权管理该实验（仅创建者或管理员）"));
    }
    let old_config = parse_config_object(&exp.config_json);
    let difficulty = if is_difficulty(&exp.difficulty) {
        exp.difficulty.clone()
    } else {
        old_config
            .get("difficulty")
            .and_then(|v| v.as_str())
            .filter(|s| is_difficulty(s))
            .unwrap_or("basic")
            .to_string()
    };
    let normalized = normalize_config(exp.asset_id, &exp.experiment_type, &difficulty, &old_config)
        .map_err(ApiError::unprocessable)?;
    let report = validate_config_for_asset(
        &state.db,
        &state.config.assets_dir,
        &normalized,
        exp.asset_id,
        true,
    )
    .await?;
    let asset = load_asset_by_id(&state.db, exp.asset_id).await.ok();
    let manifest = asset
        .as_ref()
        .map(asset_manifest)
        .unwrap_or_else(|| json!({}));
    let payload = experiment_payload(&state.db, &exp, &user, true, true, true, None).await?;
    Ok(Json(json!({
        "experiment": payload,
        "validation": report,
        "asset_manifest": manifest,
    })))
}

async fn publish_experiment(
    State(state): State<AppState>,
    user: AuthUser,
    Path(experiment_id): Path<i64>,
) -> ApiResult<Json<Value>> {
    let exp = load_experiment(&state.db, experiment_id).await?;
    if !can_manage_experiment(&exp, &user) {
        return Err(ApiError::forbidden("无权管理该实验（仅创建者或管理员）"));
    }
    let old_config = parse_config_object(&exp.config_json);
    let difficulty = if is_difficulty(&exp.difficulty) {
        exp.difficulty.clone()
    } else {
        old_config
            .get("difficulty")
            .and_then(|v| v.as_str())
            .filter(|s| is_difficulty(s))
            .unwrap_or("basic")
            .to_string()
    };
    let normalized = normalize_config(exp.asset_id, &exp.experiment_type, &difficulty, &old_config)
        .map_err(ApiError::unprocessable)?;
    let report = validate_config_for_asset(
        &state.db,
        &state.config.assets_dir,
        &normalized,
        exp.asset_id,
        true,
    )
    .await?;
    let valid = report
        .get("valid")
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    if !valid {
        let errors = report_errors(&report);
        return Err(ApiError::unprocessable(errors.join("；")));
    }
    let now = crate::db::now_iso();
    let published_at = if exp.status != "published" {
        Some(now.clone())
    } else {
        exp.published_at.clone().or_else(|| Some(now.clone()))
    };
    let config_json = normalized.to_string();
    sqlx::query(
        "UPDATE experiments SET config_json = ?, status = 'published', published_at = ?, updated_at = ? WHERE id = ?",
    )
    .bind(&config_json)
    .bind(&published_at)
    .bind(&now)
    .bind(experiment_id)
    .execute(&state.db)
    .await?;
    let updated = load_experiment(&state.db, experiment_id).await?;
    let mut payload =
        experiment_payload(&state.db, &updated, &user, true, true, true, None).await?;
    payload["validation"] = report;
    Ok(Json(payload))
}

async fn offline_experiment(
    State(state): State<AppState>,
    user: AuthUser,
    Path(experiment_id): Path<i64>,
) -> ApiResult<Json<Value>> {
    let exp = load_experiment(&state.db, experiment_id).await?;
    if !can_manage_experiment(&exp, &user) {
        return Err(ApiError::forbidden("无权管理该实验（仅创建者或管理员）"));
    }
    if exp.status == "published" {
        let now = crate::db::now_iso();
        sqlx::query("UPDATE experiments SET status = 'offline', updated_at = ? WHERE id = ?")
            .bind(&now)
            .bind(experiment_id)
            .execute(&state.db)
            .await?;
    }
    let updated = load_experiment(&state.db, experiment_id).await?;
    Ok(Json(
        experiment_payload(&state.db, &updated, &user, true, true, true, None).await?,
    ))
}

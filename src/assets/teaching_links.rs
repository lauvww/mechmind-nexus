use std::collections::{BTreeMap, HashMap, HashSet};

use axum::extract::{Path, Query, State};
use axum::routing::{get, patch, post, put};
use axum::{Json, Router};
use serde::Deserialize;
use serde_json::{json, Map, Value};
use sqlx::SqlitePool;

use crate::app::AppState;
use crate::assets::manifest::{
    manifest_capabilities, manifest_node_labels, manifest_node_names, manifest_node_set,
};
use crate::assets::{can_edit_asset, load_asset_by_id, AssetRow};
use crate::auth::tokens::AuthUser;
use crate::courses::can_edit_course;
use crate::courses::points::{get_point, KnowledgePoint};
use crate::courses::{ensure_course_visible, Course};
use crate::error::{ApiError, ApiJson, ApiResult};

const MAX_NOTE_LENGTH: usize = 2000;
const MAX_NODE_NOTE_LENGTH: usize = 500;
const ROLE_RANK_PRIMARY: i64 = 0;
const ROLE_RANK_SUPPLEMENTARY: i64 = 1;
const ROLE_RANK_REFERENCE: i64 = 2;

pub fn router() -> Router<AppState> {
    Router::new()
        .route(
            "/knowledge-points/{kp_id}/teaching-resources",
            get(list_teaching_resources).post(create_link),
        )
        .route(
            "/knowledge-points/{kp_id}/teaching-resources/reorder",
            post(reorder_links).put(reorder_links),
        )
        .route(
            "/knowledge-points/{kp_id}/teaching-resources/{link_id}",
            patch(update_link).delete(delete_link),
        )
        .route(
            "/knowledge-points/{kp_id}/teaching-resources/{link_id}/primary",
            post(set_primary_link),
        )
        .route(
            "/knowledge-points/{kp_id}/teaching-resources/{link_id}/focus-nodes",
            put(set_focus_nodes),
        )
        .route(
            "/knowledge-points/{kp_id}/teaching-resources/{link_id}/node-notes",
            put(set_node_notes),
        )
        .route(
            "/knowledge-points/{kp_id}/teaching-experiments",
            get(list_experiments_for_kp).post(add_teaching_experiment),
        )
        .route(
            "/knowledge-points/{kp_id}/teaching-experiments/reorder",
            post(reorder_teaching_experiments).put(reorder_teaching_experiments),
        )
        .route(
            "/knowledge-points/{kp_id}/teaching-experiments/{experiment_id}",
            patch(update_teaching_experiment_link).delete(delete_teaching_experiment_link),
        )
        .route("/assets3d/{asset_id}/teaching-links", get(links_for_asset))
}

#[derive(Debug, Clone, sqlx::FromRow)]
struct LinkRow {
    id: i64,
    knowledge_point_id: i64,
    asset_id: i64,
    display_role: String,
    display_order: i64,
    focus_nodes_json: String,
    node_notes_json: String,
    learning_note: String,
    created_by: Option<i64>,
    created_at: String,
    updated_at: String,
}

#[derive(Debug, Clone, sqlx::FromRow)]
struct LinkWithAssetRow {
    id: i64,
    knowledge_point_id: i64,
    asset_id: i64,
    display_role: String,
    display_order: i64,
    focus_nodes_json: String,
    node_notes_json: String,
    learning_note: String,
    created_by: Option<i64>,
    created_at: String,
    updated_at: String,
    asset_name: String,
    asset_description: String,
    asset_course_id: Option<i64>,
    asset_category_id: Option<i64>,
    asset_manifest_json: String,
    asset_status: String,
    asset_owner_id: Option<i64>,
    asset_created_at: String,
    asset_updated_at: String,
    asset_course_uuid: Option<String>,
    asset_glb_path: Option<String>,
}

impl LinkWithAssetRow {
    fn asset_row(&self) -> AssetRow {
        AssetRow {
            id: self.asset_id,
            name: self.asset_name.clone(),
            description: self.asset_description.clone(),
            course_id: self.asset_course_id,
            category_id: self.asset_category_id,
            glb_path: self.asset_glb_path.clone().unwrap_or_default(),
            manifest_json: self.asset_manifest_json.clone(),
            status: self.asset_status.clone(),
            owner_id: self.asset_owner_id,
            created_at: self.asset_created_at.clone(),
            updated_at: self.asset_updated_at.clone(),
            course_uuid: self.asset_course_uuid.clone(),
        }
    }
}

fn parse_json_object(raw: &str) -> Value {
    serde_json::from_str::<Value>(raw)
        .ok()
        .filter(|v| v.is_object())
        .unwrap_or_else(|| json!({}))
}

fn parse_json_array(raw: &str) -> Vec<Value> {
    serde_json::from_str::<Value>(raw)
        .ok()
        .and_then(|v| v.as_array().cloned())
        .unwrap_or_default()
}

fn manifest_of(raw: &str) -> Value {
    parse_json_object(raw)
}

async fn require_read(
    pool: &SqlitePool,
    user: &AuthUser,
    kp_id: i64,
) -> ApiResult<(KnowledgePoint, Course, bool)> {
    let (point, course) = get_point(pool, kp_id).await?;
    ensure_course_visible(pool, user, &course).await?;
    let is_editor = can_edit_course(pool, user, &course).await?;
    if !is_editor && point.status != "published" {
        return Err(ApiError::not_found("章节不存在"));
    }
    Ok((point, course, is_editor))
}

async fn require_editor(
    pool: &SqlitePool,
    user: &AuthUser,
    kp_id: i64,
) -> ApiResult<(KnowledgePoint, Course)> {
    let (point, course) = get_point(pool, kp_id).await?;
    if !can_edit_course(pool, user, &course).await? {
        return Err(ApiError::forbidden("无权维护该课程的教学资源"));
    }
    Ok((point, course))
}

fn role_rank(role: &str) -> i64 {
    match role {
        "primary" => ROLE_RANK_PRIMARY,
        "supplementary" => ROLE_RANK_SUPPLEMENTARY,
        "reference" => ROLE_RANK_REFERENCE,
        _ => 9,
    }
}

fn normalize_role(value: Option<&Value>, default: Option<&str>) -> ApiResult<String> {
    match value {
        None | Some(Value::Null) => {
            if let Some(d) = default {
                Ok(d.to_string())
            } else {
                Err(ApiError::unprocessable(
                    "display_role 只能是 primary / supplementary / reference",
                ))
            }
        }
        Some(Value::String(s))
            if matches!(s.as_str(), "primary" | "supplementary" | "reference") =>
        {
            Ok(s.clone())
        }
        _ => Err(ApiError::unprocessable(
            "display_role 只能是 primary / supplementary / reference",
        )),
    }
}

fn normalize_learning_note(value: Option<&Value>) -> ApiResult<String> {
    match value {
        None | Some(Value::Null) => Ok(String::new()),
        Some(Value::String(s)) => {
            let text = s.trim();
            if text.chars().count() > MAX_NOTE_LENGTH {
                return Err(ApiError::unprocessable(format!(
                    "教学说明不能超过 {MAX_NOTE_LENGTH} 字"
                )));
            }
            Ok(text.to_string())
        }
        Some(_) => Err(ApiError::unprocessable("learning_note 必须是文本")),
    }
}

fn normalize_focus_nodes(manifest: &Value, value: &Value) -> ApiResult<Vec<String>> {
    let Some(items) = value.as_array() else {
        return Err(ApiError::unprocessable("focus_nodes 必须是节点名称数组"));
    };
    let valid = manifest_node_set(manifest);
    let mut result: Vec<String> = Vec::new();
    for item in items {
        let Some(raw) = item.as_str() else {
            return Err(ApiError::unprocessable("focus_nodes 只能包含非空节点名称"));
        };
        let name = raw.trim();
        if name.is_empty() {
            return Err(ApiError::unprocessable("focus_nodes 只能包含非空节点名称"));
        }
        if !valid.contains(name) {
            return Err(ApiError::unprocessable(format!(
                "重点节点不存在于模型 Manifest：{name}"
            )));
        }
        if !result.iter().any(|existing| existing == name) {
            result.push(name.to_string());
        }
    }
    Ok(result)
}

fn normalize_node_notes(manifest: &Value, value: &Value) -> ApiResult<Map<String, Value>> {
    let Some(obj) = value.as_object() else {
        return Err(ApiError::unprocessable(
            "node_notes 必须是节点名称到说明的映射",
        ));
    };
    let valid = manifest_node_set(manifest);
    let mut result = Map::new();
    for (key, raw) in obj {
        let trimmed_key = key.trim();
        if trimmed_key.is_empty() || !valid.contains(trimmed_key) {
            return Err(ApiError::unprocessable(format!(
                "说明对应的节点不存在于模型 Manifest：{key}"
            )));
        }
        let Some(text) = raw.as_str() else {
            return Err(ApiError::unprocessable("零件说明必须是文本"));
        };
        let text = text.trim();
        if text.chars().count() > MAX_NODE_NOTE_LENGTH {
            return Err(ApiError::unprocessable(format!(
                "单个零件说明不能超过 {MAX_NODE_NOTE_LENGTH} 字"
            )));
        }
        if !text.is_empty() {
            result.insert(trimmed_key.to_string(), Value::String(text.to_string()));
        }
    }
    Ok(result)
}

fn asset_payload_for_teaching(asset: &AssetRow, viewer: &AuthUser) -> Value {
    let manifest = manifest_of(&asset.manifest_json);
    json!({
        "id": asset.id,
        "name": asset.name,
        "glb_path": asset.glb_path.clone(),
        "manifest": manifest,
        "hotspots": [],
        "status": asset.status,
        "category_id": asset.category_id,
        "owner_id": asset.owner_id,
        "course_uuid": asset.course_uuid,
        "can_edit": can_edit_asset(viewer, asset),
        "updated_at": asset.updated_at,
    })
}

fn link_payload(row: &LinkWithAssetRow, viewer: &AuthUser, include_invalid: bool) -> Value {
    let asset = row.asset_row();
    let manifest = manifest_of(&asset.manifest_json);
    let valid_nodes: HashSet<String> = manifest_node_set(&manifest);
    let raw_focus: Vec<String> = parse_json_array(&row.focus_nodes_json)
        .into_iter()
        .filter_map(|v| v.as_str().map(|s| s.to_string()))
        .collect();
    let focus_nodes: Vec<String> = raw_focus
        .iter()
        .filter(|name| valid_nodes.contains(*name))
        .cloned()
        .collect();
    let invalid: Vec<String> = raw_focus
        .iter()
        .filter(|name| !valid_nodes.contains(*name))
        .cloned()
        .collect();
    let mut node_notes = Map::new();
    if let Some(notes) = parse_json_object(&row.node_notes_json).as_object() {
        for (key, value) in notes {
            if valid_nodes.contains(key) {
                if let Some(text) = value.as_str() {
                    if !text.trim().is_empty() {
                        node_notes.insert(key.clone(), Value::String(text.to_string()));
                    }
                }
            }
        }
    }
    let labels = manifest_node_labels(&manifest);
    let labels_json: Map<String, Value> = labels
        .into_iter()
        .map(|(k, v)| (k, Value::String(v)))
        .collect();
    let mut payload = json!({
        "id": row.id,
        "knowledge_point_id": row.knowledge_point_id,
        "asset_id": row.asset_id,
        "display_role": row.display_role,
        "display_order": row.display_order,
        "focus_nodes": focus_nodes,
        "node_notes": node_notes,
        "learning_note": row.learning_note,
        "created_by": row.created_by,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "asset": asset_payload_for_teaching(&asset, viewer),
        "capabilities": manifest_capabilities(&manifest),
        "node_labels": labels_json,
    });
    if include_invalid {
        payload["invalid_focus_nodes"] = json!(invalid);
    }
    payload
}

const LINK_JOIN_SELECT: &str = "SELECT l.id, l.kp_id AS knowledge_point_id, l.asset_id, l.display_role, l.display_order, \
    l.focus_nodes_json, l.node_notes_json, l.learning_note, l.created_by, l.created_at, l.updated_at, \
    a.name AS asset_name, a.description AS asset_description, a.course_id AS asset_course_id, \
    a.category_id AS asset_category_id, \
    a.manifest_json AS asset_manifest_json, a.status AS asset_status, a.owner_id AS asset_owner_id, \
    a.created_at AS asset_created_at, a.updated_at AS asset_updated_at, \
    c.course_uuid AS asset_course_uuid, a.glb_path AS asset_glb_path \
    FROM asset_teaching_links l JOIN assets a ON a.id = l.asset_id \
    LEFT JOIN courses c ON c.id = a.course_id";

async fn load_link_join(pool: &SqlitePool, link_id: i64) -> ApiResult<LinkWithAssetRow> {
    let sql = format!("{LINK_JOIN_SELECT} WHERE l.id = ?");
    sqlx::query_as::<_, LinkWithAssetRow>(&sql)
        .bind(link_id)
        .fetch_optional(pool)
        .await?
        .ok_or_else(|| ApiError::not_found("教学资源关联不存在"))
}

async fn load_link_join_for_kp(
    pool: &SqlitePool,
    kp_id: i64,
    link_id: i64,
) -> ApiResult<LinkWithAssetRow> {
    let sql = format!("{LINK_JOIN_SELECT} WHERE l.id = ? AND l.kp_id = ?");
    sqlx::query_as::<_, LinkWithAssetRow>(&sql)
        .bind(link_id)
        .bind(kp_id)
        .fetch_optional(pool)
        .await?
        .ok_or_else(|| ApiError::not_found("教学资源关联不存在"))
}

async fn load_link_row(pool: &SqlitePool, kp_id: i64, link_id: i64) -> ApiResult<LinkRow> {
    sqlx::query_as::<_, LinkRow>(
        "SELECT id, kp_id AS knowledge_point_id, asset_id, display_role, display_order, focus_nodes_json, \
         node_notes_json, learning_note, created_by, created_at, updated_at \
         FROM asset_teaching_links WHERE id = ? AND kp_id = ?",
    )
    .bind(link_id)
    .bind(kp_id)
    .fetch_optional(pool)
    .await?
    .ok_or_else(|| ApiError::not_found("教学资源关联不存在"))
}

async fn demote_other_primaries(
    pool: &SqlitePool,
    kp_id: i64,
    keep_id: Option<i64>,
    now: &str,
) -> ApiResult<()> {
    match keep_id {
        Some(keep) => {
            sqlx::query(
                "UPDATE asset_teaching_links SET display_role = 'supplementary', updated_at = ? \
                 WHERE kp_id = ? AND display_role = 'primary' AND id <> ?",
            )
            .bind(now)
            .bind(kp_id)
            .bind(keep)
            .execute(pool)
            .await?;
        }
        None => {
            sqlx::query(
                "UPDATE asset_teaching_links SET display_role = 'supplementary', updated_at = ? \
                 WHERE kp_id = ? AND display_role = 'primary'",
            )
            .bind(now)
            .bind(kp_id)
            .execute(pool)
            .await?;
        }
    }
    Ok(())
}

#[derive(Deserialize)]
struct IncludeDraftsQuery {
    include_drafts: Option<bool>,
}

async fn list_teaching_resources(
    State(state): State<AppState>,
    user: AuthUser,
    Path(kp_id): Path<i64>,
    Query(params): Query<IncludeDraftsQuery>,
) -> ApiResult<Json<Value>> {
    let (_point, _course, is_editor) = require_read(&state.db, &user, kp_id).await?;
    let show_drafts = params.include_drafts.unwrap_or(false) && is_editor;
    let sql = format!("{LINK_JOIN_SELECT} WHERE l.kp_id = ?");
    let mut rows = sqlx::query_as::<_, LinkWithAssetRow>(&sql)
        .bind(kp_id)
        .fetch_all(&state.db)
        .await?;
    if !show_drafts {
        rows.retain(|row| row.asset_status == "published");
    }
    rows.sort_by(|a, b| {
        (role_rank(&a.display_role), a.display_order, a.id).cmp(&(
            role_rank(&b.display_role),
            b.display_order,
            b.id,
        ))
    });
    let resources: Vec<Value> = rows
        .iter()
        .map(|row| link_payload(row, &user, is_editor))
        .collect();
    let experiments = list_teaching_experiments(&state.db, kp_id, &user, show_drafts).await?;
    Ok(Json(json!({
        "knowledge_point_id": kp_id,
        "count": resources.len(),
        "can_manage": is_editor,
        "resources": resources,
        "experiments": experiments,
    })))
}

async fn create_link(
    State(state): State<AppState>,
    user: AuthUser,
    Path(kp_id): Path<i64>,
    ApiJson(payload): ApiJson<Value>,
) -> ApiResult<Json<Value>> {
    let (_point, _course) = require_editor(&state.db, &user, kp_id).await?;
    let obj = payload
        .as_object()
        .ok_or_else(|| ApiError::unprocessable("请求体必须是 JSON 对象"))?;
    let asset_id = obj
        .get("asset_id")
        .and_then(|v| v.as_i64())
        .filter(|v| *v >= 1)
        .ok_or_else(|| ApiError::unprocessable("asset_id 必填"))?;
    let asset = load_asset_by_id(&state.db, asset_id).await?;
    if !crate::assets::asset_visible_to(&state.db, &user, &asset).await? {
        return Err(ApiError::not_found("3D 资源不存在"));
    }
    let existing: Option<(i64,)> =
        sqlx::query_as("SELECT id FROM asset_teaching_links WHERE kp_id = ? AND asset_id = ?")
            .bind(kp_id)
            .bind(asset_id)
            .fetch_optional(&state.db)
            .await?;
    if existing.is_some() {
        return Err(ApiError::conflict("该知识点已关联此三维模型"));
    }
    let manifest = manifest_of(&asset.manifest_json);
    let role = normalize_role(obj.get("display_role"), Some("supplementary"))?;
    let focus = match obj.get("focus_nodes") {
        None | Some(Value::Null) => Vec::new(),
        Some(v) => normalize_focus_nodes(&manifest, v)?,
    };
    let notes = match obj.get("node_notes") {
        None | Some(Value::Null) => Map::new(),
        Some(v) => normalize_node_notes(&manifest, v)?,
    };
    let note = normalize_learning_note(obj.get("learning_note"))?;
    let display_order = match obj.get("display_order") {
        None | Some(Value::Null) => {
            let (max,): (Option<i64>,) = sqlx::query_as(
                "SELECT MAX(display_order) FROM asset_teaching_links WHERE kp_id = ?",
            )
            .bind(kp_id)
            .fetch_one(&state.db)
            .await?;
            max.unwrap_or(0) + 10
        }
        Some(v) => {
            let order = v
                .as_i64()
                .ok_or_else(|| ApiError::unprocessable("display_order 必须为非负整数"))?;
            if order < 0 {
                return Err(ApiError::unprocessable("display_order 不能为负数"));
            }
            order
        }
    };
    let now = crate::db::now_iso();
    if role == "primary" {
        demote_other_primaries(&state.db, kp_id, None, &now).await?;
    }
    let focus_json = serde_json::to_string(&focus).unwrap_or_else(|_| "[]".into());
    let notes_json = serde_json::to_string(&Value::Object(notes)).unwrap_or_else(|_| "{}".into());
    let res = sqlx::query(
        "INSERT INTO asset_teaching_links(kp_id, asset_id, display_role, display_order, \
         focus_nodes_json, node_notes_json, learning_note, created_by, created_at, updated_at) \
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
    )
    .bind(kp_id)
    .bind(asset_id)
    .bind(&role)
    .bind(display_order)
    .bind(&focus_json)
    .bind(&notes_json)
    .bind(&note)
    .bind(user.id)
    .bind(&now)
    .bind(&now)
    .execute(&state.db)
    .await
    .map_err(|e| {
        if e.to_string().contains("UNIQUE") {
            ApiError::conflict("该知识点已关联此三维模型")
        } else {
            ApiError::from(e)
        }
    })?;
    let row = load_link_join(&state.db, res.last_insert_rowid()).await?;
    Ok(Json(link_payload(&row, &user, true)))
}

async fn update_link_inner(
    state: &AppState,
    user: &AuthUser,
    kp_id: i64,
    link_id: i64,
    payload: &Value,
) -> ApiResult<Json<Value>> {
    require_editor(&state.db, user, kp_id).await?;
    let link = load_link_row(&state.db, kp_id, link_id).await?;
    let asset = load_asset_by_id(&state.db, link.asset_id).await?;
    let manifest = manifest_of(&asset.manifest_json);
    let obj = payload
        .as_object()
        .ok_or_else(|| ApiError::unprocessable("请求体必须是 JSON 对象"))?;
    let now = crate::db::now_iso();
    let mut changed = false;
    if let Some(role_val) = obj.get("display_role") {
        if !role_val.is_null() {
            let role = normalize_role(Some(role_val), None)?;
            if role == "primary" {
                demote_other_primaries(&state.db, kp_id, Some(link_id), &now).await?;
            }
            sqlx::query("UPDATE asset_teaching_links SET display_role = ? WHERE id = ?")
                .bind(&role)
                .bind(link_id)
                .execute(&state.db)
                .await?;
            changed = true;
        }
    }
    if let Some(v) = obj.get("focus_nodes") {
        if !v.is_null() {
            let focus = normalize_focus_nodes(&manifest, v)?;
            let json = serde_json::to_string(&focus).unwrap_or_else(|_| "[]".into());
            sqlx::query("UPDATE asset_teaching_links SET focus_nodes_json = ? WHERE id = ?")
                .bind(json)
                .bind(link_id)
                .execute(&state.db)
                .await?;
            changed = true;
        }
    }
    if let Some(v) = obj.get("node_notes") {
        if !v.is_null() {
            let notes = normalize_node_notes(&manifest, v)?;
            let json = serde_json::to_string(&Value::Object(notes)).unwrap_or_else(|_| "{}".into());
            sqlx::query("UPDATE asset_teaching_links SET node_notes_json = ? WHERE id = ?")
                .bind(json)
                .bind(link_id)
                .execute(&state.db)
                .await?;
            changed = true;
        }
    }
    if let Some(v) = obj.get("learning_note") {
        if !v.is_null() {
            let note = normalize_learning_note(Some(v))?;
            sqlx::query("UPDATE asset_teaching_links SET learning_note = ? WHERE id = ?")
                .bind(note)
                .bind(link_id)
                .execute(&state.db)
                .await?;
            changed = true;
        }
    }
    if let Some(v) = obj.get("display_order") {
        if !v.is_null() {
            let order = v
                .as_i64()
                .ok_or_else(|| ApiError::unprocessable("display_order 必须为非负整数"))?;
            if order < 0 {
                return Err(ApiError::unprocessable("display_order 不能为负数"));
            }
            sqlx::query("UPDATE asset_teaching_links SET display_order = ? WHERE id = ?")
                .bind(order)
                .bind(link_id)
                .execute(&state.db)
                .await?;
            changed = true;
        }
    }
    if changed {
        sqlx::query("UPDATE asset_teaching_links SET updated_at = ? WHERE id = ?")
            .bind(&now)
            .bind(link_id)
            .execute(&state.db)
            .await?;
    }
    let row = load_link_join_for_kp(&state.db, kp_id, link_id).await?;
    Ok(Json(link_payload(&row, user, true)))
}

async fn update_link(
    State(state): State<AppState>,
    user: AuthUser,
    Path((kp_id, link_id)): Path<(i64, i64)>,
    ApiJson(payload): ApiJson<Value>,
) -> ApiResult<Json<Value>> {
    update_link_inner(&state, &user, kp_id, link_id, &payload).await
}

async fn set_focus_nodes(
    State(state): State<AppState>,
    user: AuthUser,
    Path((kp_id, link_id)): Path<(i64, i64)>,
    ApiJson(payload): ApiJson<Value>,
) -> ApiResult<Json<Value>> {
    let obj = payload
        .as_object()
        .ok_or_else(|| ApiError::unprocessable("请求体必须是 JSON 对象"))?;
    let focus = obj.get("focus_nodes").cloned().unwrap_or_else(|| json!([]));
    update_link_inner(
        &state,
        &user,
        kp_id,
        link_id,
        &json!({ "focus_nodes": focus }),
    )
    .await
}

async fn set_node_notes(
    State(state): State<AppState>,
    user: AuthUser,
    Path((kp_id, link_id)): Path<(i64, i64)>,
    ApiJson(payload): ApiJson<Value>,
) -> ApiResult<Json<Value>> {
    let obj = payload
        .as_object()
        .ok_or_else(|| ApiError::unprocessable("请求体必须是 JSON 对象"))?;
    let notes = obj.get("node_notes").cloned().unwrap_or_else(|| json!({}));
    update_link_inner(
        &state,
        &user,
        kp_id,
        link_id,
        &json!({ "node_notes": notes }),
    )
    .await
}

async fn delete_link(
    State(state): State<AppState>,
    user: AuthUser,
    Path((kp_id, link_id)): Path<(i64, i64)>,
) -> ApiResult<Json<Value>> {
    require_editor(&state.db, &user, kp_id).await?;
    let link = load_link_row(&state.db, kp_id, link_id).await?;
    sqlx::query("DELETE FROM asset_teaching_links WHERE id = ?")
        .bind(link_id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({
        "deleted": link_id,
        "asset_deleted": false,
        "asset_id": link.asset_id,
    })))
}

async fn reorder_links(
    State(state): State<AppState>,
    user: AuthUser,
    Path(kp_id): Path<i64>,
    ApiJson(payload): ApiJson<Value>,
) -> ApiResult<Json<Value>> {
    require_editor(&state.db, &user, kp_id).await?;
    let link_ids: Vec<i64> = payload
        .get("link_ids")
        .and_then(|v| v.as_array())
        .map(|arr| arr.iter().filter_map(|v| v.as_i64()).collect())
        .unwrap_or_default();
    if link_ids.is_empty() {
        return Err(ApiError::unprocessable("排序列表不能为空"));
    }
    let rows: Vec<(i64,)> = sqlx::query_as("SELECT id FROM asset_teaching_links WHERE kp_id = ?")
        .bind(kp_id)
        .fetch_all(&state.db)
        .await?;
    let existing: HashSet<i64> = rows.into_iter().map(|(id,)| id).collect();
    let unique: HashSet<i64> = link_ids.iter().copied().collect();
    if unique.len() != link_ids.len() {
        return Err(ApiError::unprocessable("排序列表包含重复关联"));
    }
    if unique != existing {
        return Err(ApiError::unprocessable(
            "排序列表必须包含该知识点的全部关联资源",
        ));
    }
    let now = crate::db::now_iso();
    for (index, link_id) in link_ids.iter().enumerate() {
        sqlx::query(
            "UPDATE asset_teaching_links SET display_order = ?, updated_at = ? WHERE id = ?",
        )
        .bind((index + 1) as i64)
        .bind(&now)
        .bind(link_id)
        .execute(&state.db)
        .await?;
    }
    let listing = list_teaching_resources(
        State(state),
        user,
        Path(kp_id),
        Query(IncludeDraftsQuery {
            include_drafts: Some(true),
        }),
    )
    .await?;
    Ok(listing)
}

async fn set_primary_link(
    State(state): State<AppState>,
    user: AuthUser,
    Path((kp_id, link_id)): Path<(i64, i64)>,
) -> ApiResult<Json<Value>> {
    require_editor(&state.db, &user, kp_id).await?;
    let _link = load_link_row(&state.db, kp_id, link_id).await?;
    let now = crate::db::now_iso();
    demote_other_primaries(&state.db, kp_id, Some(link_id), &now).await?;
    sqlx::query(
        "UPDATE asset_teaching_links SET display_role = 'primary', updated_at = ? WHERE id = ?",
    )
    .bind(&now)
    .bind(link_id)
    .execute(&state.db)
    .await?;
    let row = load_link_join_for_kp(&state.db, kp_id, link_id).await?;
    Ok(Json(link_payload(&row, &user, true)))
}

// ---------------------------------------------------------------------------
// Prune invalid teaching refs after manifest updates
// ---------------------------------------------------------------------------

pub async fn prune_invalid_teaching_refs(
    pool: &SqlitePool,
    asset_id: i64,
    valid_nodes: &HashSet<String>,
) -> ApiResult<Vec<Value>> {
    let links: Vec<(i64, i64, String, String)> = sqlx::query_as(
        "SELECT id, kp_id AS knowledge_point_id, focus_nodes_json, node_notes_json \
         FROM asset_teaching_links WHERE asset_id = ?",
    )
    .bind(asset_id)
    .fetch_all(pool)
    .await?;
    let now = crate::db::now_iso();
    let mut warnings = Vec::new();
    for (link_id, kp_id, focus_json, notes_json) in links {
        let old_focus: Vec<String> = parse_json_array(&focus_json)
            .into_iter()
            .filter_map(|v| v.as_str().map(|s| s.to_string()))
            .collect();
        let new_focus: Vec<String> = old_focus
            .iter()
            .filter(|name| valid_nodes.contains(*name))
            .cloned()
            .collect();
        let removed_focus: Vec<String> = old_focus
            .iter()
            .filter(|name| !valid_nodes.contains(*name))
            .cloned()
            .collect();
        let old_notes = parse_json_object(&notes_json);
        let mut new_notes = Map::new();
        let mut removed_notes: Vec<String> = Vec::new();
        if let Some(notes) = old_notes.as_object() {
            for (key, value) in notes {
                if valid_nodes.contains(key) {
                    new_notes.insert(key.clone(), value.clone());
                } else {
                    removed_notes.push(key.clone());
                }
            }
        }
        if removed_focus.is_empty() && removed_notes.is_empty() {
            continue;
        }
        let focus_str = serde_json::to_string(&new_focus).unwrap_or_else(|_| "[]".into());
        let notes_str =
            serde_json::to_string(&Value::Object(new_notes)).unwrap_or_else(|_| "{}".into());
        sqlx::query(
            "UPDATE asset_teaching_links SET focus_nodes_json = ?, node_notes_json = ?, updated_at = ? WHERE id = ?",
        )
        .bind(focus_str)
        .bind(notes_str)
        .bind(&now)
        .bind(link_id)
        .execute(pool)
        .await?;
        warnings.push(json!({
            "link_id": link_id,
            "knowledge_point_id": kp_id,
            "removed_focus_nodes": removed_focus,
            "removed_node_notes": removed_notes,
        }));
    }
    Ok(warnings)
}

// ---------------------------------------------------------------------------
// Knowledge point <-> virtual experiment links (kp_experiment_links)
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, sqlx::FromRow)]
struct KpExperimentRow {
    experiment_id: i64,
    display_order: i64,
    learning_note: String,
    title: String,
    description: String,
    experiment_type: String,
    config_json: String,
    status: String,
    published_at: Option<String>,
    asset_id: i64,
    asset_name: String,
    asset_status: String,
    asset_course_id: Option<i64>,
    asset_manifest_json: String,
    asset_owner_id: Option<i64>,
    asset_created_at: String,
    asset_updated_at: String,
    asset_course_uuid: Option<String>,
    asset_glb_path: Option<String>,
}

fn kp_experiment_payload(row: &KpExperimentRow) -> Value {
    let config = parse_json_object(&row.config_json);
    let guide = config.get("guide").and_then(|v| v.as_object());
    let goal = guide
        .and_then(|g| g.get("goal"))
        .and_then(|v| v.as_str())
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| row.description.clone());
    let difficulty = config
        .get("difficulty")
        .and_then(|v| v.as_str())
        .unwrap_or("basic")
        .to_string();
    json!({
        "id": row.experiment_id,
        "experiment_id": row.experiment_id,
        "name": row.title,
        "title": row.title,
        "description": row.description,
        "experiment_type": row.experiment_type,
        "difficulty": difficulty,
        "goal": goal,
        "asset_id": row.asset_id,
        "asset_name": row.asset_name,
        "asset_status": row.asset_status,
        "display_order": row.display_order,
        "learning_note": row.learning_note,
        "is_primary": false,
        "status": row.status,
        "published_at": row.published_at,
    })
}

async fn list_teaching_experiments(
    pool: &SqlitePool,
    kp_id: i64,
    viewer: &AuthUser,
    include_unpublished: bool,
) -> ApiResult<Vec<Value>> {
    let sql = "SELECT l.experiment_id, l.display_order, l.learning_note, e.title, e.description, \
        e.experiment_type, e.config_json, e.status, e.published_at, e.asset_id, \
        a.name AS asset_name, a.status AS asset_status, a.course_id AS asset_course_id, \
        a.manifest_json AS asset_manifest_json, a.owner_id AS asset_owner_id, \
        a.created_at AS asset_created_at, \
        a.updated_at AS asset_updated_at, c.course_uuid AS asset_course_uuid, \
        a.glb_path AS asset_glb_path \
        FROM kp_experiment_links l \
        JOIN experiments e ON e.id = l.experiment_id \
        JOIN assets a ON a.id = e.asset_id \
        LEFT JOIN courses c ON c.id = a.course_id \
        WHERE l.kp_id = ? \
        ORDER BY l.display_order ASC, l.experiment_id ASC";
    let mut rows = sqlx::query_as::<_, KpExperimentRow>(sql)
        .bind(kp_id)
        .fetch_all(pool)
        .await?;
    // Backward compatibility for rows present only in experiment_knowledge_points.
    let extra: Vec<(i64, i64, String)> = sqlx::query_as(
        "SELECT experiment_id, display_order, learning_note FROM experiment_knowledge_points WHERE kp_id = ?",
    )
    .bind(kp_id)
    .fetch_all(pool)
    .await?;
    let seen: HashSet<i64> = rows.iter().map(|r| r.experiment_id).collect();
    for (exp_id, order, note) in extra {
        if seen.contains(&exp_id) {
            continue;
        }
        let sql2 = "SELECT ? AS experiment_id, ? AS display_order, ? AS learning_note, e.title, e.description, \
            e.experiment_type, e.config_json, e.status, e.published_at, e.asset_id, \
            a.name AS asset_name, a.status AS asset_status, a.course_id AS asset_course_id, \
            a.manifest_json AS asset_manifest_json, a.owner_id AS asset_owner_id, \
            a.created_at AS asset_created_at, \
            a.updated_at AS asset_updated_at, c.course_uuid AS asset_course_uuid, \
            a.glb_path AS asset_glb_path \
            FROM experiments e JOIN assets a ON a.id = e.asset_id \
            LEFT JOIN courses c ON c.id = a.course_id WHERE e.id = ?";
        if let Some(row) = sqlx::query_as::<_, KpExperimentRow>(sql2)
            .bind(exp_id)
            .bind(order)
            .bind(note)
            .bind(exp_id)
            .fetch_optional(pool)
            .await?
        {
            rows.push(row);
        }
    }
    let mut items = Vec::new();
    for row in rows {
        if !include_unpublished {
            if row.status != "published" {
                continue;
            }
            if row.asset_status != "published" {
                continue;
            }
            let asset = AssetRow {
                id: row.asset_id,
                name: row.asset_name.clone(),
                description: String::new(),
                course_id: row.asset_course_id,
                category_id: None,
                glb_path: row.asset_glb_path.clone().unwrap_or_default(),
                manifest_json: row.asset_manifest_json.clone(),
                status: row.asset_status.clone(),
                owner_id: row.asset_owner_id,
                created_at: row.asset_created_at.clone(),
                updated_at: row.asset_updated_at.clone(),
                course_uuid: row.asset_course_uuid.clone(),
            };
            if !crate::assets::asset_visible_to(pool, viewer, &asset).await? {
                continue;
            }
        }
        items.push(kp_experiment_payload(&row));
    }
    items.sort_by_key(|item| {
        (
            item.get("display_order")
                .and_then(|v| v.as_i64())
                .unwrap_or(0),
            item.get("experiment_id")
                .and_then(|v| v.as_i64())
                .unwrap_or(0),
        )
    });
    Ok(items)
}

async fn list_experiments_for_kp(
    State(state): State<AppState>,
    user: AuthUser,
    Path(kp_id): Path<i64>,
) -> ApiResult<Json<Value>> {
    let (_point, _course, is_editor) = require_read(&state.db, &user, kp_id).await?;
    let experiments = list_teaching_experiments(&state.db, kp_id, &user, is_editor).await?;
    Ok(Json(json!({
        "knowledge_point_id": kp_id,
        "count": experiments.len(),
        "experiments": experiments,
    })))
}

async fn experiment_link_item(
    pool: &SqlitePool,
    kp_id: i64,
    experiment_id: i64,
) -> ApiResult<Value> {
    let sql = "SELECT l.experiment_id, l.display_order, l.learning_note, e.title, e.description, \
        e.experiment_type, e.config_json, e.status, e.published_at, e.asset_id, \
        a.name AS asset_name, a.status AS asset_status, a.course_id AS asset_course_id, \
        a.manifest_json AS asset_manifest_json, a.owner_id AS asset_owner_id, \
        a.created_at AS asset_created_at, \
        a.updated_at AS asset_updated_at, c.course_uuid AS asset_course_uuid, \
        a.glb_path AS asset_glb_path \
        FROM kp_experiment_links l \
        JOIN experiments e ON e.id = l.experiment_id \
        JOIN assets a ON a.id = e.asset_id \
        LEFT JOIN courses c ON c.id = a.course_id \
        WHERE l.kp_id = ? AND l.experiment_id = ?";
    let row = sqlx::query_as::<_, KpExperimentRow>(sql)
        .bind(kp_id)
        .bind(experiment_id)
        .fetch_optional(pool)
        .await?
        .ok_or_else(|| ApiError::not_found("知识点未关联该虚拟实验"))?;
    Ok(kp_experiment_payload(&row))
}

async fn add_teaching_experiment(
    State(state): State<AppState>,
    user: AuthUser,
    Path(kp_id): Path<i64>,
    ApiJson(payload): ApiJson<Value>,
) -> ApiResult<Json<Value>> {
    require_editor(&state.db, &user, kp_id).await?;
    let obj = payload
        .as_object()
        .ok_or_else(|| ApiError::unprocessable("请求体必须是 JSON 对象"))?;
    let experiment_id = obj
        .get("experiment_id")
        .and_then(|v| v.as_i64())
        .filter(|v| *v >= 1)
        .ok_or_else(|| ApiError::unprocessable("experiment_id 必填"))?;
    let exp: Option<(i64, String, Option<i64>)> =
        sqlx::query_as("SELECT id, status, created_by FROM experiments WHERE id = ?")
            .bind(experiment_id)
            .fetch_optional(&state.db)
            .await?;
    let Some((_, status, created_by)) = exp else {
        return Err(ApiError::not_found("虚拟实验不存在"));
    };
    let can_manage = user.is_admin() || (user.role == "teacher" && created_by == Some(user.id));
    if status != "published" && !can_manage {
        return Err(ApiError::not_found("虚拟实验不存在或未发布"));
    }
    let existing: Option<(i64,)> = sqlx::query_as(
        "SELECT experiment_id FROM kp_experiment_links WHERE kp_id = ? AND experiment_id = ?",
    )
    .bind(kp_id)
    .bind(experiment_id)
    .fetch_optional(&state.db)
    .await?;
    if existing.is_some() {
        return Err(ApiError::conflict("该知识点已关联此虚拟实验"));
    }
    let legacy: Option<(i64,)> = sqlx::query_as(
        "SELECT experiment_id FROM experiment_knowledge_points WHERE kp_id = ? AND experiment_id = ?",
    )
    .bind(kp_id)
    .bind(experiment_id)
    .fetch_optional(&state.db)
    .await?;
    if legacy.is_some() {
        return Err(ApiError::conflict("该知识点已关联此虚拟实验"));
    }
    let note = normalize_learning_note(obj.get("learning_note"))?;
    let order = match obj.get("display_order") {
        None | Some(Value::Null) => {
            let (max,): (Option<i64>,) = sqlx::query_as(
                "SELECT MAX(display_order) FROM kp_experiment_links WHERE kp_id = ?",
            )
            .bind(kp_id)
            .fetch_one(&state.db)
            .await?;
            max.unwrap_or(0) + 10
        }
        Some(v) => {
            let value = v
                .as_i64()
                .ok_or_else(|| ApiError::unprocessable("display_order 必须为非负整数"))?;
            if value < 0 {
                return Err(ApiError::unprocessable("display_order 不能为负数"));
            }
            value
        }
    };
    sqlx::query(
        "INSERT INTO kp_experiment_links(kp_id, experiment_id, display_order, learning_note) VALUES (?, ?, ?, ?)",
    )
    .bind(kp_id)
    .bind(experiment_id)
    .bind(order)
    .bind(&note)
    .execute(&state.db)
    .await?;
    sqlx::query(
        "INSERT INTO experiment_knowledge_points(experiment_id, kp_id, display_order, learning_note) \
         VALUES (?, ?, ?, ?) ON CONFLICT(experiment_id, kp_id) DO UPDATE SET display_order = excluded.display_order",
    )
    .bind(experiment_id)
    .bind(kp_id)
    .bind(order)
    .bind(&note)
    .execute(&state.db)
    .await?;
    let item = experiment_link_item(&state.db, kp_id, experiment_id).await?;
    Ok(Json(item))
}

async fn update_teaching_experiment_link(
    State(state): State<AppState>,
    user: AuthUser,
    Path((kp_id, experiment_id)): Path<(i64, i64)>,
    ApiJson(payload): ApiJson<Value>,
) -> ApiResult<Json<Value>> {
    require_editor(&state.db, &user, kp_id).await?;
    let existing: Option<(i64,)> = sqlx::query_as(
        "SELECT experiment_id FROM kp_experiment_links WHERE kp_id = ? AND experiment_id = ?",
    )
    .bind(kp_id)
    .bind(experiment_id)
    .fetch_optional(&state.db)
    .await?;
    if existing.is_none() {
        return Err(ApiError::not_found("知识点未关联该虚拟实验"));
    }
    let obj = payload
        .as_object()
        .ok_or_else(|| ApiError::unprocessable("请求体必须是 JSON 对象"))?;
    if let Some(v) = obj.get("display_order") {
        if !v.is_null() {
            let order = v
                .as_i64()
                .ok_or_else(|| ApiError::unprocessable("display_order 必须为非负整数"))?;
            if order < 0 {
                return Err(ApiError::unprocessable("display_order 不能为负数"));
            }
            sqlx::query(
                "UPDATE kp_experiment_links SET display_order = ? WHERE kp_id = ? AND experiment_id = ?",
            )
            .bind(order)
            .bind(kp_id)
            .bind(experiment_id)
            .execute(&state.db)
            .await?;
            sqlx::query(
                "UPDATE experiment_knowledge_points SET display_order = ? WHERE kp_id = ? AND experiment_id = ?",
            )
            .bind(order)
            .bind(kp_id)
            .bind(experiment_id)
            .execute(&state.db)
            .await?;
        }
    }
    if let Some(v) = obj.get("learning_note") {
        if !v.is_null() {
            let note = normalize_learning_note(Some(v))?;
            sqlx::query(
                "UPDATE kp_experiment_links SET learning_note = ? WHERE kp_id = ? AND experiment_id = ?",
            )
            .bind(&note)
            .bind(kp_id)
            .bind(experiment_id)
            .execute(&state.db)
            .await?;
            sqlx::query(
                "UPDATE experiment_knowledge_points SET learning_note = ? WHERE kp_id = ? AND experiment_id = ?",
            )
            .bind(&note)
            .bind(kp_id)
            .bind(experiment_id)
            .execute(&state.db)
            .await?;
        }
    }
    let item = experiment_link_item(&state.db, kp_id, experiment_id).await?;
    Ok(Json(item))
}

async fn delete_teaching_experiment_link(
    State(state): State<AppState>,
    user: AuthUser,
    Path((kp_id, experiment_id)): Path<(i64, i64)>,
) -> ApiResult<Json<Value>> {
    require_editor(&state.db, &user, kp_id).await?;
    let existing: Option<(i64,)> = sqlx::query_as(
        "SELECT experiment_id FROM kp_experiment_links WHERE kp_id = ? AND experiment_id = ?",
    )
    .bind(kp_id)
    .bind(experiment_id)
    .fetch_optional(&state.db)
    .await?;
    let legacy: Option<(i64,)> = sqlx::query_as(
        "SELECT experiment_id FROM experiment_knowledge_points WHERE kp_id = ? AND experiment_id = ?",
    )
    .bind(kp_id)
    .bind(experiment_id)
    .fetch_optional(&state.db)
    .await?;
    if existing.is_none() && legacy.is_none() {
        return Err(ApiError::not_found("知识点未关联该虚拟实验"));
    }
    sqlx::query("DELETE FROM kp_experiment_links WHERE kp_id = ? AND experiment_id = ?")
        .bind(kp_id)
        .bind(experiment_id)
        .execute(&state.db)
        .await?;
    sqlx::query("DELETE FROM experiment_knowledge_points WHERE kp_id = ? AND experiment_id = ?")
        .bind(kp_id)
        .bind(experiment_id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({
        "deleted": experiment_id,
        "experiment_deleted": false,
        "knowledge_point_id": kp_id,
    })))
}

async fn reorder_teaching_experiments(
    State(state): State<AppState>,
    user: AuthUser,
    Path(kp_id): Path<i64>,
    ApiJson(payload): ApiJson<Value>,
) -> ApiResult<Json<Value>> {
    require_editor(&state.db, &user, kp_id).await?;
    let experiment_ids: Vec<i64> = payload
        .get("experiment_ids")
        .and_then(|v| v.as_array())
        .map(|arr| arr.iter().filter_map(|v| v.as_i64()).collect())
        .unwrap_or_default();
    if experiment_ids.is_empty() {
        return Err(ApiError::unprocessable("排序列表不能为空"));
    }
    let mut existing: HashSet<i64> = sqlx::query_as::<_, (i64,)>(
        "SELECT experiment_id FROM kp_experiment_links WHERE kp_id = ?",
    )
    .bind(kp_id)
    .fetch_all(&state.db)
    .await?
    .into_iter()
    .map(|(id,)| id)
    .collect();
    let legacy: Vec<(i64,)> =
        sqlx::query_as("SELECT experiment_id FROM experiment_knowledge_points WHERE kp_id = ?")
            .bind(kp_id)
            .fetch_all(&state.db)
            .await?;
    for (id,) in legacy {
        existing.insert(id);
    }
    let unique: HashSet<i64> = experiment_ids.iter().copied().collect();
    if unique.len() != experiment_ids.len() {
        return Err(ApiError::unprocessable("排序列表包含重复实验"));
    }
    if unique != existing {
        return Err(ApiError::unprocessable(
            "排序列表必须包含该知识点的全部关联实验",
        ));
    }
    for (index, experiment_id) in experiment_ids.iter().enumerate() {
        let order = (index + 1) as i64;
        sqlx::query(
            "INSERT INTO kp_experiment_links(kp_id, experiment_id, display_order, learning_note) \
             VALUES (?, ?, ?, '') ON CONFLICT(kp_id, experiment_id) DO UPDATE SET display_order = excluded.display_order",
        )
        .bind(kp_id)
        .bind(experiment_id)
        .bind(order)
        .execute(&state.db)
        .await?;
        sqlx::query(
            "UPDATE experiment_knowledge_points SET display_order = ? WHERE kp_id = ? AND experiment_id = ?",
        )
        .bind(order)
        .bind(kp_id)
        .bind(experiment_id)
        .execute(&state.db)
        .await?;
    }
    let experiments = list_teaching_experiments(&state.db, kp_id, &user, true).await?;
    Ok(Json(json!({
        "knowledge_point_id": kp_id,
        "count": experiments.len(),
        "experiments": experiments,
    })))
}

#[derive(Debug, Clone, sqlx::FromRow)]
struct AssetLinkRow {
    id: i64,
    course_uuid: String,
    course_name: String,
    course_category: String,
    course_description: String,
    course_sort_order: i64,
    course_status: String,
    course_owner_id: Option<i64>,
    course_created_at: String,
    course_updated_at: String,
    course_id: i64,
    knowledge_point_id: i64,
    knowledge_point_title: String,
    knowledge_point_code: String,
    chapter_no: i64,
    kp_status: String,
    display_role: String,
    display_order: i64,
    learning_note: String,
    focus_nodes_json: String,
}

async fn links_for_asset(
    State(state): State<AppState>,
    user: AuthUser,
    Path(asset_id): Path<i64>,
) -> ApiResult<Json<Value>> {
    let asset = load_asset_by_id(&state.db, asset_id).await?;
    if !crate::assets::asset_visible_to(&state.db, &user, &asset).await? {
        return Err(ApiError::not_found("3D 资源不存在"));
    }
    let rows = sqlx::query_as::<_, AssetLinkRow>(
        "SELECT l.id, c.course_uuid, c.name AS course_name, c.category AS course_category, \
         c.description AS course_description, c.sort_order AS course_sort_order, \
         c.status AS course_status, c.owner_id AS course_owner_id, c.created_at AS course_created_at, \
         c.updated_at AS course_updated_at, c.id AS course_id, kp.id AS knowledge_point_id, \
         kp.title AS knowledge_point_title, kp.code AS knowledge_point_code, kp.chapter_no, \
         kp.status AS kp_status, l.display_role, l.display_order, l.learning_note, l.focus_nodes_json \
         FROM asset_teaching_links l \
         JOIN knowledge_points kp ON kp.id = l.kp_id \
         JOIN courses c ON c.id = kp.course_id \
         WHERE l.asset_id = ? ORDER BY kp.id, l.id",
    )
    .bind(asset_id)
    .fetch_all(&state.db)
    .await?;
    let mut links: Vec<Value> = Vec::new();
    let mut role_counts: BTreeMap<String, i64> = BTreeMap::new();
    role_counts.insert("primary".into(), 0);
    role_counts.insert("supplementary".into(), 0);
    role_counts.insert("reference".into(), 0);
    let mut courses_seen: HashSet<String> = HashSet::new();
    let mut points_seen: HashSet<i64> = HashSet::new();
    for row in rows {
        let course = Course {
            id: row.course_id,
            course_uuid: row.course_uuid.clone(),
            name: row.course_name.clone(),
            category: row.course_category.clone(),
            description: row.course_description.clone(),
            sort_order: row.course_sort_order,
            status: row.course_status.clone(),
            owner_id: row.course_owner_id,
            created_at: row.course_created_at.clone(),
            updated_at: row.course_updated_at.clone(),
        };
        let manages_course = can_edit_course(&state.db, &user, &course).await?;
        if !manages_course {
            if asset.status != "published" || row.kp_status != "published" {
                continue;
            }
            if row.course_status != "published" {
                continue;
            }
        }
        let focus_nodes: Vec<String> = parse_json_array(&row.focus_nodes_json)
            .into_iter()
            .filter_map(|v| v.as_str().map(|s| s.to_string()))
            .collect();
        *role_counts.entry(row.display_role.clone()).or_insert(0) += 1;
        courses_seen.insert(row.course_uuid.clone());
        points_seen.insert(row.knowledge_point_id);
        links.push(json!({
            "id": row.id,
            "course_uuid": row.course_uuid,
            "course_name": row.course_name,
            "knowledge_point_id": row.knowledge_point_id,
            "knowledge_point_title": row.knowledge_point_title,
            "knowledge_point_code": row.knowledge_point_code,
            "chapter_no": row.chapter_no,
            "display_role": row.display_role,
            "display_order": row.display_order,
            "learning_note": row.learning_note,
            "focus_nodes": focus_nodes,
            "can_manage": manages_course,
            "_rank": role_rank(&row.display_role),
        }));
    }
    links.sort_by(|a, b| {
        let key = |v: &Value| {
            (
                v.get("course_name")
                    .and_then(|x| x.as_str())
                    .unwrap_or("")
                    .to_string(),
                v.get("chapter_no").and_then(|x| x.as_i64()).unwrap_or(0),
                v.get("_rank").and_then(|x| x.as_i64()).unwrap_or(9),
                v.get("display_order").and_then(|x| x.as_i64()).unwrap_or(0),
                v.get("id").and_then(|x| x.as_i64()).unwrap_or(0),
            )
        };
        key(a).cmp(&key(b))
    });
    for link in &mut links {
        if let Some(obj) = link.as_object_mut() {
            obj.remove("_rank");
        }
    }
    let role_counts_json: Map<String, Value> = role_counts
        .into_iter()
        .map(|(k, v)| (k, json!(v)))
        .collect();
    Ok(Json(json!({
        "asset_id": asset.id,
        "asset_name": asset.name,
        "count": links.len(),
        "course_count": courses_seen.len(),
        "knowledge_point_count": points_seen.len(),
        "role_counts": role_counts_json,
        "links": links,
    })))
}

// Keep imports used for helper signatures.
#[allow(dead_code)]
fn _keep_manifest_helpers(_m: &Value) -> (Vec<String>, HashMap<String, String>) {
    let labels = manifest_node_labels(_m);
    (manifest_node_names(_m), labels.into_iter().collect())
}

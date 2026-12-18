pub mod manifest;
pub mod models;
pub mod teaching_links;

use std::collections::{HashMap, HashSet};
use std::io::Read;

use axum::extract::{Path, Query, State};
use axum::routing::{get, patch};
use axum::{Json, Router};
use serde::Deserialize;
use serde_json::{json, Map, Value};
use sqlx::SqlitePool;

use crate::app::AppState;
use crate::assets::manifest::{manifest_node_set, normalize_manifest};
use crate::auth::tokens::AuthUser;
use crate::config::Config;
use crate::courses::points::get_point;
use crate::courses::{can_edit_course, ensure_course_visible, get_course_by_uuid, Course};
use crate::error::{ApiError, ApiJson, ApiResult};

pub const CATEGORY_TREE: &[(&str, &[&str])] = &[
    ("常用机构", &["凸轮机构", "平面四杆机构"]),
    (
        "支撑零部件",
        &["滑动轴承", "轴", "滚动轴承", "轴承座", "密封", "液压元件"],
    ),
    (
        "机械传动",
        &[
            "带传动",
            "蜗杆传动",
            "螺旋传动",
            "链传动",
            "齿轮传动",
            "齿轮系和减速器",
        ],
    ),
];

pub fn router() -> Router<AppState> {
    Router::new()
        .route(
            "/assets3d/categories",
            get(list_categories).post(create_category),
        )
        .route(
            "/assets3d/categories/{category_id}",
            patch(update_category).delete(delete_category),
        )
        .route("/assets3d", get(list_assets).post(create_asset))
        .route(
            "/assets3d/{asset_id}",
            get(get_asset).patch(update_asset).delete(delete_asset),
        )
        .merge(models::router())
        .merge(teaching_links::router())
}

#[derive(Debug, Clone, sqlx::FromRow)]
pub struct AssetRow {
    pub id: i64,
    pub name: String,
    pub description: String,
    pub course_id: Option<i64>,
    pub category_id: Option<i64>,
    pub glb_path: String,
    pub manifest_json: String,
    pub status: String,
    pub owner_id: Option<i64>,
    pub created_at: String,
    pub updated_at: String,
    pub course_uuid: Option<String>,
}

const ASSET_SELECT: &str = "SELECT a.id, a.name, a.description, a.course_id, a.category_id, \
    a.glb_path, a.manifest_json, a.status, a.owner_id, a.created_at, a.updated_at, \
    c.course_uuid AS course_uuid \
    FROM assets a LEFT JOIN courses c ON c.id = a.course_id";

pub fn can_edit_asset(user: &AuthUser, asset: &AssetRow) -> bool {
    user.is_admin() || asset.owner_id == Some(user.id)
}

pub fn asset_manifest(asset: &AssetRow) -> Value {
    serde_json::from_str::<Value>(&asset.manifest_json)
        .ok()
        .filter(|v| v.is_object())
        .unwrap_or_else(|| json!({"nodes": {}}))
}

pub(crate) async fn all_assets(pool: &SqlitePool) -> ApiResult<Vec<AssetRow>> {
    let sql = format!("{ASSET_SELECT} ORDER BY a.id ASC");
    Ok(sqlx::query_as::<_, AssetRow>(&sql).fetch_all(pool).await?)
}

pub async fn load_asset_by_id(pool: &SqlitePool, asset_id: i64) -> ApiResult<AssetRow> {
    let sql = format!("{ASSET_SELECT} WHERE a.id = ?");
    sqlx::query_as::<_, AssetRow>(&sql)
        .bind(asset_id)
        .fetch_optional(pool)
        .await?
        .ok_or_else(|| ApiError::not_found("3D 资源不存在"))
}

async fn load_course_by_id(pool: &SqlitePool, course_id: i64) -> ApiResult<Option<Course>> {
    Ok(sqlx::query_as::<_, Course>(
        "SELECT id, course_uuid, name, category, description, sort_order, status, owner_id, created_at, updated_at FROM courses WHERE id = ?",
    )
    .bind(course_id)
    .fetch_optional(pool)
    .await?)
}

async fn asset_linked_public(pool: &SqlitePool, asset_id: i64) -> ApiResult<bool> {
    let (count,): (i64,) = sqlx::query_as(
        "SELECT COUNT(*) FROM asset_teaching_links l \
         JOIN knowledge_points kp ON kp.id = l.kp_id \
         JOIN courses c ON c.id = kp.course_id \
         WHERE l.asset_id = ? AND kp.status = 'published' AND c.status = 'published'",
    )
    .bind(asset_id)
    .fetch_one(pool)
    .await?;
    Ok(count > 0)
}

/// Asset visibility shared by asset APIs and teaching links.
pub async fn asset_visible_to(
    pool: &SqlitePool,
    user: &AuthUser,
    asset: &AssetRow,
) -> ApiResult<bool> {
    if can_edit_asset(user, asset) {
        return Ok(true);
    }
    if asset.status != "published" {
        // Drafts/archived assets are visible only to owner/admin.
        return Ok(false);
    }
    if let Some(course_id) = asset.course_id {
        match load_course_by_id(pool, course_id).await? {
            Some(course) => {
                if course.status == "published" {
                    return Ok(true);
                }
                if can_edit_course(pool, user, &course).await? {
                    return Ok(true);
                }
            }
            None => return Ok(false),
        }
    } else {
        return Ok(true);
    }
    asset_linked_public(pool, asset.id).await
}

pub fn asset_payload(
    asset: &AssetRow,
    user: &AuthUser,
    teaching_warnings: Option<Vec<Value>>,
) -> Value {
    let manifest = asset_manifest(asset);
    let mut payload = json!({
        "id": asset.id,
        "course_uuid": asset.course_uuid,
        "category_id": asset.category_id,
        "owner_id": asset.owner_id,
        "can_edit": can_edit_asset(user, asset),
        "name": asset.name,
        "description": asset.description,
        "glb_path": asset.glb_path.clone(),
        "manifest": manifest,
        "hotspots": [],
        "status": asset.status,
        "created_at": asset.created_at,
        "updated_at": asset.updated_at,
    });
    if let Some(warnings) = teaching_warnings {
        if !warnings.is_empty() {
            payload["teaching_warnings"] = Value::Array(warnings);
        }
    }
    payload
}

/// Lightweight list payload for model exploration: omits the full manifest and
/// hotspots; the detail endpoint provides those only for the opened model.
pub fn asset_summary_payload(asset: &AssetRow, user: &AuthUser) -> Value {
    json!({
        "id": asset.id,
        "course_uuid": asset.course_uuid,
        "category_id": asset.category_id,
        "owner_id": asset.owner_id,
        "can_edit": can_edit_asset(user, asset),
        "name": asset.name,
        "description": asset.description,
        "glb_path": asset.glb_path.clone(),
        "status": asset.status,
        "created_at": asset.created_at,
        "updated_at": asset.updated_at,
    })
}

// ---------------------------------------------------------------------------
// Categories
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, sqlx::FromRow)]
struct CategoryRow {
    id: i64,
    parent_id: Option<i64>,
    name: String,
    sort_order: i64,
}

async fn ensure_category_row(
    pool: &SqlitePool,
    name: &str,
    parent_id: Option<i64>,
    sort_order: i64,
) -> ApiResult<(i64, bool)> {
    let existing: Option<(i64,)> = match parent_id {
        Some(parent) => {
            sqlx::query_as("SELECT id FROM asset_categories WHERE parent_id = ? AND name = ?")
                .bind(parent)
                .bind(name)
                .fetch_optional(pool)
                .await?
        }
        None => {
            sqlx::query_as("SELECT id FROM asset_categories WHERE parent_id IS NULL AND name = ?")
                .bind(name)
                .fetch_optional(pool)
                .await?
        }
    };
    if let Some((id,)) = existing {
        return Ok((id, false));
    }
    let res =
        sqlx::query("INSERT INTO asset_categories(name, parent_id, sort_order) VALUES (?, ?, ?)")
            .bind(name)
            .bind(parent_id)
            .bind(sort_order)
            .execute(pool)
            .await?;
    Ok((res.last_insert_rowid(), true))
}

/// Seed the initial category tree only when the table is empty.
pub async fn seed_categories(pool: &SqlitePool) -> ApiResult<i64> {
    let (count,): (i64,) = sqlx::query_as("SELECT COUNT(*) FROM asset_categories")
        .fetch_one(pool)
        .await?;
    if count > 0 {
        return Ok(0);
    }
    let mut created = 0i64;
    for (top_sort, (top_name, children)) in CATEGORY_TREE.iter().enumerate() {
        let (top_id, is_new) = ensure_category_row(pool, top_name, None, top_sort as i64).await?;
        if is_new {
            created += 1;
        }
        for (child_sort, child_name) in children.iter().enumerate() {
            let (_, is_new) =
                ensure_category_row(pool, child_name, Some(top_id), child_sort as i64).await?;
            if is_new {
                created += 1;
            }
        }
    }
    Ok(created)
}

async fn ensure_category_by_name(pool: &SqlitePool, name: &str) -> ApiResult<(i64, bool)> {
    let existing: Option<(i64,)> =
        sqlx::query_as("SELECT id FROM asset_categories WHERE name = ? ORDER BY id LIMIT 1")
            .bind(name)
            .fetch_optional(pool)
            .await?;
    if let Some((id,)) = existing {
        return Ok((id, false));
    }
    let mut parent_name: Option<&str> = None;
    let mut child_sort: i64 = 0;
    for (top_name, children) in CATEGORY_TREE {
        if *top_name == name {
            parent_name = None;
            break;
        }
        if let Some(pos) = children.iter().position(|child| *child == name) {
            parent_name = Some(top_name);
            child_sort = pos as i64;
            break;
        }
    }
    let parent_id = match parent_name {
        Some(top) => Some(ensure_category_row(pool, top, None, 0).await?.0),
        None => None,
    };
    ensure_category_row(pool, name, parent_id, child_sort).await
}

#[derive(Deserialize)]
struct CategoryQuery {
    _unused: Option<String>,
}

async fn list_categories(
    State(state): State<AppState>,
    user: AuthUser,
    Query(_params): Query<CategoryQuery>,
) -> ApiResult<Json<Value>> {
    let _ = seed_categories(&state.db).await?;
    let rows = sqlx::query_as::<_, CategoryRow>(
        "SELECT id, parent_id, name, sort_order FROM asset_categories ORDER BY sort_order, id",
    )
    .fetch_all(&state.db)
    .await?;
    let assets_sql = format!("{ASSET_SELECT}");
    let assets = sqlx::query_as::<_, AssetRow>(&assets_sql)
        .fetch_all(&state.db)
        .await?;
    let mut visible_category_ids: Vec<Option<i64>> = Vec::new();
    for asset in &assets {
        if asset_visible_to(&state.db, &user, asset).await? {
            visible_category_ids.push(asset.category_id);
        }
    }
    let mut direct: HashMap<i64, i64> = HashMap::new();
    let mut unclassified = 0i64;
    for category_id in &visible_category_ids {
        match category_id {
            Some(id) => *direct.entry(*id).or_insert(0) += 1,
            None => unclassified += 1,
        }
    }
    let mut children: HashMap<i64, Vec<i64>> = HashMap::new();
    for row in &rows {
        if let Some(parent) = row.parent_id {
            children.entry(parent).or_default().push(row.id);
        }
    }
    fn subtree_total(
        node_id: i64,
        direct: &HashMap<i64, i64>,
        children: &HashMap<i64, Vec<i64>>,
        seen: &mut HashSet<i64>,
    ) -> i64 {
        if !seen.insert(node_id) {
            return 0;
        }
        let mut total = *direct.get(&node_id).unwrap_or(&0);
        if let Some(kids) = children.get(&node_id) {
            for kid in kids {
                total += subtree_total(*kid, direct, children, seen);
            }
        }
        seen.remove(&node_id);
        total
    }
    let mut categories: Vec<Value> = rows
        .iter()
        .map(|row| {
            let mut seen = HashSet::new();
            let count = subtree_total(row.id, &direct, &children, &mut seen);
            json!({
                "id": row.id,
                "parent_id": row.parent_id,
                "name": row.name,
                "sort": row.sort_order,
                "count": count,
            })
        })
        .collect();
    categories.sort_by(|a, b| {
        let key = |v: &Value| {
            (
                v.get("parent_id").map(|x| !x.is_null()).unwrap_or(false),
                v.get("parent_id").and_then(|x| x.as_i64()).unwrap_or(0),
                v.get("sort").and_then(|x| x.as_i64()).unwrap_or(0),
                v.get("id").and_then(|x| x.as_i64()).unwrap_or(0),
            )
        };
        key(a).cmp(&key(b))
    });
    Ok(Json(json!({
        "count": categories.len(),
        "total_assets": visible_category_ids.len(),
        "unclassified": unclassified,
        "categories": categories,
    })))
}

async fn create_category(
    State(state): State<AppState>,
    user: AuthUser,
    ApiJson(payload): ApiJson<Value>,
) -> ApiResult<Json<Value>> {
    user.require_teacher()?;
    let obj = payload
        .as_object()
        .ok_or_else(|| ApiError::unprocessable("请求体必须是 JSON 对象"))?;
    let name = obj
        .get("name")
        .and_then(|v| v.as_str())
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .ok_or_else(|| ApiError::unprocessable("目录名称不能为空"))?;
    if name.chars().count() > 64 {
        return Err(ApiError::unprocessable("目录名称不能超过 64 字"));
    }
    let parent_id = match obj.get("parent_id") {
        None | Some(Value::Null) => None,
        Some(Value::Number(n)) => Some(
            n.as_i64()
                .ok_or_else(|| ApiError::unprocessable("parent_id 无效"))?,
        ),
        Some(_) => return Err(ApiError::unprocessable("parent_id 无效")),
    };
    if let Some(parent) = parent_id {
        let exists: Option<(i64,)> = sqlx::query_as("SELECT id FROM asset_categories WHERE id = ?")
            .bind(parent)
            .fetch_optional(&state.db)
            .await?;
        if exists.is_none() {
            return Err(ApiError::not_found("上级目录不存在"));
        }
    }
    let sort = obj
        .get("sort")
        .or_else(|| obj.get("sort_order"))
        .and_then(|v| v.as_i64())
        .unwrap_or(0);
    let duplicate: Option<(i64,)> = match parent_id {
        Some(parent) => {
            sqlx::query_as("SELECT id FROM asset_categories WHERE parent_id = ? AND name = ?")
                .bind(parent)
                .bind(&name)
                .fetch_optional(&state.db)
                .await?
        }
        None => {
            sqlx::query_as("SELECT id FROM asset_categories WHERE parent_id IS NULL AND name = ?")
                .bind(&name)
                .fetch_optional(&state.db)
                .await?
        }
    };
    if duplicate.is_some() {
        return Err(ApiError::conflict("目录名称已存在"));
    }
    let res =
        sqlx::query("INSERT INTO asset_categories(name, parent_id, sort_order) VALUES (?, ?, ?)")
            .bind(&name)
            .bind(parent_id)
            .bind(sort)
            .execute(&state.db)
            .await
            .map_err(|e| {
                if e.to_string().contains("UNIQUE") {
                    ApiError::conflict("目录名称已存在")
                } else {
                    ApiError::from(e)
                }
            })?;
    let id = res.last_insert_rowid();
    Ok(Json(json!({
        "id": id,
        "parent_id": parent_id,
        "name": name,
        "sort": sort,
        "count": 0,
    })))
}

async fn update_category(
    State(state): State<AppState>,
    user: AuthUser,
    Path(category_id): Path<i64>,
    ApiJson(payload): ApiJson<Value>,
) -> ApiResult<Json<Value>> {
    user.require_teacher()?;
    let existing = sqlx::query_as::<_, CategoryRow>(
        "SELECT id, parent_id, name, sort_order FROM asset_categories WHERE id = ?",
    )
    .bind(category_id)
    .fetch_optional(&state.db)
    .await?
    .ok_or_else(|| ApiError::not_found("目录不存在"))?;
    let obj = payload
        .as_object()
        .ok_or_else(|| ApiError::unprocessable("请求体必须是 JSON 对象"))?;
    let name = match obj.get("name") {
        Some(Value::String(s)) => {
            let trimmed = s.trim();
            if trimmed.is_empty() {
                return Err(ApiError::unprocessable("目录名称不能为空"));
            }
            if trimmed.chars().count() > 64 {
                return Err(ApiError::unprocessable("目录名称不能超过 64 字"));
            }
            trimmed.to_string()
        }
        Some(_) => return Err(ApiError::unprocessable("目录名称必须为字符串")),
        None => existing.name.clone(),
    };
    let parent_id = match obj.get("parent_id") {
        None => existing.parent_id,
        Some(Value::Null) => None,
        Some(Value::Number(n)) => Some(
            n.as_i64()
                .ok_or_else(|| ApiError::unprocessable("parent_id 无效"))?,
        ),
        Some(_) => return Err(ApiError::unprocessable("parent_id 无效")),
    };
    if parent_id == Some(category_id) {
        return Err(ApiError::unprocessable("目录不能作为自己的上级目录"));
    }
    if let Some(mut parent) = parent_id {
        let mut guard = 0;
        loop {
            if parent == category_id {
                return Err(ApiError::unprocessable("目录层级无效"));
            }
            let row: Option<(Option<i64>,)> =
                sqlx::query_as("SELECT parent_id FROM asset_categories WHERE id = ?")
                    .bind(parent)
                    .fetch_optional(&state.db)
                    .await?;
            let Some((next,)) = row else {
                return Err(ApiError::not_found("上级目录不存在"));
            };
            match next {
                Some(next_id) if guard < 100 => {
                    parent = next_id;
                    guard += 1;
                }
                _ => break,
            }
        }
    }
    let sort = obj
        .get("sort")
        .or_else(|| obj.get("sort_order"))
        .and_then(|v| v.as_i64())
        .unwrap_or(existing.sort_order);
    let duplicate: Option<(i64,)> =
        match parent_id {
            Some(parent) => {
                sqlx::query_as(
                    "SELECT id FROM asset_categories WHERE parent_id = ? AND name = ? AND id <> ?",
                )
                .bind(parent)
                .bind(&name)
                .bind(category_id)
                .fetch_optional(&state.db)
                .await?
            }
            None => sqlx::query_as(
                "SELECT id FROM asset_categories WHERE parent_id IS NULL AND name = ? AND id <> ?",
            )
            .bind(&name)
            .bind(category_id)
            .fetch_optional(&state.db)
            .await?,
        };
    if duplicate.is_some() {
        return Err(ApiError::conflict("目录名称已存在"));
    }
    sqlx::query("UPDATE asset_categories SET name = ?, parent_id = ?, sort_order = ? WHERE id = ?")
        .bind(&name)
        .bind(parent_id)
        .bind(sort)
        .bind(category_id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({
        "id": category_id,
        "parent_id": parent_id,
        "name": name,
        "sort": sort,
        "count": 0,
    })))
}

async fn delete_category(
    State(state): State<AppState>,
    user: AuthUser,
    Path(category_id): Path<i64>,
) -> ApiResult<Json<Value>> {
    user.require_teacher()?;
    let existing: Option<(i64,)> = sqlx::query_as("SELECT id FROM asset_categories WHERE id = ?")
        .bind(category_id)
        .fetch_optional(&state.db)
        .await?;
    if existing.is_none() {
        return Err(ApiError::not_found("目录不存在"));
    }
    sqlx::query("DELETE FROM asset_categories WHERE id = ?")
        .bind(category_id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({"deleted": category_id})))
}

// ---------------------------------------------------------------------------
// Assets
// ---------------------------------------------------------------------------

pub(crate) fn validate_glb_path_in(config: &Config, glb_path: &str) -> Result<(), String> {
    if glb_path.is_empty()
        || glb_path.contains("..")
        || glb_path.contains('\\')
        || glb_path.starts_with('/')
        || !glb_path.to_ascii_lowercase().ends_with(".glb")
    {
        return Err("GLB 路径非法".to_string());
    }
    let Some(path) = config.resolve_glb_file(glb_path) else {
        return Err("GLB 文件不存在或无法读取".to_string());
    };
    let mut header = [0u8; 12];
    let read_result = std::fs::File::open(&path).and_then(|mut file| file.read(&mut header));
    match read_result {
        Ok(n) if n >= 12 => {
            if &header[0..4] != b"glTF"
                || u32::from_le_bytes([header[4], header[5], header[6], header[7]]) != 2
            {
                return Err("文件不是有效的 GLB 模型".to_string());
            }
        }
        _ => return Err("GLB 文件不存在或无法读取".to_string()),
    }
    Ok(())
}

pub(crate) fn validate_glb_path(config: &Config, glb_path: &str) -> ApiResult<String> {
    let glb_path = glb_path.trim().trim_start_matches('/');
    if glb_path.is_empty() {
        return Ok(String::new());
    }
    if glb_path.contains("..") || glb_path.contains('\\') || glb_path.starts_with('/') {
        return Err(ApiError::unprocessable("GLB 路径非法"));
    }
    if !glb_path.to_ascii_lowercase().ends_with(".glb") {
        return Err(ApiError::unprocessable("三维资产只接受 GLB 模型"));
    }
    validate_glb_path_in(config, glb_path).map_err(ApiError::unprocessable)?;
    Ok(glb_path.to_string())
}

#[derive(Deserialize)]
struct AssetListQuery {
    course_uuid: Option<String>,
    kp_id: Option<i64>,
    include_drafts: Option<bool>,
    summary: Option<bool>,
}

async fn list_assets(
    State(state): State<AppState>,
    user: AuthUser,
    Query(params): Query<AssetListQuery>,
) -> ApiResult<Json<Value>> {
    let include_drafts = params.include_drafts.unwrap_or(false);
    let summary = params.summary.unwrap_or(false);
    let mut filter_course_id: Option<i64> = None;
    if let Some(course_uuid) = params.course_uuid.as_deref().filter(|s| !s.is_empty()) {
        let course = get_course_by_uuid(&state.db, course_uuid).await?;
        ensure_course_visible(&state.db, &user, &course).await?;
        filter_course_id = Some(course.id);
    }
    let mut kp_asset_ids: Option<HashSet<i64>> = None;
    if let Some(kp_id) = params.kp_id {
        let (point, course) = get_point(&state.db, kp_id).await?;
        ensure_course_visible(&state.db, &user, &course).await?;
        let is_editor = can_edit_course(&state.db, &user, &course).await?;
        if !is_editor && point.status != "published" {
            return Ok(Json(json!({"count": 0, "assets": []})));
        }
        let rows: Vec<(i64,)> =
            sqlx::query_as("SELECT asset_id FROM asset_teaching_links WHERE kp_id = ?")
                .bind(kp_id)
                .fetch_all(&state.db)
                .await?;
        kp_asset_ids = Some(rows.into_iter().map(|(id,)| id).collect());
    }
    let sql = format!("{ASSET_SELECT} ORDER BY a.id DESC");
    let rows = sqlx::query_as::<_, AssetRow>(&sql)
        .fetch_all(&state.db)
        .await?;
    let mut assets = Vec::new();
    for row in rows {
        if let Some(course_id) = filter_course_id {
            if row.course_id != Some(course_id) {
                continue;
            }
        }
        if let Some(ids) = &kp_asset_ids {
            if !ids.contains(&row.id) {
                continue;
            }
        }
        let is_owner_or_admin = user.is_admin() || row.owner_id == Some(user.id);
        if row.status != "published" {
            if !include_drafts || !is_owner_or_admin {
                continue;
            }
        }
        if !asset_visible_to(&state.db, &user, &row).await? {
            continue;
        }
        assets.push(if summary {
            asset_summary_payload(&row, &user)
        } else {
            asset_payload(&row, &user, None)
        });
    }
    Ok(Json(json!({"count": assets.len(), "assets": assets})))
}

async fn create_asset(
    State(state): State<AppState>,
    user: AuthUser,
    ApiJson(payload): ApiJson<Value>,
) -> ApiResult<Json<Value>> {
    user.require_teacher()?;
    let obj = payload
        .as_object()
        .ok_or_else(|| ApiError::unprocessable("请求体必须是 JSON 对象"))?;
    let name = obj
        .get("name")
        .and_then(|v| v.as_str())
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .ok_or_else(|| ApiError::unprocessable("资产名称不能为空"))?;
    if name.chars().count() > 255 {
        return Err(ApiError::unprocessable("资产名称不能超过 255 字"));
    }
    let status = obj
        .get("status")
        .and_then(|v| v.as_str())
        .unwrap_or("draft")
        .to_string();
    if !matches!(status.as_str(), "draft" | "published" | "archived") {
        return Err(ApiError::unprocessable("资产状态无效"));
    }
    let description = match obj.get("description") {
        Some(Value::String(s)) => s.clone(),
        Some(Value::Null) | None => String::new(),
        Some(_) => return Err(ApiError::unprocessable("description 必须是字符串")),
    };
    let mut course_id: Option<i64> = None;
    if let Some(course_uuid) = obj.get("course_uuid").and_then(|v| v.as_str()) {
        if !course_uuid.trim().is_empty() {
            let course = get_course_by_uuid(&state.db, course_uuid.trim()).await?;
            if !can_edit_course(&state.db, &user, &course).await? {
                return Err(ApiError::forbidden("无权维护该课程"));
            }
            course_id = Some(course.id);
        }
    }
    let category_id = match obj.get("category_id") {
        None | Some(Value::Null) => None,
        Some(Value::Number(n)) => Some(
            n.as_i64()
                .ok_or_else(|| ApiError::unprocessable("category_id 无效"))?,
        ),
        Some(_) => return Err(ApiError::unprocessable("category_id 无效")),
    };
    if let Some(cat_id) = category_id {
        let exists: Option<(i64,)> = sqlx::query_as("SELECT id FROM asset_categories WHERE id = ?")
            .bind(cat_id)
            .fetch_optional(&state.db)
            .await?;
        if exists.is_none() {
            return Err(ApiError::not_found("目录不存在"));
        }
    }
    let glb_path = match obj.get("glb_path") {
        None | Some(Value::Null) => String::new(),
        Some(Value::String(s)) => validate_glb_path(&state.config, s)?,
        Some(_) => return Err(ApiError::unprocessable("glb_path 必须是字符串")),
    };
    let manifest = match obj.get("manifest") {
        None | Some(Value::Null) => json!({"nodes": {}}),
        Some(v) => normalize_manifest(v).map_err(ApiError::unprocessable)?,
    };
    let manifest_json = serde_json::to_string(&manifest)
        .map_err(|e| ApiError::internal(format!("manifest 序列化失败：{e}")))?;
    let now = crate::db::now_iso();
    let res = sqlx::query(
        "INSERT INTO assets(name, description, course_id, category_id, glb_path, manifest_json, status, owner_id, created_at, updated_at) \
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
    )
    .bind(&name)
    .bind(&description)
    .bind(course_id)
    .bind(category_id)
    .bind(&glb_path)
    .bind(&manifest_json)
    .bind(&status)
    .bind(user.id)
    .bind(&now)
    .bind(&now)
    .execute(&state.db)
    .await?;
    let row = load_asset_by_id(&state.db, res.last_insert_rowid()).await?;
    Ok(Json(asset_payload(&row, &user, None)))
}

async fn get_asset(
    State(state): State<AppState>,
    user: AuthUser,
    Path(asset_id): Path<i64>,
) -> ApiResult<Json<Value>> {
    let asset = load_asset_by_id(&state.db, asset_id).await?;
    if !asset_visible_to(&state.db, &user, &asset).await? {
        return Err(ApiError::not_found("3D 资源不存在"));
    }
    Ok(Json(asset_payload(&asset, &user, None)))
}

async fn update_asset(
    State(state): State<AppState>,
    user: AuthUser,
    Path(asset_id): Path<i64>,
    ApiJson(payload): ApiJson<Value>,
) -> ApiResult<Json<Value>> {
    user.require_teacher()?;
    let asset = load_asset_by_id(&state.db, asset_id).await?;
    if !can_edit_asset(&user, &asset) {
        return Err(ApiError::forbidden("只能修改自己上传的模型"));
    }
    let obj = payload
        .as_object()
        .ok_or_else(|| ApiError::unprocessable("请求体必须是 JSON 对象"))?;
    let mut name = asset.name.clone();
    let mut description = asset.description.clone();
    let mut course_id = asset.course_id;
    let mut category_id = asset.category_id;
    let mut glb_path = asset.glb_path.clone();
    let mut manifest_json = asset.manifest_json.clone();
    let mut status = asset.status.clone();
    let old_manifest = asset_manifest(&asset);
    let mut manifest_changed = false;

    if let Some(v) = obj.get("name") {
        let Some(s) = v.as_str() else {
            return Err(ApiError::unprocessable("资产名称必须为字符串"));
        };
        let trimmed = s.trim();
        if trimmed.is_empty() {
            return Err(ApiError::unprocessable("资产名称不能为空"));
        }
        if trimmed.chars().count() > 255 {
            return Err(ApiError::unprocessable("资产名称不能超过 255 字"));
        }
        name = trimmed.to_string();
    }
    if let Some(v) = obj.get("description") {
        match v {
            Value::String(s) => description = s.clone(),
            Value::Null => description = String::new(),
            _ => return Err(ApiError::unprocessable("description 必须是字符串")),
        }
    }
    if let Some(v) = obj.get("course_uuid") {
        let next_course_id = match v {
            Value::Null => None,
            Value::String(s) if s.trim().is_empty() => None,
            Value::String(s) => {
                let course = get_course_by_uuid(&state.db, s.trim()).await?;
                Some(course)
            }
            _ => return Err(ApiError::unprocessable("course_uuid 无效")),
        };
        let next_id = next_course_id.as_ref().map(|c| c.id);
        if next_id != course_id {
            if let Some(course) = &next_course_id {
                if !can_edit_course(&state.db, &user, course).await? {
                    return Err(ApiError::forbidden("无权维护该课程"));
                }
            }
            course_id = next_id;
        }
    }
    if let Some(v) = obj.get("category_id") {
        let next = match v {
            Value::Null => None,
            Value::Number(n) => Some(
                n.as_i64()
                    .ok_or_else(|| ApiError::unprocessable("category_id 无效"))?,
            ),
            _ => return Err(ApiError::unprocessable("category_id 无效")),
        };
        if let Some(cat_id) = next {
            let exists: Option<(i64,)> =
                sqlx::query_as("SELECT id FROM asset_categories WHERE id = ?")
                    .bind(cat_id)
                    .fetch_optional(&state.db)
                    .await?;
            if exists.is_none() {
                return Err(ApiError::not_found("目录不存在"));
            }
        }
        category_id = next;
    }
    if let Some(v) = obj.get("glb_path") {
        let next = match v {
            Value::Null => String::new(),
            Value::String(s) if s.trim().is_empty() => String::new(),
            Value::String(s) => validate_glb_path(&state.config, s)?,
            _ => return Err(ApiError::unprocessable("glb_path 必须是字符串")),
        };
        glb_path = next;
    }
    if let Some(v) = obj.get("status") {
        let Some(s) = v.as_str() else {
            return Err(ApiError::unprocessable("资产状态无效"));
        };
        if !matches!(s, "draft" | "published" | "archived") {
            return Err(ApiError::unprocessable("资产状态无效"));
        }
        status = s.to_string();
    }
    if let Some(v) = obj.get("manifest") {
        if v.is_null() {
            return Err(ApiError::unprocessable("manifest 必须是 JSON 对象"));
        }
        let normalized = normalize_manifest(v).map_err(ApiError::unprocessable)?;
        manifest_json = serde_json::to_string(&normalized)
            .map_err(|e| ApiError::internal(format!("manifest 序列化失败：{e}")))?;
        manifest_changed = true;
    }
    let now = crate::db::now_iso();
    sqlx::query(
        "UPDATE assets SET name = ?, description = ?, course_id = ?, category_id = ?, \
         glb_path = ?, manifest_json = ?, status = ?, updated_at = ? WHERE id = ?",
    )
    .bind(&name)
    .bind(&description)
    .bind(course_id)
    .bind(category_id)
    .bind(&glb_path)
    .bind(&manifest_json)
    .bind(&status)
    .bind(&now)
    .bind(asset_id)
    .execute(&state.db)
    .await?;
    let mut warnings = Vec::new();
    if manifest_changed {
        let new_manifest =
            serde_json::from_str::<Value>(&manifest_json).unwrap_or_else(|_| json!({"nodes": {}}));
        let _ = old_manifest;
        let valid_nodes = manifest_node_set(&new_manifest);
        warnings =
            teaching_links::prune_invalid_teaching_refs(&state.db, asset_id, &valid_nodes).await?;
    }
    let updated = load_asset_by_id(&state.db, asset_id).await?;
    Ok(Json(asset_payload(&updated, &user, Some(warnings))))
}

async fn delete_asset(
    State(state): State<AppState>,
    user: AuthUser,
    Path(asset_id): Path<i64>,
) -> ApiResult<Json<Value>> {
    user.require_teacher()?;
    let asset = load_asset_by_id(&state.db, asset_id).await?;
    if !can_edit_asset(&user, &asset) {
        return Err(ApiError::forbidden("只能删除自己上传的模型"));
    }
    let (experiment_count,): (i64,) =
        sqlx::query_as("SELECT COUNT(*) FROM experiments WHERE asset_id = ?")
            .bind(asset_id)
            .fetch_one(&state.db)
            .await?;
    if experiment_count > 0 {
        return Err(ApiError::conflict("资产已被虚拟实验引用，不能删除"));
    }
    let (link_count,): (i64,) =
        sqlx::query_as("SELECT COUNT(*) FROM asset_teaching_links WHERE asset_id = ?")
            .bind(asset_id)
            .fetch_one(&state.db)
            .await?;
    sqlx::query("DELETE FROM assets WHERE id = ?")
        .bind(asset_id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({
        "deleted": asset_id,
        "teaching_links_deleted": link_count,
    })))
}

// ---------------------------------------------------------------------------
// Seed import
// ---------------------------------------------------------------------------

async fn resolve_seed_links(
    pool: &SqlitePool,
    course_name: Option<&str>,
    kp_code: Option<&str>,
) -> ApiResult<(Option<i64>, Option<i64>)> {
    let Some(course_name) = course_name.filter(|s| !s.is_empty()) else {
        return Ok((None, None));
    };
    let course: Option<(i64,)> =
        sqlx::query_as("SELECT id FROM courses WHERE name = ? ORDER BY id LIMIT 1")
            .bind(course_name)
            .fetch_optional(pool)
            .await?;
    let Some((course_id,)) = course else {
        return Ok((None, None));
    };
    let kp_id = match kp_code.filter(|s| !s.is_empty()) {
        Some(code) => {
            let row: Option<(i64,)> = sqlx::query_as(
                "SELECT id FROM knowledge_points WHERE course_id = ? AND code = ? LIMIT 1",
            )
            .bind(course_id)
            .bind(code)
            .fetch_optional(pool)
            .await?;
            row.map(|(id,)| id)
        }
        None => None,
    };
    Ok((Some(course_id), kp_id))
}

pub async fn import_seed_assets(
    pool: &SqlitePool,
    config: &Config,
    admin_id: Option<i64>,
) -> ApiResult<Value> {
    let seed_path = config.assets_dir.join("seed.json");
    let seed_text = tokio::fs::read_to_string(&seed_path)
        .await
        .map_err(|e| ApiError::internal(format!("无法读取 {}：{e}", seed_path.display())))?;
    let seed_value: Value = serde_json::from_str(&seed_text)
        .map_err(|e| ApiError::internal(format!("seed.json 解析失败：{e}")))?;
    let seed_entries = seed_value
        .as_array()
        .cloned()
        .ok_or_else(|| ApiError::internal("seed.json 必须是数组"))?;

    let mut report = Map::new();
    report.insert("total".into(), json!(0));
    report.insert("created".into(), json!(0));
    report.insert("updated".into(), json!(0));
    report.insert("skipped".into(), json!(0));
    report.insert("failed".into(), json!(0));
    report.insert("links_created".into(), json!(0));
    report.insert("links_skipped".into(), json!(0));
    report.insert("categories_created".into(), json!(0));
    report.insert("errors".into(), json!([]));
    report.insert("warnings".into(), json!([]));

    let seeded_categories = seed_categories(pool).await?;
    report.insert("categories_created".into(), json!(seeded_categories));

    let entries: Vec<Value> = seed_entries;
    report.insert("total".into(), json!(entries.len()));

    let mut errors: Vec<String> = Vec::new();
    let mut warnings: Vec<String> = Vec::new();
    for entry in entries {
        let Some(obj) = entry.as_object() else {
            errors.push("seed 条目必须是对象".into());
            let failed = report.get("failed").and_then(|v| v.as_i64()).unwrap_or(0) + 1;
            report.insert("failed".into(), json!(failed));
            continue;
        };
        let Some(name) = obj
            .get("name")
            .and_then(|v| v.as_str())
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
        else {
            errors.push("seed 条目缺少 name".into());
            let failed = report.get("failed").and_then(|v| v.as_i64()).unwrap_or(0) + 1;
            report.insert("failed".into(), json!(failed));
            continue;
        };
        let course_name = obj.get("course").and_then(|v| v.as_str());
        let kp_code = obj.get("kp_code").and_then(|v| v.as_str());
        let category_name = obj.get("category").and_then(|v| v.as_str());
        let status = obj
            .get("status")
            .and_then(|v| v.as_str())
            .unwrap_or("draft")
            .to_string();
        let glb_rel = obj
            .get("glb")
            .and_then(|v| v.as_str())
            .filter(|s| !s.is_empty());

        let manifest_path = config
            .assets_dir
            .join("manifests")
            .join(format!("{name}.json"));
        let manifest_result: Result<Value, String> =
            match tokio::fs::read_to_string(&manifest_path).await {
                Ok(text) => match serde_json::from_str::<Value>(&text) {
                    Ok(value) => normalize_manifest(&value),
                    Err(e) => Err(format!("manifest 解析失败：{e}")),
                },
                Err(e) => Err(format!(
                    "无法读取 manifest {}：{e}",
                    manifest_path.display()
                )),
            };
        let manifest = match manifest_result {
            Ok(value) => value,
            Err(message) => {
                errors.push(format!("{name}：{message}"));
                let failed = report.get("failed").and_then(|v| v.as_i64()).unwrap_or(0) + 1;
                report.insert("failed".into(), json!(failed));
                continue;
            }
        };
        let glb_path = match glb_rel {
            Some(rel) => match validate_glb_path(config, rel) {
                Ok(path) => path,
                Err(err) => {
                    errors.push(format!("{name}：{}", err.message));
                    let failed = report.get("failed").and_then(|v| v.as_i64()).unwrap_or(0) + 1;
                    report.insert("failed".into(), json!(failed));
                    continue;
                }
            },
            None => String::new(),
        };
        let manifest_json = match serde_json::to_string(&manifest) {
            Ok(s) => s,
            Err(e) => {
                errors.push(format!("{name}：manifest 序列化失败：{e}"));
                let failed = report.get("failed").and_then(|v| v.as_i64()).unwrap_or(0) + 1;
                report.insert("failed".into(), json!(failed));
                continue;
            }
        };

        let existing: Option<(i64, String)> = sqlx::query_as(
            "SELECT id, manifest_json FROM assets WHERE name = ? ORDER BY id LIMIT 1",
        )
        .bind(&name)
        .fetch_optional(pool)
        .await?;
        let (course_id, kp_id) = resolve_seed_links(pool, course_name, kp_code).await?;
        if let Some((asset_id, old_manifest_json)) = existing {
            let now = crate::db::now_iso();
            if old_manifest_json != manifest_json {
                sqlx::query(
                    "UPDATE assets SET glb_path = ?, manifest_json = ?, updated_at = ? WHERE id = ?",
                )
                .bind(&glb_path)
                .bind(&manifest_json)
                .bind(&now)
                .bind(asset_id)
                .execute(pool)
                .await?;
                let updated = report.get("updated").and_then(|v| v.as_i64()).unwrap_or(0) + 1;
                report.insert("updated".into(), json!(updated));
            } else {
                let skipped = report.get("skipped").and_then(|v| v.as_i64()).unwrap_or(0) + 1;
                report.insert("skipped".into(), json!(skipped));
            }
            if let Some(kp_id) = kp_id {
                let res = sqlx::query(
                    "INSERT OR IGNORE INTO asset_teaching_links(kp_id, asset_id, display_role, display_order, \
                     focus_nodes_json, node_notes_json, learning_note, created_by, created_at, updated_at) \
                     VALUES (?, ?, 'supplementary', 10, '[]', '{}', '', ?, ?, ?)",
                )
                .bind(kp_id)
                .bind(asset_id)
                .bind(admin_id)
                .bind(&now)
                .bind(&now)
                .execute(pool)
                .await?;
                if res.rows_affected() > 0 {
                    let created = report
                        .get("links_created")
                        .and_then(|v| v.as_i64())
                        .unwrap_or(0)
                        + 1;
                    report.insert("links_created".into(), json!(created));
                } else {
                    let skipped_links = report
                        .get("links_skipped")
                        .and_then(|v| v.as_i64())
                        .unwrap_or(0)
                        + 1;
                    report.insert("links_skipped".into(), json!(skipped_links));
                }
            }
            continue;
        }
        let category_id = match category_name {
            Some(cat) if !cat.trim().is_empty() => {
                let (id, is_new) = ensure_category_by_name(pool, cat.trim()).await?;
                if is_new {
                    let created = report
                        .get("categories_created")
                        .and_then(|v| v.as_i64())
                        .unwrap_or(0)
                        + 1;
                    report.insert("categories_created".into(), json!(created));
                }
                Some(id)
            }
            _ => None,
        };
        let now = crate::db::now_iso();
        let res = sqlx::query(
            "INSERT INTO assets(name, description, course_id, category_id, glb_path, manifest_json, status, owner_id, created_at, updated_at) \
             VALUES (?, '', ?, ?, ?, ?, ?, ?, ?, ?)",
        )
        .bind(&name)
        .bind(course_id)
        .bind(category_id)
        .bind(&glb_path)
        .bind(&manifest_json)
        .bind(&status)
        .bind(admin_id)
        .bind(&now)
        .bind(&now)
        .execute(pool)
        .await;
        let asset_id = match res {
            Ok(result) => result.last_insert_rowid(),
            Err(err) => {
                errors.push(format!("{name}：写入资产失败：{err}"));
                let failed = report.get("failed").and_then(|v| v.as_i64()).unwrap_or(0) + 1;
                report.insert("failed".into(), json!(failed));
                continue;
            }
        };
        if course_id.is_none() && course_name.is_some() {
            warnings.push(format!(
                "{name}：未找到课程「{}」",
                course_name.unwrap_or("")
            ));
        }
        if kp_id.is_none() && kp_code.is_some() {
            warnings.push(format!(
                "{name}：未找到知识点编码「{}」",
                kp_code.unwrap_or("")
            ));
        }
        if let Some(kp_id) = kp_id {
            let res = sqlx::query(
                "INSERT OR IGNORE INTO asset_teaching_links(kp_id, asset_id, display_role, display_order, \
                 focus_nodes_json, node_notes_json, learning_note, created_by, created_at, updated_at) \
                 VALUES (?, ?, 'supplementary', 10, '[]', '{}', '', ?, ?, ?)",
            )
            .bind(kp_id)
            .bind(asset_id)
            .bind(admin_id)
            .bind(&now)
            .bind(&now)
            .execute(pool)
            .await?;
            if res.rows_affected() > 0 {
                let created = report
                    .get("links_created")
                    .and_then(|v| v.as_i64())
                    .unwrap_or(0)
                    + 1;
                report.insert("links_created".into(), json!(created));
            } else {
                let skipped_links = report
                    .get("links_skipped")
                    .and_then(|v| v.as_i64())
                    .unwrap_or(0)
                    + 1;
                report.insert("links_skipped".into(), json!(skipped_links));
            }
        }
        let created = report.get("created").and_then(|v| v.as_i64()).unwrap_or(0) + 1;
        report.insert("created".into(), json!(created));
    }
    report.insert("errors".into(), json!(errors));
    report.insert("warnings".into(), json!(warnings));
    let created = report.get("created").and_then(|v| v.as_i64()).unwrap_or(0);
    let skipped = report.get("skipped").and_then(|v| v.as_i64()).unwrap_or(0);
    report.insert("created_assets".into(), json!(created));
    report.insert("skipped_assets".into(), json!(skipped));

    let builtin_report =
        crate::experiments::builtins::seed_builtin_experiments(pool, config, admin_id).await?;
    report.insert("builtin_experiments".into(), builtin_report);
    Ok(Value::Object(report))
}

use std::path::{Component, Path as FsPath, PathBuf};

use axum::extract::{DefaultBodyLimit, Path, State};
use axum::http::{header, HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use serde_json::{json, Value};
use uuid::Uuid;

use crate::app::AppState;
use crate::auth::tokens::AuthUser;
use crate::error::{ApiError, ApiResult};

const MAX_GLB_BYTES: usize = 50 * 1024 * 1024;

pub fn router() -> Router<AppState> {
    Router::new()
        .route(
            "/assets3d/models",
            get(list_models).post(
                post(upload_model).layer(DefaultBodyLimit::max(MAX_GLB_BYTES + 16 * 1024 * 1024)),
            ),
        )
        .route("/assets3d/models/{*path}", get(download_model))
}

fn normalize_relative(raw: &str) -> Result<String, ApiError> {
    let trimmed = raw.trim().replace('\\', "/");
    if trimmed.is_empty() {
        return Err(ApiError::unprocessable("GLB 路径不能为空"));
    }
    let path = FsPath::new(&trimmed);
    if path.is_absolute() {
        return Err(ApiError::unprocessable("GLB 路径必须为相对路径"));
    }
    let mut parts: Vec<String> = Vec::new();
    for component in path.components() {
        match component {
            Component::Normal(part) => {
                let text = part
                    .to_str()
                    .ok_or_else(|| ApiError::unprocessable("GLB 路径包含非法字符"))?;
                if text.is_empty() || text == "." || text == ".." {
                    return Err(ApiError::unprocessable("GLB 路径非法"));
                }
                parts.push(text.to_string());
            }
            _ => return Err(ApiError::unprocessable("GLB 路径非法")),
        }
    }
    if parts.is_empty() {
        return Err(ApiError::unprocessable("GLB 路径不能为空"));
    }
    let relative = parts.join("/");
    if !relative.to_ascii_lowercase().ends_with(".glb") {
        return Err(ApiError::unprocessable("三维资产只接受 GLB 模型"));
    }
    Ok(relative)
}

fn is_valid_glb(bytes: &[u8]) -> bool {
    bytes.len() >= 12
        && &bytes[0..4] == b"glTF"
        && u32::from_le_bytes([bytes[4], bytes[5], bytes[6], bytes[7]]) == 2
}

async fn collect_glbs(base: &FsPath) -> Vec<String> {
    let mut items: Vec<String> = Vec::new();
    let mut stack: Vec<PathBuf> = vec![base.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let Ok(mut reader) = tokio::fs::read_dir(&dir).await else {
            continue;
        };
        while let Ok(Some(entry)) = reader.next_entry().await {
            let path = entry.path();
            let Ok(file_type) = entry.file_type().await else {
                continue;
            };
            if file_type.is_dir() {
                stack.push(path);
            } else if file_type.is_file()
                && path
                    .extension()
                    .and_then(|e| e.to_str())
                    .map(|ext| ext.eq_ignore_ascii_case("glb"))
                    .unwrap_or(false)
            {
                if let Ok(rel) = path.strip_prefix(base) {
                    if let Some(text) = rel.to_str() {
                        items.push(text.replace('\\', "/"));
                    }
                }
            }
        }
    }
    items
}

async fn list_models(State(state): State<AppState>, user: AuthUser) -> ApiResult<Json<Value>> {
    // Only expose model files that belong to assets the user may see.
    let assets = crate::assets::all_assets(&state.db).await?;
    let mut items: Vec<String> = Vec::new();
    for asset in &assets {
        if asset.glb_path.trim().is_empty() {
            continue;
        }
        if crate::assets::asset_visible_to(&state.db, &user, asset).await? {
            items.push(asset.glb_path.clone());
        }
    }
    if user.is_teacher() {
        // Teachers may pick any uploaded model even before it is attached to an asset.
        items.extend(collect_glbs(&state.config.uploaded_glb_dir()).await);
    }
    items.sort();
    items.dedup();
    Ok(Json(json!({"count": items.len(), "models": items})))
}

async fn upload_model(
    State(state): State<AppState>,
    user: AuthUser,
    mut multipart: axum::extract::Multipart,
) -> ApiResult<Json<Value>> {
    user.require_teacher()?;
    let mut filename = String::new();
    let mut requested_path = String::new();
    let mut bytes: Option<bytes::Bytes> = None;
    while let Some(field) = multipart
        .next_field()
        .await
        .map_err(|e| ApiError::bad_request(format!("上传表单无效：{e}")))?
    {
        match field.name() {
            Some("file") => {
                filename = field.file_name().unwrap_or("model.glb").to_string();
                let data = field
                    .bytes()
                    .await
                    .map_err(|e| ApiError::bad_request(format!("读取上传文件失败：{e}")))?;
                if data.len() > MAX_GLB_BYTES {
                    return Err(ApiError::new(
                        StatusCode::PAYLOAD_TOO_LARGE,
                        "file_too_large",
                        "文件超过 50MB 限制",
                    ));
                }
                bytes = Some(data);
            }
            Some("glb_path") => {
                requested_path = field.text().await.unwrap_or_default();
            }
            _ => {}
        }
    }
    let Some(data) = bytes else {
        return Err(ApiError::bad_request("缺少文件字段 file"));
    };
    if data.is_empty() {
        return Err(ApiError::unprocessable("文件不能为空"));
    }
    if !is_valid_glb(&data) {
        return Err(ApiError::unprocessable("文件不是有效的 GLB 模型"));
    }
    let requested = if requested_path.trim().is_empty() {
        let stem = FsPath::new(&filename)
            .file_stem()
            .and_then(|s| s.to_str())
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| "model".to_string());
        let safe_stem: String = stem
            .chars()
            .map(|c| {
                if c.is_alphanumeric() || matches!(c, '-' | '_' | ' ') {
                    c
                } else {
                    '_'
                }
            })
            .collect();
        format!("上传/{}.glb", safe_stem.trim())
    } else {
        requested_path
    };
    let relative = normalize_relative(&requested)?;
    let base = state.config.uploaded_glb_dir();
    let mut target = base.join(&relative);
    if target.exists()
        || state
            .config
            .assets_dir
            .join("models")
            .join(&relative)
            .exists()
    {
        let stem = target
            .file_stem()
            .and_then(|s| s.to_str())
            .unwrap_or("model")
            .to_string();
        let parent = target.parent().map(|p| p.to_path_buf());
        let unique = format!("{}-{}.glb", stem, &Uuid::new_v4().simple().to_string()[..8]);
        target = match parent {
            Some(parent) => parent.join(unique),
            None => base.join(unique),
        };
    }
    let final_relative = target
        .strip_prefix(&base)
        .ok()
        .and_then(|p| p.to_str())
        .map(|s| s.replace('\\', "/"))
        .ok_or_else(|| ApiError::internal("生成 GLB 路径失败"))?;
    if let Some(parent) = target.parent() {
        tokio::fs::create_dir_all(parent)
            .await
            .map_err(|e| ApiError::internal(format!("无法创建模型目录：{e}")))?;
    }
    tokio::fs::write(&target, &data)
        .await
        .map_err(|e| ApiError::internal(format!("写入模型文件失败：{e}")))?;
    Ok(Json(json!({
        "glb_path": final_relative,
        "size": data.len(),
    })))
}

async fn download_model(
    State(state): State<AppState>,
    user: AuthUser,
    Path(path): Path<String>,
) -> ApiResult<Response> {
    let relative = normalize_relative(&path)?;
    // Raw GLB files follow the same visibility rules as asset details: the file
    // must be referenced by at least one asset visible to the caller.
    let referencing: Vec<(i64,)> = sqlx::query_as("SELECT id FROM assets WHERE glb_path = ?")
        .bind(&relative)
        .fetch_all(&state.db)
        .await?;
    let mut allowed = false;
    for (asset_id,) in referencing {
        if let Ok(asset) = crate::assets::load_asset_by_id(&state.db, asset_id).await {
            if crate::assets::asset_visible_to(&state.db, &user, &asset).await? {
                allowed = true;
                break;
            }
        }
    }
    if !allowed {
        return Err(ApiError::not_found("模型文件不存在"));
    }
    let Some(target) = state.config.resolve_glb_file(&relative) else {
        return Err(ApiError::not_found("模型文件不存在"));
    };
    let data = tokio::fs::read(&target)
        .await
        .map_err(|_| ApiError::not_found("模型文件不存在"))?;
    let mut headers = HeaderMap::new();
    headers.insert(header::CONTENT_TYPE, "model/gltf-binary".parse().unwrap());
    headers.insert(
        header::CACHE_CONTROL,
        "private, max-age=300".parse().unwrap(),
    );
    Ok((headers, data).into_response())
}

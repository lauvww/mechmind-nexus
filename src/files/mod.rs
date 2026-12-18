pub mod references;
pub mod storage;

use axum::extract::{DefaultBodyLimit, Multipart, Path, State};
use axum::http::{header, HeaderMap};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use serde_json::{json, Value};
use uuid::Uuid;

use crate::app::AppState;
use crate::auth::tokens::AuthUser;
use crate::error::{ApiError, ApiResult};
use crate::files::references::{
    get_media, is_media_referenced, student_owns_submission_attachment,
    teacher_can_access_attachment, MediaRow,
};

const MAX_UPLOAD_BYTES: usize = 50 * 1024 * 1024;

/// Multipart bodies carry the raw file plus form fields; business checks enforce
/// the 50 MB per-file limit, so the HTTP body limit leaves headroom for framing.
const UPLOAD_BODY_LIMIT: usize = 100 * 1024 * 1024;

pub fn router() -> Router<AppState> {
    Router::new()
        .route(
            "/media",
            post(upload_media)
                .layer(DefaultBodyLimit::max(UPLOAD_BODY_LIMIT))
                .get(list_media),
        )
        .route(
            "/media/{media_uuid}",
            get(download_media).delete(delete_media),
        )
}

fn media_json(row: &MediaRow) -> Value {
    json!({
        "id": row.id,
        "media_uuid": row.media_uuid,
        "filename": row.filename,
        "mime": row.mime,
        "size": row.size,
        "url": format!("/api/media/{}", row.media_uuid),
        "created_at": row.created_at,
    })
}

async fn upload_media(
    State(state): State<AppState>,
    user: AuthUser,
    mut multipart: Multipart,
) -> ApiResult<Json<Value>> {
    storage::ensure_upload_dir(&state.config).await?;
    let mut filename = String::new();
    let mut mime = String::new();
    let mut bytes: Option<bytes::Bytes> = None;
    while let Some(field) = multipart
        .next_field()
        .await
        .map_err(|e| ApiError::bad_request(format!("上传表单无效：{e}")))?
    {
        if field.name() != Some("file") {
            continue;
        }
        filename = field.file_name().unwrap_or("upload.bin").to_string();
        mime = field
            .content_type()
            .unwrap_or("application/octet-stream")
            .to_string();
        let data = field
            .bytes()
            .await
            .map_err(|e| ApiError::bad_request(format!("读取上传文件失败：{e}")))?;
        if data.len() > MAX_UPLOAD_BYTES {
            return Err(ApiError::new(
                axum::http::StatusCode::PAYLOAD_TOO_LARGE,
                "file_too_large",
                "文件超过 50MB 限制",
            ));
        }
        bytes = Some(data);
        break;
    }
    let Some(data) = bytes else {
        return Err(ApiError::bad_request("缺少文件字段 file"));
    };
    if data.is_empty() {
        return Err(ApiError::unprocessable("文件不能为空"));
    }
    if !storage::allowed_media_name(&filename, &mime) {
        return Err(ApiError::unprocessable(
            "不支持的文件类型（三维模型请通过 /api/assets3d/models 上传）",
        ));
    }
    let uuid = Uuid::new_v4().to_string();
    let ext = std::path::Path::new(&filename)
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("bin");
    let stored_name = format!("{}.{}", Uuid::new_v4().simple(), ext);
    let path = storage::upload_path(&state.config, &stored_name)?;
    tokio::fs::write(&path, &data)
        .await
        .map_err(|e| ApiError::internal(format!("写入文件失败：{e}")))?;
    let sha = storage::sha256_hex(&data);
    let now = crate::db::now_iso();
    let res = sqlx::query(
        "INSERT INTO media_files(media_uuid, filename, mime, size, stored_name, sha256, uploaded_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
    )
    .bind(&uuid)
    .bind(&filename)
    .bind(&mime)
    .bind(data.len() as i64)
    .bind(&stored_name)
    .bind(&sha)
    .bind(user.id)
    .bind(&now)
    .execute(&state.db)
    .await;
    if let Err(err) = res {
        let _ = tokio::fs::remove_file(&path).await;
        return Err(err.into());
    }
    let row = get_media(&state.db, &uuid).await?;
    Ok(Json(media_json(&row)))
}

async fn list_media(State(state): State<AppState>, user: AuthUser) -> ApiResult<Json<Value>> {
    let rows: Vec<MediaRow> = if user.is_admin() {
        sqlx::query_as("SELECT id, media_uuid, filename, mime, size, stored_name, sha256, uploaded_by, created_at FROM media_files ORDER BY id DESC")
            .fetch_all(&state.db)
            .await?
    } else {
        sqlx::query_as("SELECT id, media_uuid, filename, mime, size, stored_name, sha256, uploaded_by, created_at FROM media_files WHERE uploaded_by = ? ORDER BY id DESC")
            .bind(user.id)
            .fetch_all(&state.db)
            .await?
    };
    let media: Vec<Value> = rows.iter().map(media_json).collect();
    Ok(Json(json!({"count": media.len(), "media": media})))
}

async fn can_access_media(state: &AppState, user: &AuthUser, row: &MediaRow) -> ApiResult<bool> {
    if user.is_admin() || row.uploaded_by == Some(user.id) {
        return Ok(true);
    }
    if user.is_teacher() && teacher_can_access_attachment(&state.db, user.id, row.id).await? {
        return Ok(true);
    }
    if student_owns_submission_attachment(&state.db, user.id, row.id).await? {
        return Ok(true);
    }
    Ok(false)
}

async fn download_media(
    State(state): State<AppState>,
    user: AuthUser,
    Path(media_uuid): Path<String>,
) -> ApiResult<Response> {
    let row = get_media(&state.db, &media_uuid).await?;
    if !can_access_media(&state, &user, &row).await? {
        return Err(ApiError::forbidden("无权访问该文件"));
    }
    let path = storage::upload_path(&state.config, &row.stored_name)?;
    let data = tokio::fs::read(&path)
        .await
        .map_err(|_| ApiError::not_found("文件不存在"))?;
    let mut headers = HeaderMap::new();
    headers.insert(
        header::CONTENT_TYPE,
        row.mime
            .parse()
            .unwrap_or_else(|_| "application/octet-stream".parse().unwrap()),
    );
    headers.insert(
        header::CACHE_CONTROL,
        "private, max-age=300".parse().unwrap(),
    );
    Ok((headers, data).into_response())
}

async fn delete_media(
    State(state): State<AppState>,
    user: AuthUser,
    Path(media_uuid): Path<String>,
) -> ApiResult<Json<Value>> {
    let row = get_media(&state.db, &media_uuid).await?;
    if !user.is_admin() && row.uploaded_by != Some(user.id) {
        return Err(ApiError::forbidden("无权删除该文件"));
    }
    if is_media_referenced(&state.db, row.id).await? {
        return Err(ApiError::conflict("文件正在被使用，不能删除"));
    }
    sqlx::query("DELETE FROM media_files WHERE id = ?")
        .bind(row.id)
        .execute(&state.db)
        .await?;
    if let Ok(path) = storage::upload_path(&state.config, &row.stored_name) {
        let _ = tokio::fs::remove_file(path).await;
    }
    Ok(Json(json!({"ok": true})))
}

use std::path::{Path, PathBuf};

use crate::config::Config;
use crate::error::{ApiError, ApiResult};

pub fn safe_join(base: &Path, name: &str) -> ApiResult<PathBuf> {
    if name.is_empty() || name.contains('/') || name.contains('\\') || name.contains("..") {
        return Err(ApiError::bad_request("非法文件名"));
    }
    Ok(base.join(name))
}

pub fn upload_path(config: &Config, stored_name: &str) -> ApiResult<PathBuf> {
    safe_join(&config.upload_dir, stored_name)
}

pub async fn ensure_upload_dir(config: &Config) -> ApiResult<()> {
    tokio::fs::create_dir_all(&config.upload_dir)
        .await
        .map_err(|e| ApiError::internal(format!("无法创建上传目录：{e}")))
}

pub fn sha256_hex(bytes: &[u8]) -> String {
    use sha2::{Digest, Sha256};
    let mut hasher = Sha256::new();
    hasher.update(bytes);
    hex::encode(hasher.finalize())
}

/// media_files 只接收图片 / 文本 / JSON 等用户上传（学生作业附件、图片等）；
/// GLB 属于三维资产，只存放于 assets3d/models，通过 `/api/assets3d/models` 上传。
pub fn allowed_media_name(filename: &str, mime: &str) -> bool {
    let lower = filename.to_ascii_lowercase();
    let ext_ok = [
        ".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".txt", ".md", ".json",
    ]
    .iter()
    .any(|ext| lower.ends_with(ext));
    let mime_ok = mime.starts_with("image/")
        || mime.starts_with("text/")
        || mime == "application/json"
        || mime == "application/octet-stream";
    ext_ok && mime_ok
}

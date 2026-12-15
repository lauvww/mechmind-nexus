use sqlx::SqlitePool;

use crate::error::{ApiError, ApiResult};

#[derive(Debug, Clone, sqlx::FromRow)]
pub struct MediaRow {
    pub id: i64,
    pub media_uuid: String,
    pub filename: String,
    pub mime: String,
    pub size: i64,
    pub stored_name: String,
    pub sha256: String,
    pub uploaded_by: Option<i64>,
    pub created_at: String,
}

pub async fn get_media(pool: &SqlitePool, uuid: &str) -> ApiResult<MediaRow> {
    sqlx::query_as::<_, MediaRow>(
        "SELECT id, media_uuid, filename, mime, size, stored_name, sha256, uploaded_by, created_at FROM media_files WHERE media_uuid = ?",
    )
    .bind(uuid)
    .fetch_optional(pool)
    .await?
    .ok_or_else(|| ApiError::not_found("文件不存在"))
}

pub async fn is_media_referenced(pool: &SqlitePool, media_id: i64) -> ApiResult<bool> {
    // 三维资产 GLB 已迁到 assets3d/models + assets.glb_path，media_files 只服务
    // 学生作业附件/图片等用户上传，不再被 assets 表引用。
    let (attachments,): (i64,) =
        sqlx::query_as("SELECT COUNT(*) FROM submission_attachments WHERE media_id = ?")
            .bind(media_id)
            .fetch_one(pool)
            .await?;
    Ok(attachments > 0)
}

/// True when the user is an active teacher of an offering containing a task
/// whose submission references this media.
pub async fn teacher_can_access_attachment(
    pool: &SqlitePool,
    user_id: i64,
    media_id: i64,
) -> ApiResult<bool> {
    let (count,): (i64,) = sqlx::query_as(
        "SELECT COUNT(*) FROM submission_attachments sa \
         JOIN task_submissions ts ON ts.id = sa.submission_id \
         JOIN teaching_tasks tt ON tt.id = ts.task_id \
         JOIN offering_teachers ot ON ot.offering_id = tt.offering_id \
         WHERE sa.media_id = ? AND ot.teacher_id = ? AND ot.is_active = 1",
    )
    .bind(media_id)
    .bind(user_id)
    .fetch_one(pool)
    .await?;
    Ok(count > 0)
}

pub async fn student_owns_submission_attachment(
    pool: &SqlitePool,
    user_id: i64,
    media_id: i64,
) -> ApiResult<bool> {
    let (count,): (i64,) = sqlx::query_as(
        "SELECT COUNT(*) FROM submission_attachments sa JOIN task_submissions ts ON ts.id = sa.submission_id WHERE sa.media_id = ? AND ts.student_id = ?",
    )
    .bind(media_id)
    .bind(user_id)
    .fetch_one(pool)
    .await?;
    Ok(count > 0)
}

/// Validate that attachment UUIDs exist, belong to the submitting student, and
/// are not already bound to someone else's submission. Returns media ids.
pub async fn validate_attachments_for_student(
    tx: &mut sqlx::Transaction<'_, sqlx::Sqlite>,
    student_id: i64,
    attachment_uuids: &[String],
    submission_id: Option<i64>,
) -> ApiResult<Vec<i64>> {
    let mut ids = Vec::new();
    for uuid in attachment_uuids {
        let row: Option<(i64, Option<i64>, String)> = sqlx::query_as(
            "SELECT id, uploaded_by, filename FROM media_files WHERE media_uuid = ?",
        )
        .bind(uuid)
        .fetch_optional(&mut **tx)
        .await?;
        let Some((media_id, uploaded_by, filename)) = row else {
            return Err(ApiError::unprocessable(format!("附件不存在：{uuid}")));
        };
        if uploaded_by != Some(student_id) {
            return Err(ApiError::forbidden(format!("无权引用附件：{filename}")));
        }
        // Existing reference to another submission is not allowed; own submission can be updated.
        let existing: Vec<(i64,)> =
            sqlx::query_as("SELECT submission_id FROM submission_attachments WHERE media_id = ?")
                .bind(media_id)
                .fetch_all(&mut **tx)
                .await?;
        if existing.iter().any(|(sid,)| Some(*sid) != submission_id) {
            return Err(ApiError::conflict("附件已被其他提交引用"));
        }
        ids.push(media_id);
    }
    Ok(ids)
}

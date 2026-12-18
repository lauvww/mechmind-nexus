use argon2::password_hash::rand_core::OsRng;
use argon2::password_hash::{PasswordHash, PasswordHasher, PasswordVerifier, SaltString};
use argon2::Argon2;
use serde::Serialize;

use crate::error::{ApiError, ApiResult};

pub fn hash_password(password: &str) -> ApiResult<String> {
    if password.chars().count() < 8 {
        return Err(ApiError::unprocessable("密码至少 8 位"));
    }
    let salt = SaltString::generate(&mut OsRng);
    Argon2::default()
        .hash_password(password.as_bytes(), &salt)
        .map(|h| h.to_string())
        .map_err(|e| ApiError::internal(format!("密码哈希失败：{e}")))
}

pub fn verify_password(password: &str, hash: &str) -> bool {
    // Imported legacy accounts keep bcrypt ($2a/$2b/$2y) hashes; new hashes are Argon2.
    if hash.starts_with("$2") {
        return bcrypt::verify(password, hash).unwrap_or(false);
    }
    PasswordHash::new(hash)
        .ok()
        .map(|parsed| {
            Argon2::default()
                .verify_password(password.as_bytes(), &parsed)
                .is_ok()
        })
        .unwrap_or(false)
}

#[derive(Debug, Clone, Serialize, sqlx::FromRow)]
pub struct UserPublic {
    pub id: i64,
    pub email: String,
    pub username: String,
    pub role: String,
    pub is_active: bool,
    pub avatar: String,
    pub bio: String,
    pub created_at: String,
}

pub async fn get_user_public(pool: &sqlx::SqlitePool, id: i64) -> ApiResult<UserPublic> {
    sqlx::query_as::<_, UserPublic>(
        "SELECT id, email, username, role, CAST(is_active AS INTEGER) != 0 AS is_active, avatar, bio, created_at FROM users WHERE id = ?",
    )
    .bind(id)
    .fetch_optional(pool)
    .await?
    .ok_or_else(|| ApiError::not_found("用户不存在"))
}

pub async fn ensure_seed_admin(
    pool: &sqlx::SqlitePool,
    email: &str,
    username: &str,
    password: &str,
) -> ApiResult<Option<i64>> {
    if email.trim().is_empty() || password.is_empty() {
        return Err(ApiError::bad_request(
            "初始化管理员需要 MECHMIND_ADMIN_EMAIL 与 MECHMIND_ADMIN_PASSWORD",
        ));
    }
    let existing: Option<(i64,)> =
        sqlx::query_as("SELECT id FROM users WHERE role = 'admin' ORDER BY id LIMIT 1")
            .fetch_optional(pool)
            .await?;
    if existing.is_some() {
        return Ok(None);
    }
    let username = username.trim();
    let username = if username.is_empty() {
        "管理员"
    } else {
        username
    };
    let hash = hash_password(password)?;
    let now = crate::db::now_iso();
    let res = sqlx::query(
        "INSERT INTO users(email, username, password_hash, role, is_active, token_version, avatar, bio, created_at, updated_at) VALUES (?, ?, ?, 'admin', 1, 0, '', '', ?, ?)",
    )
    .bind(email.trim().to_lowercase())
    .bind(username)
    .bind(hash)
    .bind(&now)
    .bind(&now)
    .execute(pool)
    .await?;
    Ok(Some(res.last_insert_rowid()))
}

pub mod tokens;
pub mod users;

use axum::extract::State;
use axum::routing::{get, patch, post};
use axum::{Json, Router};
use serde::{Deserialize, Serialize};

use crate::app::AppState;
use crate::error::{ApiError, ApiJson, ApiResult};
use tokens::{create_token, AuthUser};
use users::{get_user_public, hash_password, verify_password, UserPublic};

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/auth/register", post(register))
        .route("/auth/login", post(login))
        .route("/auth/me", get(me))
        .route("/auth/change-password", post(change_password))
        .route("/auth/users", get(list_users))
        .route("/auth/users/{user_id}", patch(update_user))
}

#[derive(Deserialize)]
struct RegisterRequest {
    email: String,
    password: String,
    username: String,
}

#[derive(Deserialize)]
struct LoginRequest {
    identifier: String,
    password: String,
}

#[derive(Serialize)]
struct LoginResult {
    access_token: String,
    token_type: String,
    user: UserPublic,
}

async fn register(
    State(state): State<AppState>,
    ApiJson(payload): ApiJson<RegisterRequest>,
) -> ApiResult<Json<LoginResult>> {
    let email = payload.email.trim().to_lowercase();
    if !email.contains('@') || email.len() < 5 {
        return Err(ApiError::unprocessable("邮箱格式无效"));
    }
    let username = payload.username.trim();
    if username.is_empty() {
        return Err(ApiError::unprocessable("用户名不能为空"));
    }
    let hash = hash_password(&payload.password)?;
    let now = crate::db::now_iso();
    let res = sqlx::query(
        "INSERT INTO users(email, username, password_hash, role, is_active, token_version, avatar, bio, created_at, updated_at) VALUES (?, ?, ?, 'student', 1, 0, '', '', ?, ?)",
    )
    .bind(&email)
    .bind(username)
    .bind(hash)
    .bind(&now)
    .bind(&now)
    .execute(&state.db)
    .await
    .map_err(|e| if e.to_string().contains("UNIQUE") { ApiError::conflict("邮箱已被注册") } else { ApiError::from(e) })?;
    let user = get_user_public(&state.db, res.last_insert_rowid()).await?;
    let token = create_token(
        user.id,
        &user.role,
        0,
        &state.config.jwt_secret,
        state.config.access_token_minutes,
    )?;
    Ok(Json(LoginResult {
        access_token: token,
        token_type: "bearer".into(),
        user,
    }))
}

async fn login(
    State(state): State<AppState>,
    ApiJson(payload): ApiJson<LoginRequest>,
) -> ApiResult<Json<LoginResult>> {
    let identifier = payload.identifier.trim();
    if identifier.is_empty() || payload.password.is_empty() {
        return Err(ApiError::unprocessable("请输入账号和密码"));
    }
    let row: Option<(i64, String, String, String, i64, String)> = sqlx::query_as(
        "SELECT id, email, username, role, is_active, password_hash FROM users WHERE email = ? COLLATE NOCASE OR username = ? COLLATE NOCASE LIMIT 1",
    )
    .bind(identifier)
    .bind(identifier)
    .fetch_optional(&state.db)
    .await?;
    let Some((id, _, _, _, is_active, hash)) = row else {
        return Err(ApiError::unauthorized("账号或密码错误"));
    };
    if is_active == 0 {
        return Err(ApiError::forbidden("账号已被禁用"));
    }
    if !verify_password(&payload.password, &hash) {
        return Err(ApiError::unauthorized("账号或密码错误"));
    }
    let (token_version,): (i64,) = sqlx::query_as("SELECT token_version FROM users WHERE id = ?")
        .bind(id)
        .fetch_one(&state.db)
        .await?;
    let user = get_user_public(&state.db, id).await?;
    let token = create_token(
        user.id,
        &user.role,
        token_version,
        &state.config.jwt_secret,
        state.config.access_token_minutes,
    )?;
    Ok(Json(LoginResult {
        access_token: token,
        token_type: "bearer".into(),
        user,
    }))
}

async fn me(State(state): State<AppState>, user: AuthUser) -> ApiResult<Json<UserPublic>> {
    Ok(Json(get_user_public(&state.db, user.id).await?))
}

#[derive(Deserialize)]
struct ChangePasswordRequest {
    old_password: String,
    new_password: String,
}

async fn change_password(
    State(state): State<AppState>,
    user: AuthUser,
    ApiJson(payload): ApiJson<ChangePasswordRequest>,
) -> ApiResult<Json<serde_json::Value>> {
    let (hash,): (String,) = sqlx::query_as("SELECT password_hash FROM users WHERE id = ?")
        .bind(user.id)
        .fetch_one(&state.db)
        .await?;
    if !verify_password(&payload.old_password, &hash) {
        return Err(ApiError::unprocessable("原密码不正确"));
    }
    let new_hash = hash_password(&payload.new_password)?;
    let now = crate::db::now_iso();
    sqlx::query("UPDATE users SET password_hash = ?, token_version = token_version + 1, updated_at = ? WHERE id = ?")
        .bind(new_hash)
        .bind(now)
        .bind(user.id)
        .execute(&state.db)
        .await?;
    Ok(Json(serde_json::json!({"ok": true})))
}

async fn list_users(
    State(state): State<AppState>,
    user: AuthUser,
) -> ApiResult<Json<serde_json::Value>> {
    user.require_admin()?;
    let rows: Vec<UserPublic> = sqlx::query_as(
        "SELECT id, email, username, role, CAST(is_active AS INTEGER) != 0 AS is_active, avatar, bio, created_at FROM users ORDER BY id",
    )
    .fetch_all(&state.db)
    .await?;
    Ok(Json(
        serde_json::json!({"count": rows.len(), "users": rows}),
    ))
}

#[derive(Deserialize)]
struct UpdateUserRequest {
    role: Option<String>,
    is_active: Option<bool>,
    username: Option<String>,
    new_password: Option<String>,
}

async fn update_user(
    State(state): State<AppState>,
    user: AuthUser,
    axum::extract::Path(user_id): axum::extract::Path<i64>,
    ApiJson(payload): ApiJson<UpdateUserRequest>,
) -> ApiResult<Json<UserPublic>> {
    user.require_admin()?;
    let (exists,): (i64,) = sqlx::query_as("SELECT COUNT(*) FROM users WHERE id = ?")
        .bind(user_id)
        .fetch_one(&state.db)
        .await?;
    if exists == 0 {
        return Err(ApiError::not_found("用户不存在"));
    }
    let mut invalidate = false;
    if let Some(role) = payload.role.as_deref() {
        if !matches!(role, "student" | "teacher" | "admin") {
            return Err(ApiError::unprocessable("角色无效"));
        }
        sqlx::query("UPDATE users SET role = ? WHERE id = ?")
            .bind(role)
            .bind(user_id)
            .execute(&state.db)
            .await?;
        invalidate = true;
    }
    if let Some(active) = payload.is_active {
        sqlx::query("UPDATE users SET is_active = ? WHERE id = ?")
            .bind(active as i64)
            .bind(user_id)
            .execute(&state.db)
            .await?;
        invalidate = true;
    }
    if let Some(username) = payload.username {
        let name = username.trim();
        if name.is_empty() {
            return Err(ApiError::unprocessable("用户名不能为空"));
        }
        sqlx::query("UPDATE users SET username = ? WHERE id = ?")
            .bind(name)
            .bind(user_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(password) = payload.new_password {
        let hash = hash_password(&password)?;
        sqlx::query("UPDATE users SET password_hash = ? WHERE id = ?")
            .bind(hash)
            .bind(user_id)
            .execute(&state.db)
            .await?;
        invalidate = true;
    }
    if invalidate {
        sqlx::query("UPDATE users SET token_version = token_version + 1 WHERE id = ?")
            .bind(user_id)
            .execute(&state.db)
            .await?;
    }
    sqlx::query("UPDATE users SET updated_at = ? WHERE id = ?")
        .bind(crate::db::now_iso())
        .bind(user_id)
        .execute(&state.db)
        .await?;
    Ok(Json(get_user_public(&state.db, user_id).await?))
}

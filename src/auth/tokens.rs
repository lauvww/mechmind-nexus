use axum::extract::FromRequestParts;
use axum::http::header::AUTHORIZATION;
use axum::http::request::Parts;
use jsonwebtoken::{decode, encode, Algorithm, DecodingKey, EncodingKey, Header, Validation};
use serde::{Deserialize, Serialize};

use crate::app::AppState;
use crate::error::ApiError;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Claims {
    pub sub: i64,
    pub role: String,
    pub tv: i64,
    pub iat: i64,
    pub exp: i64,
}

#[derive(Debug, Clone)]
pub struct AuthUser {
    pub id: i64,
    pub email: String,
    pub username: String,
    pub role: String,
    pub token_version: i64,
}

impl AuthUser {
    pub fn is_admin(&self) -> bool {
        self.role == "admin"
    }
    pub fn is_teacher(&self) -> bool {
        self.role == "teacher" || self.role == "admin"
    }
    pub fn require_admin(&self) -> Result<(), ApiError> {
        if self.is_admin() {
            Ok(())
        } else {
            Err(ApiError::forbidden("需要管理员权限"))
        }
    }
    pub fn require_teacher(&self) -> Result<(), ApiError> {
        if self.is_teacher() {
            Ok(())
        } else {
            Err(ApiError::forbidden("需要教师或管理员权限"))
        }
    }
}

pub fn create_token(
    user_id: i64,
    role: &str,
    token_version: i64,
    secret: &str,
    minutes: i64,
) -> Result<String, ApiError> {
    let now = chrono::Utc::now().timestamp();
    let claims = Claims {
        sub: user_id,
        role: role.to_string(),
        tv: token_version,
        iat: now,
        exp: now + minutes * 60,
    };
    encode(
        &Header::new(Algorithm::HS256),
        &claims,
        &EncodingKey::from_secret(secret.as_bytes()),
    )
    .map_err(|e| ApiError::internal(format!("生成令牌失败：{e}")))
}

pub fn decode_token(token: &str, secret: &str) -> Result<Claims, ApiError> {
    let mut validation = Validation::new(Algorithm::HS256);
    validation.validate_exp = true;
    validation.leeway = 5;
    decode::<Claims>(
        token,
        &DecodingKey::from_secret(secret.as_bytes()),
        &validation,
    )
    .map(|data| data.claims)
    .map_err(|_| ApiError::unauthorized("登录状态无效或已过期"))
}

impl FromRequestParts<AppState> for AuthUser {
    type Rejection = ApiError;

    async fn from_request_parts(
        parts: &mut Parts,
        state: &AppState,
    ) -> Result<Self, Self::Rejection> {
        let header = parts
            .headers
            .get(AUTHORIZATION)
            .and_then(|v| v.to_str().ok())
            .ok_or_else(|| ApiError::unauthorized("请先登录"))?;
        let token = header
            .strip_prefix("Bearer ")
            .or_else(|| header.strip_prefix("bearer "))
            .ok_or_else(|| ApiError::unauthorized("认证头格式无效"))?
            .trim();
        let claims = decode_token(token, &state.config.jwt_secret)?;
        let row: Option<(i64, String, String, String, i64, i64)> = sqlx::query_as(
            "SELECT id, email, username, role, is_active, token_version FROM users WHERE id = ?",
        )
        .bind(claims.sub)
        .fetch_optional(&state.db)
        .await?;
        let Some((id, email, username, role, is_active, token_version)) = row else {
            return Err(ApiError::unauthorized("账号不存在"));
        };
        if is_active == 0 {
            return Err(ApiError::forbidden("账号已被禁用"));
        }
        if token_version != claims.tv {
            return Err(ApiError::unauthorized("登录状态已失效，请重新登录"));
        }
        Ok(AuthUser {
            id,
            email,
            username,
            role,
            token_version,
        })
    }
}

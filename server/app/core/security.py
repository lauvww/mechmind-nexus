"""认证与授权核心：密码哈希、JWT 签发校验、当前用户依赖、角色守卫。

安全要点：
- 密码用 bcrypt（passlib），绝不落明文；
- JWT 只带 ``sub``（用户 id）、``role``、``exp``，不塞邮箱等 PII；
- ``get_current_user`` 每次请求都回库校验 ``is_active``，禁用账号立即失效；
- ``require_role`` 用等级比较（admin ≥ teacher ≥ student），避免漏配组合。
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from passlib.context import CryptContext
from sqlmodel import Session

from app.config import settings
from app.db import get_session
from app.models import User, UserRole

logger = logging.getLogger(__name__)

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# auto_error=False：允许我们自定义 401 语义（缺 token vs token 无效）
bearer_scheme = HTTPBearer(auto_error=False)

ALGORITHM = "HS256"


# ---------------------------------------------------------------------------
# 密码
# ---------------------------------------------------------------------------


def hash_password(plain: str) -> str:
    """生成 bcrypt 哈希。"""
    return pwd_context.hash(plain)


def verify_password(plain: str, hashed: str) -> bool:
    """校验口令；哈希损坏时返回 False 而不是抛异常。"""
    try:
        return pwd_context.verify(plain, hashed)
    except (ValueError, TypeError):
        return False


# ---------------------------------------------------------------------------
# JWT
# ---------------------------------------------------------------------------


def create_access_token(user: User) -> str:
    """签发访问令牌（默认 12 小时）。"""
    now = datetime.now(timezone.utc)
    # iat 回拨 5 秒：WSL/容器时钟偶发向后跳 1 秒时，PyJWT 会把刚签发的 iat
    # 判为“尚未生效”而返回 401（已实测导致登录后随机 401）。仅影响 iat，
    # exp 仍从当前时间起算，不延长令牌有效期。
    payload = {
        "sub": str(user.id),
        "role": user.role,
        # 令牌版本：用户改密后自增，旧令牌随之失效（见 get_current_user）
        "ver": getattr(user, "token_version", 0) or 0,
        "iat": int((now - timedelta(seconds=5)).timestamp()),
        "exp": int((now + timedelta(minutes=settings.access_token_minutes)).timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=ALGORITHM)


def decode_token(token: str) -> dict:
    """解析并校验令牌；失败抛 401。"""
    try:
        return jwt.decode(token, settings.jwt_secret, algorithms=[ALGORITHM])
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="登录已过期，请重新登录",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except jwt.InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="无效的身份凭证",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


# ---------------------------------------------------------------------------
# 依赖
# ---------------------------------------------------------------------------


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    session: Session = Depends(get_session),
) -> User:
    """解析 Bearer Token 并返回数据库中的用户对象。

    每次请求都查库：令牌里的 role 只用于前端展示，真正授权以数据库为准
    （管理员降级后旧令牌不应继续拥有高权限）。
    """
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="请先登录",
            headers={"WWW-Authenticate": "Bearer"},
        )
    payload = decode_token(credentials.credentials)
    subject = payload.get("sub")
    if not subject or not str(subject).isdigit():
        raise HTTPException(status_code=401, detail="无效的身份凭证")
    user = session.get(User, int(subject))
    if user is None:
        raise HTTPException(status_code=401, detail="用户不存在")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="账号已被禁用")
    # 改密/被重置密码后旧令牌立即失效，无需等服务端黑名单
    token_version = payload.get("ver", 0)
    if int(token_version) != (user.token_version or 0):
        raise HTTPException(status_code=401, detail="登录状态已失效，请重新登录")
    return user


def get_optional_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    session: Session = Depends(get_session),
) -> Optional[User]:
    """可选登录：未带令牌时返回 None（用于公开浏览接口）。

    与 ``get_current_user`` 保持同一套校验——尤其是 ``token_version``：
    改密/重置后旧令牌在可选接口上也不能继续读到草稿等受限数据。
    """
    if credentials is None or not credentials.credentials:
        return None
    try:
        payload = decode_token(credentials.credentials)
    except HTTPException:
        return None
    subject = payload.get("sub")
    if not subject or not str(subject).isdigit():
        return None
    user = session.get(User, int(subject))
    if user is None or not user.is_active:
        return None
    if int(payload.get("ver", 0)) != (user.token_version or 0):
        return None
    return user


def require_role(minimum: str):
    """返回一个依赖：要求当前用户角色等级 ≥ ``minimum``。

    用法：``Depends(require_role(UserRole.TEACHER))``。
    """

    minimum_level = UserRole.LEVEL.get(minimum, 99)

    def _guard(user: User = Depends(get_current_user)) -> User:
        if UserRole.LEVEL.get(user.role, 0) < minimum_level:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"需要 {minimum} 及以上权限",
            )
        return user

    return _guard


# 常用简写：管理员接口统一用 require_admin，避免各路由重复写 require_role(...)
require_admin = require_role(UserRole.ADMIN)


__all__ = [
    "ALGORITHM",
    "create_access_token",
    "decode_token",
    "get_current_user",
    "get_optional_user",
    "hash_password",
    "require_admin",
    "require_role",
    "verify_password",
]

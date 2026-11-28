"""认证接口：注册、登录、当前用户、修改密码、用户管理（管理员）。

- 注册默认 ``student`` 角色；教师/管理员由管理员在后台提升，避免自助提权；
- 登录返回 JWT + 用户信息，前端把它存进 Pinia/localStorage；
- 修改密码需要旧密码，管理员重置他人密码不需要。
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections import OrderedDict
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.config import settings
from app.core.security import (
    create_access_token,
    get_current_user,
    hash_password,
    require_admin,
    verify_password,
)
from app.core.time import iso_utc
from app.db import get_session
from app.models import User, UserRole
from app.models.user import utcnow

logger = logging.getLogger(__name__)

router = APIRouter()


# ---------------------------------------------------------------------------
# 登录失败限速（进程内，单机部署足够）
# ---------------------------------------------------------------------------

_login_failures: "OrderedDict[str, list[float]]" = OrderedDict()
_login_lock = threading.Lock()
# 进程内限速表是攻击者可以填充的：必须设上限，否则随机邮箱能把内存打爆。
_MAX_LOGIN_KEYS = 4096


def _prune_locked(key: str, now: float) -> list[float]:
    """清掉窗口外的失败时间戳；空 key 直接移除。"""
    window = settings.login_lock_seconds
    stamps = [t for t in _login_failures.get(key, []) if now - t < window]
    if stamps:
        _login_failures[key] = stamps
        _login_failures.move_to_end(key)
    else:
        _login_failures.pop(key, None)
    return stamps


def _assert_login_allowed(
    *keys: str, limit: Optional[int] = None, allow_equal: bool = False
) -> None:
    """窗口内失败次数过多则拒绝，返回 429。

    账号与 IP 用不同阈值：账号默认 5 次，IP 默认 30 次。IP 阈值更高是为了
    避免校园 NAT 下一个人输错密码把整栋楼锁住。
    """
    now = time.time()
    threshold = limit or settings.login_max_failures
    with _login_lock:
        for key in keys:
            stamps = _prune_locked(key, now)
            over = len(stamps) > threshold or (
                len(stamps) == threshold and not allow_equal
            )
            if over:
                retry = int(settings.login_lock_seconds - (now - stamps[0])) + 1
                raise HTTPException(
                    status_code=429,
                    detail=f"失败次数过多，请 {retry} 秒后再试",
                    headers={"Retry-After": str(retry)},
                )


def _record_failure(*keys: str) -> None:
    now = time.time()
    with _login_lock:
        for key in keys:
            _login_failures.setdefault(key, []).append(now)
            _login_failures.move_to_end(key)
            _prune_locked(key, now)
        while len(_login_failures) > _MAX_LOGIN_KEYS:
            _login_failures.popitem(last=False)


def _clear_failures(*keys: str) -> None:
    with _login_lock:
        for key in keys:
            _login_failures.pop(key, None)


# 固定的假哈希：用户不存在时也跑一次 bcrypt，避免用响应时间枚举账号。
_DUMMY_HASH = hash_password("mechmind-dummy-password-for-timing")

# bcrypt 只使用前 72 字节，超长密码会被静默截断（"密"*24 与 "密"*40 等价）。
# 这里按 UTF-8 字节数限制，而不是字符数。
_MAX_PASSWORD_BYTES = 72


def _check_password_bytes(value: str) -> str:
    if len(value.encode("utf-8")) > _MAX_PASSWORD_BYTES:
        raise ValueError(f"密码过长（UTF-8 编码后不能超过 {_MAX_PASSWORD_BYTES} 字节）")
    return value


# 邮箱校验用轻量正则而不是 EmailStr：内部部署常用 ``admin@mechmind.local``
# 这类保留域名，email-validator 会直接拒绝，反而挡住正常的本地账号。
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")


def _normalize_username(value: str, *, allow_empty: bool = False) -> str:
    """用户名是登录标识：去首尾空白，不允许 @（否则会被当成邮箱）。"""
    username = value.strip()
    if not username:
        if allow_empty:
            return ""
        raise ValueError("用户名不能为空")
    if "@" in username:
        raise ValueError("用户名不能包含 @")
    if len(username) > 60:
        raise ValueError("用户名过长（最多 60 个字符）")
    return username


class RegisterRequest(BaseModel):
    """注册请求。"""

    email: str = Field(max_length=255)
    password: str = Field(min_length=8, max_length=128)
    username: str = Field(default="", max_length=60)

    @field_validator("password")
    @classmethod
    def _check_password(cls, value: str) -> str:
        return _check_password_bytes(value)

    @field_validator("email")
    @classmethod
    def _check_email(cls, value: str) -> str:
        """归一化并校验邮箱格式（统一小写，去首尾空白）。"""
        value = value.strip().lower()
        if not _EMAIL_RE.match(value):
            raise ValueError("邮箱格式不正确")
        return value

    @field_validator("username")
    @classmethod
    def _check_username(cls, value: str) -> str:
        return _normalize_username(value, allow_empty=True)


class LoginRequest(BaseModel):
    """登录请求：identifier 为新字段，email 保留给旧客户端。"""

    identifier: str = Field(default="", max_length=255)
    email: str = Field(default="", max_length=255)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("password")
    @classmethod
    def _check_password(cls, value: str) -> str:
        # bcrypt 只取前 72 字节；登录也必须拒绝超长密码，
        # 否则 72 字节之后的任意后缀都能通过校验。
        return _check_password_bytes(value)


class ChangePasswordRequest(BaseModel):
    """修改密码请求。"""

    old_password: str
    new_password: str = Field(min_length=8, max_length=128)

    @field_validator("old_password")
    @classmethod
    def _check_old_password(cls, value: str) -> str:
        # 旧密码同样受 bcrypt 72 字节限制；否则超长旧密码的截断前缀也能通过。
        return _check_password_bytes(value)

    @field_validator("new_password")
    @classmethod
    def _check_password(cls, value: str) -> str:
        return _check_password_bytes(value)


class UserUpdateRequest(BaseModel):
    """管理员更新用户（角色/启用状态/昵称）。"""

    role: Optional[str] = Field(default=None, pattern="^(student|teacher|admin)$")
    is_active: Optional[bool] = None
    username: Optional[str] = Field(default=None, max_length=60)
    new_password: Optional[str] = Field(default=None, min_length=8, max_length=128)

    @field_validator("new_password")
    @classmethod
    def _check_password(cls, value: Optional[str]) -> Optional[str]:
        return None if value is None else _check_password_bytes(value)

    @field_validator("username")
    @classmethod
    def _check_username(cls, value: Optional[str]) -> Optional[str]:
        return None if value is None else _normalize_username(value)


def user_payload(user: User) -> dict:
    """用户的对外结构（绝不含 password_hash）。"""
    return {
        "id": user.id,
        "email": user.email,
        "username": user.username,
        "role": user.role,
        "is_active": user.is_active,
        "avatar": user.avatar,
        "bio": user.bio,
        "created_at": iso_utc(user.created_at),
    }


@router.post("/register", summary="注册（默认学生）")
def register(payload: RegisterRequest, session: Session = Depends(get_session)) -> dict:
    """注册新账号并直接返回令牌，省去一次登录。"""
    email = payload.email.strip().lower()
    exists = session.exec(
        select(User).where(func.lower(User.email) == email)
    ).first()
    if exists is not None:
        raise HTTPException(status_code=409, detail="该邮箱已注册")
    username = payload.username.strip() or email.split("@")[0]
    if "@" in username:
        raise HTTPException(status_code=422, detail="用户名不能包含 @")
    taken = session.exec(
        select(User).where(func.lower(User.username) == username.lower())
    ).first()
    if taken is not None:
        raise HTTPException(status_code=409, detail="该用户名已被使用")
    user = User(
        email=email,
        username=username,
        password_hash=hash_password(payload.password),
        role=UserRole.STUDENT,
    )
    session.add(user)
    try:
        session.commit()
    except IntegrityError as exc:
        # 并发注册时先查后插会漏；数据库唯一索引兜底。
        session.rollback()
        detail = "该用户名已被使用" if "username" in str(exc).lower() else "该邮箱已注册"
        raise HTTPException(status_code=409, detail=detail) from None
    session.refresh(user)
    return {"access_token": create_access_token(user), "token_type": "bearer", "user": user_payload(user)}


@router.post("/login", summary="登录")
def login(
    payload: LoginRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> dict:
    """邮箱或用户名 + 密码登录。

    三重防护：失败限速（429）、用户不存在时也跑一次 bcrypt（防时序枚举）、
    统一错误文案（不区分"无此账号"与"密码错误"）。
    """
    # 老客户端可能发送 email；identifier 为空或全空格时回退到 email。
    raw = (payload.identifier or "").strip() or (payload.email or "").strip()
    if not raw:
        raise HTTPException(status_code=422, detail="请输入邮箱或用户名")
    key = f"id:{raw.lower()}"
    ip = request.client.host if request.client else "unknown"
    ip_key = f"ip:{ip}"
    # IP 维度在 bcrypt 之前检查：否则攻击者仍能用无限请求消耗密码哈希 CPU。
    _assert_login_allowed(ip_key, limit=settings.login_ip_max_failures)

    user = None
    if "@" in raw:
        user = session.exec(select(User).where(func.lower(User.email) == raw.lower())).first()
    if user is None:
        matches = list(
            session.exec(select(User).where(func.lower(User.username) == raw.lower())).all()
        )
        if len(matches) > 1:
            raise HTTPException(
                status_code=409, detail="该用户名对应多个账号，请使用邮箱登录"
            )
        user = matches[0] if matches else None
    user_key = f"user:{user.id}" if user is not None else ""
    if user is None:
        # 让不存在的账号也消耗一次 bcrypt，响应时间与真实账号一致。
        verify_password(payload.password, _DUMMY_HASH)
        _record_failure(key, ip_key)
        # 账号维度在密码之后才判：正确密码可以穿透锁定，避免知道账号就能把
        # 管理员永久锁死；错误尝试仍会在阈值后得到 429。
        _assert_login_allowed(key, allow_equal=True)
        raise HTTPException(status_code=401, detail="账号或密码错误")
    if not verify_password(payload.password, user.password_hash):
        _record_failure(key, user_key, ip_key)
        _assert_login_allowed(key, user_key, allow_equal=True)
        raise HTTPException(status_code=401, detail="账号或密码错误")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="账号已被禁用")
    _clear_failures(key)
    if user_key:
        _clear_failures(user_key)
    return {"access_token": create_access_token(user), "token_type": "bearer", "user": user_payload(user)}


@router.get("/me", summary="当前用户")
def me(user: User = Depends(get_current_user)) -> dict:
    """返回当前登录用户。"""
    return user_payload(user)


@router.post("/change-password", summary="修改密码")
def change_password(
    payload: ChangePasswordRequest,
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> dict:
    """校验旧密码后更新。"""
    if not verify_password(payload.old_password, user.password_hash):
        raise HTTPException(status_code=400, detail="原密码错误")
    user.password_hash = hash_password(payload.new_password)
    user.token_version += 1
    session.add(user)
    session.commit()
    return {"ok": True}


# ---------------------------------------------------------------------------
# 用户管理（管理员）
# ---------------------------------------------------------------------------


@router.get("/users", summary="用户列表（管理员）")
def list_users(
    session: Session = Depends(get_session),
    admin: User = Depends(require_admin),
) -> dict:
    """管理员查看全部用户。"""
    users = list(session.exec(select(User).order_by(User.id.asc())).all())  # type: ignore[attr-defined]
    return {"count": len(users), "users": [user_payload(u) for u in users]}


@router.patch("/users/{user_id}", summary="更新用户（管理员）")
def update_user(
    user_id: int,
    payload: UserUpdateRequest,
    session: Session = Depends(get_session),
    admin: User = Depends(require_admin),
) -> dict:
    """改角色 / 启用停用 / 重置密码。"""
    user = session.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    if payload.role is not None and payload.role != user.role:
        admin_count = len(
            session.exec(select(User).where(User.role == UserRole.ADMIN)).all()
        )
        if user.id == admin.id:
            # 自己降级后立刻失去 /admin 权限，且没有"撤销"入口
            raise HTTPException(status_code=400, detail="不能修改自己的角色，请让另一位管理员操作")
        if user.role == UserRole.ADMIN and admin_count <= 1:
            raise HTTPException(status_code=400, detail="不能降级最后一个管理员，否则将无法登录后台")
        # 这里不再排除 ADMIN：管理员可以把教师提升为管理员。
        user.role = payload.role
    if payload.is_active is not None:
        if user.id == admin.id and not payload.is_active:
            raise HTTPException(status_code=400, detail="不能禁用自己的账号")
        if user.role == UserRole.ADMIN and not payload.is_active:
            active_admins = len(
                session.exec(
                    select(User).where(
                        User.role == UserRole.ADMIN, User.is_active == True  # noqa: E712
                    )
                ).all()
            )
            if active_admins <= 1:
                raise HTTPException(status_code=400, detail="不能禁用最后一个可用管理员")
        user.is_active = payload.is_active
    if payload.username is not None:
        username = payload.username.strip()
        taken = session.exec(
            select(User).where(
                func.lower(User.username) == username.lower(), User.id != user.id
            )
        ).first()
        if username and taken is not None:
            raise HTTPException(status_code=409, detail="该用户名已被使用")
        user.username = username
    if payload.new_password:
        user.password_hash = hash_password(payload.new_password)
        user.token_version += 1
    user.updated_at = utcnow()
    session.add(user)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        detail = "该用户名已被使用" if "username" in str(exc).lower() else "该邮箱已注册"
        raise HTTPException(status_code=409, detail=detail) from None
    session.refresh(user)
    return user_payload(user)


__all__ = ["router", "user_payload"]

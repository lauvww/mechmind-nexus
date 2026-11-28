"""用户模型与角色枚举。

三角色：``student``（学生）/ ``teacher``（教师）/ ``admin``（管理员）。
角色是字符串而不是关联表——单机构部署下不需要动态权限表，
教师/管理员的判定只需要一次字段比较。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import Boolean, Column, DateTime, Index, Integer, String, func
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    """统一使用 naive UTC，避免 SQLite 读回 aware/naive 混用。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class UserRole:
    """角色常量（字符串枚举，避免 SQLite 的 ENUM 兼容问题）。"""

    STUDENT = "student"
    TEACHER = "teacher"
    ADMIN = "admin"

    # 角色等级：数字越大权限越高，用于"至少某角色"的判断
    LEVEL = {STUDENT: 1, TEACHER: 2, ADMIN: 3}


class User(SQLModel, table=True):
    """系统用户（学生 / 教师 / 管理员）。"""

    __tablename__ = "mm_user"

    id: Optional[int] = Field(default=None, primary_key=True)
    email: str = Field(sa_column=Column(String(255), unique=True, nullable=False, index=True))
    username: str = Field(default="", max_length=120)
    password_hash: str = Field(default="", max_length=255)
    role: str = Field(default=UserRole.STUDENT, max_length=16, index=True)
    is_active: bool = Field(default=True, sa_column=Column(Boolean, nullable=False, default=True))
    # 令牌版本：改密或管理员重置密码时自增，使已签发但未过期的旧令牌立即失效。
    # 没有它的话，令牌被盗后即使改密，攻击者仍能用到令牌自然过期（默认 12 小时）。
    token_version: int = Field(default=0, sa_column=Column(Integer, nullable=False, default=0))
    # 学生画像/资源展示用的头像与简介（可选）
    avatar: str = Field(default="", max_length=500)
    bio: str = Field(default="", max_length=1000)
    created_at: datetime = Field(default_factory=utcnow, sa_column=Column(DateTime, nullable=False))
    updated_at: datetime = Field(default_factory=utcnow, sa_column=Column(DateTime, nullable=False))


# 用户名是登录标识，唯一性不能只靠"先查后插"：数据库层再兜一层。
# 用 lower() 保证大小写不敏感；索引随 SQLModel.metadata.create_all 建到新库。
Index(
    "ux_mm_user_username_lower",
    func.lower(User.username),
    unique=True,
)
# 邮箱同样大小写不敏感：注册/登录都 lower()，唯一约束必须使用同一表达式。
Index(
    "ux_mm_user_email_lower",
    func.lower(User.email),
    unique=True,
)


__all__ = ["User", "UserRole", "utcnow"]

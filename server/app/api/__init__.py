"""机理智枢接口包：路由汇总。

所有业务路由挂在 ``/api/v1/mechmind`` 下（前端按此对接）；
基础能力（认证/课程/媒体）挂在 ``/api`` 下。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api import (
    admin_llm,
    assess,
    assets3d,
    assistant,
    auth,
    courses,
    knowledge,
    learning,
    media,
    paths,
    resources,
    runs,
)
from app.core.security import get_current_user

# 基础能力路由：认证部分接口公开（注册/登录），其余自行加依赖
base_router = APIRouter()
base_router.include_router(auth.router, prefix="/auth", tags=["auth"])
base_router.include_router(courses.router, tags=["courses"])
base_router.include_router(media.router, tags=["media"])

# 机理智枢业务路由：统一要求登录
mechmind_router = APIRouter(dependencies=[Depends(get_current_user)])
for module in (knowledge, learning, assistant, resources, paths, assess, assets3d, admin_llm, runs):
    mechmind_router.include_router(module.router)

__all__ = ["base_router", "mechmind_router"]

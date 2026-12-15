"""机理智枢接口包：路由汇总。

所有业务路由（含课程/知识点）统一挂在 ``/api/v1/mechmind`` 下；
基础能力只保留认证与媒体在 ``/api``。课程接口不再双挂载。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api import (
    admin_llm,
    assess,
    assets3d,
    assistant,
    auth,
    cohorts,
    courses,
    experiments,
    knowledge,
    learning,
    media,
    offerings,
    paths,
    resources,
    runs,
    teaching,
    teaching_resources,
)
from app.core.security import get_current_user

# 基础能力路由：认证部分接口公开（注册/登录），其余自行加依赖
base_router = APIRouter()
base_router.include_router(auth.router, prefix="/auth", tags=["auth"])
base_router.include_router(media.router, tags=["media"])

# 机理智枢业务路由：统一要求登录（课程接口只在这里挂一次）
mechmind_router = APIRouter(dependencies=[Depends(get_current_user)])
for module in (
    courses,
    experiments,
    knowledge,
    learning,
    assistant,
    resources,
    paths,
    assess,
    assets3d,
    admin_llm,
    runs,
    cohorts,
    offerings,
    teaching,
    teaching_resources,
):
    mechmind_router.include_router(module.router)

__all__ = ["base_router", "mechmind_router"]

"""机理智枢后端入口。

启动时：
1. 建表（幂等）并创建种子管理员；
2. 挂载 ``/api``（认证/课程/媒体）与 ``/api/v1/mechmind``（八块业务能力）；
3. 若前端已构建（``web/dist`` 存在），把静态资源挂在根路径，实现单进程部署。

日志级别可通过 ``MECHMIND_LOG_LEVEL`` 调整（默认 INFO），
这样启动日志里的"建表/管理员创建/索引建立"都看得见。
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlmodel import Session

from app.api import base_router, mechmind_router
from app.config import BASE_DIR, settings
from app.db import engine, init_db

logging.basicConfig(
    level=settings.log_level.upper(),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("mechmind")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """启动：建表 + 种子管理员 + 回收上次遗留的 running 运行记录。"""
    logger.info("正在初始化 SQLite 数据库：%s", settings.db_file)
    init_db()
    # 单进程部署：启动时不存在仍在执行的 Agent 线程，遗留的 running 都是
    # 上次崩溃/强杀留下的，必须收尾，否则台账永远停在运行中。
    from app.services.agents.runtime import recover_stale_runs

    with Session(engine) as session:
        recovered = recover_stale_runs(session)
    if recovered:
        logger.warning("已收尾 %d 条上次未完成的运行记录", recovered)
    logger.info("服务启动完成，监听 /api 与 /api/v1/mechmind")
    yield


app = FastAPI(
    title=settings.app_name,
    description="大模型驱动的机械职教多智能体学习平台后端",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health", tags=["health"], summary="健康检查")
def health() -> dict:
    """返回服务状态，供部署脚本与监控探活。

    早期版本返回了数据库的**绝对路径**，属于不必要的信息暴露（可直接定位
    `server/data/mechmind.db`，配合任意文件读取即可下载整库）。现在只回状态。
    """
    return {"status": "ok", "app": settings.app_name}


app.include_router(base_router, prefix="/api")
app.include_router(mechmind_router, prefix="/api/v1/mechmind")


# ---------------------------------------------------------------------------
# 前端静态托管（可选）：web/dist 存在时同端口提供 SPA
# ---------------------------------------------------------------------------

_DIST_DIR = Path(BASE_DIR).parent / "web" / "dist"

# 允许通过 SPA 回退直接返回的真实文件后缀。其余路径一律回 index.html，
# 绝不把 ``full_path`` 拼进文件系统路径——这是早期版本的严重漏洞：
# ``GET /../../server/.env`` 与 ``GET //etc/passwd`` 都能读到任意文件
# （包括 JWT 密钥、管理员密码和整个 SQLite 数据库）。
_SPA_STATIC_SUFFIXES = {".js", ".css", ".map", ".json", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".webp", ".woff", ".woff2", ".ttf", ".eot"}

class _ImmutableStaticFiles(StaticFiles):
    """构建产物带内容 hash，可以长期缓存；文件名变了自然就换新的。"""

    async def get_response(self, path: str, scope):  # type: ignore[override]
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


if _DIST_DIR.is_dir():
    _DIST_ROOT = _DIST_DIR.resolve()
    app.mount("/assets", _ImmutableStaticFiles(directory=_DIST_ROOT / "assets"), name="assets")

    # 入口页必须每次向服务器校验：它引用的是带 hash 的 JS，重新构建后 hash 会变。
    # 若让浏览器启发式缓存 index.html，用户会长时间跑旧 bundle（实测：三维查看器的高亮
    # 修复上线后，旧标签页仍在跑旧代码，看起来像"没修好"）。
    _NO_CACHE = {"Cache-Control": "no-cache, must-revalidate"}

    @app.get("/", include_in_schema=False)
    def spa_root() -> FileResponse:
        """返回前端入口页（不缓存）。"""
        return FileResponse(_DIST_ROOT / "index.html", headers=_NO_CACHE)

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa_fallback(full_path: str):
        """前端路由回退。

        只有**明确位于 ``web/dist`` 内**、且后缀在白名单中的真实文件才直接返回；
        任何包含 ``..``、以 ``/`` 开头、或指向 dist 之外的目标一律回 index.html。
        这样即使未来有人改动路径拼接，也无法逃逸出前端目录。
        """
        if full_path == "api" or full_path.startswith("api/"):
            return JSONResponse({"detail": "Not Found"}, status_code=404)

        relative = Path(full_path)
        if (
            relative.suffix.lower() in _SPA_STATIC_SUFFIXES
            and not relative.is_absolute()
            and ".." not in relative.parts
        ):
            candidate = (_DIST_ROOT / relative).resolve()
            if candidate.is_file() and candidate.is_relative_to(_DIST_ROOT):
                # 带 hash 的构建产物可以长期缓存（内容变则文件名变）
                immutable = relative.parts and relative.parts[0] == "assets"
                headers = {"Cache-Control": "public, max-age=31536000, immutable"} if immutable else None
                return FileResponse(candidate, headers=headers)
        return FileResponse(_DIST_ROOT / "index.html", headers=_NO_CACHE)
else:  # pragma: no cover - 未构建前端时不注册回退路由
    logger.info("未发现 web/dist，跳过前端静态托管")


__all__ = ["app"]

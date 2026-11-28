"""机理智枢：3D 教学资源接口。

``manifest`` 与 ``hotspots`` 按原始 JSON 原样存取（不做结构假设），
因为不同建模工具导出的清单字段差异很大；只校验类型必须是对象/数组，
并对 ``status`` 做枚举约束。
"""

from __future__ import annotations

import logging
import tempfile
from pathlib import Path as FsPath
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.core.deps import (
    can_edit,
    can_view as can_view_course,
    ensure_can_edit,
    ensure_can_view,
    get_course_or_404,
)
from app.core.patch import apply_patch
from app.core.security import get_current_user, get_optional_user
from app.core.time import iso_utc
from app.db import get_session
from app.api.media import media_payload, store_media_bytes
from app.models import Asset3D, AssetCategory, Course, CourseStatus, KnowledgePoint, MediaFile, User
from app.models.user import UserRole, utcnow
from app.services.assets3d.converter import SUPPORTED_SUFFIXES

logger = logging.getLogger(__name__)

# 上传的 CAD 文件上限（STEP 装配体通常几 MB 到几十 MB）
MAX_CAD_BYTES = 80 * 1024 * 1024
# 转换产物也是媒体文件，必须受媒体上限约束；80MB CAD 可能生成更大的 GLB。
MAX_CONVERTED_BYTES = 50 * 1024 * 1024


def _courses_by_uuid(session: Session) -> dict[str, Course]:
    return {row.course_uuid: row for row in session.exec(select(Course)).all()}


def _asset_visible(asset: Asset3D, user: Optional[User], courses: dict[str, Course]) -> bool:
    """批量版 can_view：课程状态从预加载字典取，避免列表 N+1。"""
    if not asset.course_uuid:
        return True
    course = courses.get(asset.course_uuid)
    return course is not None and can_view_course(user, course)


def _catalog_visible(
    asset: Asset3D, user: Optional[User], courses: dict[str, Course]
) -> bool:
    """目录统计只算查看者能看到、且已发布（或自己可编辑的草稿）的资产。"""
    if not _asset_visible(asset, user, courses):
        return False
    if asset.status == "published":
        return True
    if asset.course_uuid:
        course = courses.get(asset.course_uuid)
        return bool(user and course and can_edit(user, course))
    return bool(user and (user.role == UserRole.ADMIN or asset.owner_id == user.id))

router = APIRouter()


class Asset3DCreate(BaseModel):
    """创建 3D 资源。"""

    course_uuid: Optional[str] = None
    kp_id: Optional[int] = None
    category_id: Optional[int] = None
    name: str = Field(min_length=1, max_length=255)
    glb_path: str = Field(default="", max_length=1000)
    manifest: dict = Field(default_factory=dict)
    hotspots: list = Field(default_factory=list)
    status: str = Field(default="draft", pattern="^(draft|published|archived)$")


class Asset3DUpdate(BaseModel):
    """更新 3D 资源（全部字段可选）。"""

    name: Optional[str] = None
    glb_path: Optional[str] = None
    manifest: Optional[dict] = None
    hotspots: Optional[list] = None
    status: Optional[str] = Field(default=None, pattern="^(draft|published|archived)$")
    kp_id: Optional[int] = None
    category_id: Optional[int] = None


def can_view(asset: Asset3D, user: Optional[User], session: Session) -> bool:
    """课程内资产跟随课程可见性；无课程的全局资产按自身状态公开。"""
    if not asset.course_uuid:
        return True
    course = get_course_or_404(session, asset.course_uuid)
    if course.status == CourseStatus.PUBLISHED:
        return True
    if user is None:
        return False
    if user.role in (UserRole.TEACHER, UserRole.ADMIN):
        return True
    return course.owner_id == user.id


def can_manage(asset: Asset3D, user: Optional[User]) -> bool:
    """能否改/删这个模型。

    规则：管理员可以改全部；教师只能改**自己上传**的（``owner_id == user.id``）；
    历史数据 ``owner_id`` 为空、无法判定归属，只有管理员能动——宁可让管理员代劳，
    也不要让任意教师改到别人的模型。
    """
    if user is None:
        return False
    if user.role == UserRole.ADMIN:
        return True
    return asset.owner_id is not None and asset.owner_id == user.id


def payload(asset: Asset3D, user: Optional[User] = None) -> dict:
    """3D 资源的对外结构。``can_edit`` 由服务端算，前端不自行推断权限。"""
    return {
        "id": asset.id,
        "course_uuid": asset.course_uuid,
        "kp_id": asset.kp_id,
        "category_id": asset.category_id,
        "owner_id": asset.owner_id,
        "can_edit": can_manage(asset, user),
        "name": asset.name,
        "glb_path": asset.glb_path,
        "manifest": asset.manifest or {},
        "hotspots": asset.hotspots or [],
        "status": asset.status,
        "created_at": iso_utc(asset.created_at),
        "updated_at": iso_utc(asset.updated_at),
    }


def _validate_glb(session: Session, glb_path: str, user: User) -> None:
    """校验 ``glb_path`` 是本用户上传的 GLB 媒体。

    ``glb_path`` 只接受 ``MediaFile.media_uuid``：外部 URL 不进入运行时，
    避免把任意地址塞进模型路径。引用别人的媒体同样拒绝——教师能看到
    全部媒体列表，但只有上传者本人或管理员能把它发布成课程资产。
    """
    if not glb_path:
        return
    media = session.exec(select(MediaFile).where(MediaFile.media_uuid == glb_path)).first()
    if media is None:
        raise HTTPException(
            status_code=422,
            detail="glb_path 必须是已上传的 GLB 媒体（media_uuid）",
        )
    if media.mime != "model/gltf-binary" and not media.filename.lower().endswith(".glb"):
        raise HTTPException(status_code=422, detail="该媒体不是 GLB 模型")
    if user.role != UserRole.ADMIN and media.uploader_id != user.id:
        raise HTTPException(status_code=403, detail="不能引用其他用户上传的模型文件")


def _validate_category(session: Session, category_id: Optional[int]) -> None:
    """目录必须存在（NULL 表示未分类，合法）。"""
    if category_id is None:
        return
    if session.get(AssetCategory, category_id) is None:
        raise HTTPException(status_code=404, detail="目录不存在")


def _validate_kp(session: Session, kp_id: Optional[int], course_uuid: Optional[str]) -> None:
    """校验知识点存在（并可选校验课程一致）。"""
    if kp_id is None:
        return
    point = session.get(KnowledgePoint, kp_id)
    if point is None:
        raise HTTPException(status_code=404, detail="知识点不存在")
    if course_uuid and session.get(Course, point.course_id).course_uuid != course_uuid:
        raise HTTPException(status_code=422, detail="知识点不属于该课程")


@router.get("/assets3d/categories", summary="3D 资源目录树")
def list_categories(
    session: Session = Depends(get_session),
    user: Optional[User] = Depends(get_optional_user),
) -> dict:
    """返回全部目录（含没有资产的），前端据此建树。

    ``count`` 是**该目录及其所有子目录**的资产数：点顶级目录时能看出总共有几件。
    统计只算当前查看者可见的资产，学生不能从计数推断未发布模型的数量。
    """
    rows = list(session.exec(select(AssetCategory)).all())
    courses = _courses_by_uuid(session)
    assets = [
        row.category_id
        for row in session.exec(select(Asset3D)).all()
        if _catalog_visible(row, user, courses)
    ]
    direct: dict[int, int] = {}
    for category_id in assets:
        if category_id is not None:
            direct[category_id] = direct.get(category_id, 0) + 1

    children: dict[int, list[int]] = {}
    for row in rows:
        if row.parent_id is not None:
            children.setdefault(row.parent_id, []).append(row.id or 0)

    def total(node_id: int, seen: Optional[set[int]] = None) -> int:
        # parent_id 没有外键，旧数据可能形成环；递归时防一下，不能把 API 打挂。
        seen = set() if seen is None else seen
        if node_id in seen:
            return 0
        seen.add(node_id)
        return direct.get(node_id, 0) + sum(
            total(child, seen) for child in children.get(node_id, [])
        )

    categories = [
        {
            "id": row.id,
            "parent_id": row.parent_id,
            "name": row.name,
            "sort": row.sort,
            "count": total(row.id or 0),
        }
        for row in rows
    ]
    categories.sort(key=lambda item: (item["parent_id"] is not None, item["parent_id"] or 0, item["sort"], item["id"] or 0))
    return {
        "count": len(categories),
        "total_assets": len(assets),
        "unclassified": sum(1 for a in assets if a is None),
        "categories": categories,
    }


@router.get("/assets3d", summary="列出 3D 资源")
def list_assets(
    course_uuid: Optional[str] = Query(default=None),
    kp_id: Optional[int] = Query(default=None),
    include_drafts: bool = Query(default=False, description="是否包含未发布资产（仅编辑者）"),
    session: Session = Depends(get_session),
    user: Optional[User] = Depends(get_optional_user),
) -> dict:
    """按课程/知识点筛选 3D 资源。

    权限：登录用户的默认视图是"只看已发布"；``include_drafts=true`` 时
    额外返回草稿，但仅限该课程的编辑者或管理员。早期版本用
    ``user is None`` 判断，而路由本身要求登录，导致草稿对全体学生可见；
    不传 ``course_uuid`` 时还会返回全库资产。
    """
    statement = select(Asset3D)
    if course_uuid:
        course = get_course_or_404(session, course_uuid)
        ensure_can_view(user, course)
        statement = statement.where(Asset3D.course_uuid == course_uuid)
    if kp_id is not None:
        statement = statement.where(Asset3D.kp_id == kp_id)

    rows = list(session.exec(statement.order_by(Asset3D.id.desc())).all())  # type: ignore[attr-defined]

    if not include_drafts:
        rows = [row for row in rows if row.status == "published"]
    elif course_uuid:
        # 课程内：能编辑这门课的人（教师本人 / 管理员）可以看到草稿
        if not (user and can_edit(user, course)):
            rows = [row for row in rows if row.status == "published"]
    elif user is None:
        rows = [row for row in rows if row.status == "published"]
    elif user.role != UserRole.ADMIN:
        # 全局入口没有课程上下文：教师只能看到「已发布 + 自己上传的草稿」，
        # 不能借此看到别的教师的草稿（旧实现把教师整体排除，刚建的草稿建完就消失）。
        rows = [
            row
            for row in rows
            if row.status == "published" or row.owner_id == user.id
        ]
    # 课程草稿/归档里的 published 资产不能因为资产自身 status 而绕过课程可见性。
    courses = _courses_by_uuid(session)
    rows = [row for row in rows if _asset_visible(row, user, courses)]
    return {"count": len(rows), "assets": [payload(row, user) for row in rows]}


@router.post("/assets3d/convert", summary="上传 STEP/IGES 并转换为 GLB")
async def convert_cad(
    file: UploadFile = File(...),
    name: str = Form(default=""),
    tolerance: float = Form(default=0.1),
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> dict:
    """教师上传 STEP/STP/IGES/STL，服务端转换成 GLB 并登记为媒体文件。

    返回 ``{media, manifest, stats}``：前端拿到 ``media.media_uuid`` 作为
    ``glb_path``、把 ``manifest`` 填进编辑器，再由教师补目录/知识点后保存。

    CAD 依赖（cadquery-ocp / trimesh）是**延迟导入**的，服务启动时不加载；
    转换在线程池里执行，不阻塞其它请求。单个装配体通常几秒到几十秒。
    """
    if user.role == UserRole.STUDENT:
        raise HTTPException(status_code=403, detail="只有教师或管理员可以上传 CAD 模型")

    raw_name = (file.filename or "model.step").replace("\\", "/").split("/")[-1]
    suffix = FsPath(raw_name).suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise HTTPException(status_code=422, detail="只支持 .step / .stp / .iges / .igs / .stl 文件")

    if file.size is not None and file.size > MAX_CAD_BYTES:
        raise HTTPException(status_code=413, detail="文件超过 80MB 限制")
    data = await file.read()
    if not data:
        raise HTTPException(status_code=422, detail="文件为空")
    if len(data) > MAX_CAD_BYTES:
        raise HTTPException(status_code=413, detail="文件超过 80MB 限制")

    if tolerance < 0.01 or tolerance > 2.0:
        raise HTTPException(status_code=422, detail="tolerance 需在 0.01~2.0 之间")

    from app.services.assets3d.converter import CadUnavailable, convert_file, model_id_from

    if not name.strip():
        name = model_id_from(raw_name)

    with tempfile.TemporaryDirectory(prefix="mechmind-cad-") as tmp:
        src = FsPath(tmp) / raw_name
        src.write_bytes(data)
        try:
            manifest, stats = await run_in_threadpool(
                convert_file,
                src,
                FsPath(tmp),
                tolerance=tolerance,
                model_id=model_id_from(raw_name),
            )
        except CadUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - 转换失败的原因要原样告诉教师
            logger.warning("CAD 转换失败：%s", exc)
            raise HTTPException(status_code=422, detail=f"模型转换失败：{exc}") from exc

        glb_bytes = (FsPath(tmp) / f"{stats['model_id']}.glb").read_bytes()
        if len(glb_bytes) > MAX_CONVERTED_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"转换后的 GLB 超过 {MAX_CONVERTED_BYTES // (1024 * 1024)}MB 限制",
            )

    media = await store_media_bytes(
        session,
        glb_bytes,
        filename=f"{name}.glb",
        mime="model/gltf-binary",
        uploader_id=user.id,
    )
    return {
        "media": media_payload(media),
        "manifest": manifest,
        "stats": {
            "parts": stats["parts"],
            "triangles": stats["triangles"],
            "glb_bytes": stats["glb_bytes"],
            "elapsed": stats["elapsed"],
            "warnings": stats["warnings"],
        },
        "suggested_name": name,
    }


@router.post("/assets3d", summary="创建 3D 资源")
def create_asset(
    body: Asset3DCreate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """写入 manifest 与 hotspots（原样存取）。"""
    if body.course_uuid:
        course = get_course_or_404(session, body.course_uuid)
        ensure_can_edit(user, course)
    else:
        if user.role == UserRole.STUDENT:
            raise HTTPException(status_code=403, detail="只有教师或管理员可以创建 3D 资源")
    _validate_kp(session, body.kp_id, body.course_uuid)
    _validate_category(session, body.category_id)
    _validate_glb(session, body.glb_path, user)

    asset = Asset3D(
        course_uuid=body.course_uuid,
        kp_id=body.kp_id,
        category_id=body.category_id,
        owner_id=user.id,
        name=body.name,
        glb_path=body.glb_path,
        manifest=body.manifest,
        hotspots=body.hotspots,
        status=body.status,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    session.add(asset)
    session.commit()
    session.refresh(asset)
    return payload(asset, user)


@router.get("/assets3d/{asset_id}", summary="3D 资源详情")
def get_asset(
    asset_id: int,
    session: Session = Depends(get_session),
    user: Optional[User] = Depends(get_optional_user),
) -> dict:
    """读取单个 3D 资源（含 manifest 与热点）。"""
    asset = session.get(Asset3D, asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="3D 资源不存在")
    if asset.status == "published" and not can_view(asset, user, session):
        raise HTTPException(status_code=404, detail="3D 资源不存在")
    if asset.status != "published":
        visible = False
        if user is not None:
            if user.role == UserRole.ADMIN or asset.owner_id == user.id:
                visible = True
            elif asset.course_uuid:
                course = get_course_or_404(session, asset.course_uuid)
                visible = can_edit(user, course)
        if not visible:
            raise HTTPException(status_code=404, detail="3D 资源不存在")
    return payload(asset, user)


@router.patch("/assets3d/{asset_id}", summary="更新 3D 资源")
def update_asset(
    asset_id: int,
    body: Asset3DUpdate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """局部更新；``manifest``/``hotspots`` 整体替换。"""
    asset = session.get(Asset3D, asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="3D 资源不存在")
    if asset.course_uuid:
        course = get_course_or_404(session, asset.course_uuid)
        ensure_can_edit(user, course)
    elif user.role == UserRole.STUDENT:
        raise HTTPException(status_code=403, detail="只有教师或管理员可以维护 3D 资源")
    if not can_manage(asset, user):
        raise HTTPException(status_code=403, detail="只能修改自己上传的模型")

    data = body.model_dump(exclude_unset=True)
    if "kp_id" in data:
        _validate_kp(session, data["kp_id"], asset.course_uuid)
    if "category_id" in data:
        _validate_category(session, data["category_id"])
    if data.get("glb_path"):
        _validate_glb(session, data["glb_path"], user)
    # kp_id/category_id 是数据库可空列，允许显式 null 清空；name/glb_path/
    # manifest/hotspots/status 是 NOT NULL，显式 null 统一 422，不落库。
    apply_patch(asset, data, nullable={"kp_id", "category_id"})
    asset.updated_at = utcnow()
    session.add(asset)
    session.commit()
    session.refresh(asset)
    return payload(asset, user)


@router.delete("/assets3d/{asset_id}", summary="删除 3D 资源")
def delete_asset(
    asset_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """删除 3D 资源记录（GLB 文件本身走媒体接口删除）。"""
    asset = session.get(Asset3D, asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="3D 资源不存在")
    if asset.course_uuid:
        course = get_course_or_404(session, asset.course_uuid)
        ensure_can_edit(user, course)
    elif user.role == UserRole.STUDENT:
        raise HTTPException(status_code=403, detail="只有教师或管理员可以维护 3D 资源")
    if not can_manage(asset, user):
        raise HTTPException(status_code=403, detail="只能删除自己上传的模型")
    session.delete(asset)
    session.commit()
    return {"deleted": asset_id}


__all__ = ["router"]

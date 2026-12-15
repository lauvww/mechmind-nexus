"""媒体接口：上传、下载、删除。

安全要点：
- 上传文件名只保留 basename，防止 ``../../etc/passwd`` 路径穿越；
- 存储路径按 ``<sha256 前 2 位>/<uuid>.<ext>`` 组织，避免同名覆盖与目录过大；
- 下载用 ``StreamingResponse``，并强制 ``Content-Disposition`` 为附件，
  防止浏览器把上传的 HTML/SVG 当作页面执行；
- 删除时校验路径确实位于上传目录内。
"""

from __future__ import annotations

import hashlib
import logging
import mimetypes
import os
from pathlib import Path
from typing import Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlmodel import Session, select
from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.core.security import get_current_user, get_optional_user
from app.core.time import iso_utc
from app.db import get_session
from app.models import MediaFile, User, UserRole
from app.models.user import utcnow

logger = logging.getLogger(__name__)

router = APIRouter()

MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50MB

# 允许上传的 MIME 白名单（图片/PDF/GLB/文本/音视频）
_ALLOWED_PREFIXES = ("image/", "video/", "audio/", "text/")
_ALLOWED_EXACT = {
    "application/pdf",
    "application/octet-stream",  # .glb 常被识别成这个
    "model/gltf-binary",
    "application/json",
}


def _safe_suffix(filename: str) -> str:
    """取扩展名（仅字母数字），无扩展名返回空串。"""
    suffix = Path(filename).suffix.lower()
    if len(suffix) > 12:
        return ""
    if suffix and not suffix[1:].isalnum():
        return ""
    return suffix


def media_payload(media: MediaFile) -> dict:
    """媒体的对外结构（含下载地址）。"""
    return {
        "id": media.id,
        "media_uuid": media.media_uuid,
        "filename": media.filename,
        "mime": media.mime,
        "size": media.size,
        "uploader_id": media.uploader_id,
        "url": f"/api/media/{media.media_uuid}",
        "created_at": iso_utc(media.created_at),
    }


def _write_blob(data: bytes, filename: str) -> tuple[str, int]:
    """纯文件操作：计算内容寻址路径并原子落盘（线程池里执行，不碰 Session）。

    路径 ``<sha256 前 2 位>/<sha256 前 32 位><扩展名>``：同内容只落一份，
    不同记录可共享同一 ``stored_path``。先写临时文件再 ``os.replace``，
    避免写到一半崩溃后把不完整文件当成已完成。
    """
    digest = hashlib.sha256(data).hexdigest()
    suffix = _safe_suffix(filename)
    relative = Path(digest[:2]) / f"{digest[:32]}{suffix}"
    target = settings.upload_path / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        temp = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
        try:
            temp.write_bytes(data)
            os.replace(temp, target)
        finally:
            if temp.exists():
                temp.unlink()
    return str(relative), len(data)


def _create_media_record(
    session: Session,
    *,
    stored_path: str,
    size: int,
    filename: str,
    mime: str,
    uploader_id: int,
) -> MediaFile:
    """在调用方线程（事件循环）里写 MediaFile，Session 不跨线程。"""
    media = MediaFile(
        filename=filename,
        stored_path=stored_path,
        mime=mime,
        size=size,
        uploader_id=uploader_id,
        created_at=utcnow(),
    )
    session.add(media)
    session.commit()
    session.refresh(media)
    return media


async def store_media_bytes(
    session: Session,
    data: bytes,
    *,
    filename: str,
    mime: str,
    uploader_id: int,
) -> MediaFile:
    """把字节写进内容寻址目录并创建媒体记录。

    哈希与写盘放进线程池，避免大文件阻塞事件循环；DB 插入仍在原线程，
    Session 不进入线程池。
    """
    stored_path, size = await run_in_threadpool(_write_blob, data, filename)
    try:
        return _create_media_record(
            session,
            stored_path=stored_path,
            size=size,
            filename=filename,
            mime=mime,
            uploader_id=uploader_id,
        )
    except Exception:
        # 元数据 commit 失败时，落盘文件不能留成孤儿；相同内容可能已被别的
        # MediaFile 引用，只有确认无人引用才删磁盘。
        session.rollback()
        try:
            referenced = session.exec(
                select(MediaFile.id).where(MediaFile.stored_path == stored_path)
            ).first()
            if referenced is None:
                (settings.upload_path / stored_path).unlink(missing_ok=True)
        except Exception:
            logger.exception('清理失败上传的媒体文件失败：%s', stored_path)
        raise


@router.post("/media", summary="上传文件")
async def upload_media(
    file: UploadFile = File(...),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """保存文件到本地目录并写元数据。

    任何登录用户都可以上传（学生交作业需要），但只允许白名单类型。
    """
    raw_name = (file.filename or "upload.bin").replace("\\", "/").split("/")[-1]
    mime = file.content_type or mimetypes.guess_type(raw_name)[0] or "application/octet-stream"
    if not (mime.startswith(_ALLOWED_PREFIXES) or mime in _ALLOWED_EXACT):
        raise HTTPException(status_code=415, detail=f"不支持的文件类型：{mime}")

    # 先看 UploadFile.size（Starlette 在解析 multipart 时已统计），
    # 不要先 read() 到内存再拒绝——那等于限制完全没起作用。
    if file.size is not None and file.size > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="文件超过 50MB 限制")
    data = await file.read()
    if not data:
        raise HTTPException(status_code=422, detail="文件为空")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="文件超过 50MB 限制")

    media = await store_media_bytes(
        session,
        data,
        filename=raw_name,
        mime=mime,
        uploader_id=user.id,
    )
    return media_payload(media)


def _teacher_attachment_uuids(session: Session, user: User) -> set[str]:
    """当前教师有效任教教学班内学生作业提交引用的附件 uuid 集合。"""
    from app.models import CourseOfferingTeacher, TeachingTask, TeachingTaskSubmission

    offering_ids = [
        int(row)
        for row in session.exec(
            select(CourseOfferingTeacher.offering_id).where(
                CourseOfferingTeacher.teacher_id == user.id,
                CourseOfferingTeacher.is_active == True,  # noqa: E712
            )
        ).all()
        if row is not None
    ]
    if not offering_ids:
        return set()
    task_ids = [
        int(row)
        for row in session.exec(
            select(TeachingTask.id).where(
                TeachingTask.offering_id.in_(offering_ids)  # type: ignore[attr-defined]
            )
        ).all()
        if row is not None
    ]
    if not task_ids:
        return set()
    allowed: set[str] = set()
    rows = session.exec(
        select(TeachingTaskSubmission.attachment_refs).where(
            TeachingTaskSubmission.task_id.in_(task_ids)  # type: ignore[attr-defined]
        )
    ).all()
    for refs in rows:
        if isinstance(refs, list):
            allowed.update(str(item) for item in refs if item)
    return allowed


def _teacher_can_access_media(session: Session, user: User, media: MediaFile) -> bool:
    if media.uploader_id == user.id:
        return True
    if _is_public_asset(session, media.media_uuid):
        return True
    return media.media_uuid in _teacher_attachment_uuids(session, user)


@router.get("/media", summary="媒体列表")
def list_media(
    session: Session = Depends(get_session),
    user: Optional[User] = Depends(get_optional_user),
) -> dict:
    """教师/管理员看全部；学生只看自己上传的。"""
    statement = select(MediaFile)
    if user is None:
        raise HTTPException(status_code=401, detail="请先登录")
    if user.role == UserRole.STUDENT:
        statement = statement.where(MediaFile.uploader_id == user.id)
    rows = list(session.exec(statement.order_by(MediaFile.id.desc())).all())  # type: ignore[attr-defined]
    if user.role == UserRole.TEACHER:
        # 教师只看到自己上传、公开三维资产引用、以及自己有效任教教学班学生提交的附件；
        # 不能借全局媒体列表枚举其它班级/教师的文件。
        rows = [row for row in rows if _teacher_can_access_media(session, user, row)]
    return {"count": len(rows), "media": [media_payload(row) for row in rows]}


def _resolve_media(session: Session, media_uuid: str) -> MediaFile:
    """按 uuid 取媒体，并确认存储路径合法。"""
    media = session.exec(select(MediaFile).where(MediaFile.media_uuid == media_uuid)).first()
    if media is None:
        raise HTTPException(status_code=404, detail="文件不存在")
    upload_root = settings.upload_path.resolve()
    path = (upload_root / media.stored_path).resolve()
    # is_relative_to 比字符串前缀安全：/data/uploads_evil 不会被误判在 /data/uploads 内
    if not path.is_relative_to(upload_root) or not path.is_file():
        raise HTTPException(status_code=404, detail="文件已丢失")
    return media


def _referenced_by_asset(session: Session, media_uuid: str) -> bool:
    """该媒体是否被任何 3D 资产引用（不论发布状态）。

    与 ``_is_public_asset`` 的区别：那个只看 published（决定学生能否看），
    这个看全部（决定磁盘文件能不能删）——草稿资产同样在引用这个文件。
    """
    from app.models import Asset3D  # 局部导入，避免循环依赖

    return session.exec(
        select(Asset3D).where(Asset3D.glb_path == media_uuid)
    ).first() is not None


def _is_public_asset(session: Session, media_uuid: str) -> bool:
    """该媒体是否被学生可见的 3D 资产引用。

    资产自身 published 不够：资产挂在草稿/归档课程下时，详情接口已经
    404，媒体下载也必须一起挡住，否则拿到 uuid 就能绕过课程可见性。
    """
    from app.models import Asset3D, Course, CourseStatus

    rows = session.exec(
        select(Asset3D).where(
            Asset3D.glb_path == media_uuid,
            Asset3D.status == "published",
        )
    ).all()
    from app.models import KnowledgePoint, KnowledgePointAsset3D

    for row in rows:
        if not row.course_uuid:
            return True
        course = session.exec(
            select(Course).where(Course.course_uuid == row.course_uuid)
        ).first()
        if course is not None and course.status == CourseStatus.PUBLISHED:
            return True
        # 跨课程复用：模型通过已发布课程中的已发布知识点关联对学生可见
        linked = session.exec(
            select(KnowledgePointAsset3D.id)
            .join(KnowledgePoint, KnowledgePoint.id == KnowledgePointAsset3D.knowledge_point_id)
            .join(Course, Course.id == KnowledgePoint.course_id)
            .where(
                KnowledgePointAsset3D.asset_id == row.id,
                KnowledgePoint.status == "published",
                Course.status == CourseStatus.PUBLISHED,
            )
            .limit(1)
        ).first()
        if linked is not None:
            return True
    return False


@router.get("/media/{media_uuid}", summary="下载/预览文件")
def download_media(
    media_uuid: str,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> FileResponse:
    """返回文件本体（附件下载，避免 HTML/SVG 被当页面执行）。

    早期版本无任何鉴权：任何人拿到 uuid 就能下载学生作业、教师课件，
    uuid 不可枚举不能替代鉴权。现在要求登录，且满足以下之一：
    - 上传者本人；
    - 教师/管理员；
    - 被「已发布」3D 资产引用的模型（学生需要看课程模型）。
    """
    media = _resolve_media(session, media_uuid)
    if user.role == UserRole.ADMIN:
        allowed = True
    elif user.role == UserRole.TEACHER:
        allowed = _teacher_can_access_media(session, user, media)
    else:
        allowed = media.uploader_id == user.id or _is_public_asset(session, media_uuid)
    if not allowed:
        raise HTTPException(status_code=403, detail="无权访问该文件")
    path = settings.upload_path / media.stored_path
    return FileResponse(
        path,
        media_type=media.mime,
        filename=media.filename,
        content_disposition_type="attachment",
    )


@router.delete("/media/{media_uuid}", summary="删除文件")
def delete_media(
    media_uuid: str,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """删除记录与磁盘文件。

    权限：上传者本人或管理员。教师之间也不能互删课件——早期版本只要
    角色不是学生就一律放行，任何一个教师都能删别人的文件。

    去重存储：相同内容的文件在磁盘上只有一份（``stored_path`` 按内容寻址），
    多条记录可能指向同一个文件。所以删磁盘文件前必须确认没有别的东西还在引用
    它——否则会把在用的模型一起删掉。引用有两类，都要查：

    1. 另一条 ``MediaFile`` 指向同一 ``stored_path``（2026-11-25 实测踩到：删一条
       重复上传的孤儿媒体，导致 3D 资产的 GLB 从磁盘消失、下载 404）；
    2. 某个 ``Asset3D.glb_path`` 正指向这个 ``media_uuid``——这种引用**不体现在
       stored_path 上**（资产记的是 uuid，不是路径），只查媒体记录会漏。实测：删掉
       已发布资产引用的媒体记录后，学生下载 404，而资产记录仍挂着一个失效 uuid。
    """
    media = _resolve_media(session, media_uuid)
    if user.role != UserRole.ADMIN and media.uploader_id != user.id:
        raise HTTPException(status_code=403, detail="只能删除自己上传的文件")
    path = settings.upload_path / media.stored_path
    # 资产引用的是 uuid，不是 stored_path：命中时连元数据都不能删，否则资产会指向
    # 一个不存在的 media，学生下载直接 404。必须先解绑。
    if _referenced_by_asset(session, media_uuid):
        raise HTTPException(
            status_code=409,
            detail="该媒体正被 3D 资产引用，请先在资产中解除引用再删除",
        )
    # 先提交元数据删除，再删磁盘：反过来一旦 commit 失败，记录会指向一个
    # 已经不存在的文件（比留下一个孤儿文件更难恢复）。提交后重新查引用，
    # 期间若有同内容上传创建了新记录，文件不能删。
    session.delete(media)
    session.commit()
    remaining = session.exec(
        select(MediaFile.id).where(MediaFile.stored_path == media.stored_path)
    ).all()
    if remaining:
        logger.info(
            "保留磁盘文件 %s：仍有 %d 条媒体记录引用同一路径",
            path,
            len(remaining),
        )
    else:
        try:
            if path.is_file():
                path.unlink()
                _prune_empty_dirs(path.parent, settings.upload_path)
        except OSError:  # pragma: no cover - 磁盘异常不阻塞元数据清理
            logger.warning("删除文件失败：%s", path, exc_info=True)
    return {"deleted": media_uuid}


def _prune_empty_dirs(start: Path, root: Path) -> None:
    """删文件后顺带清掉空的分片目录（uploads/ab/ 这种），不留空壳。"""
    current = start
    root = root.resolve()
    while current.resolve() != root and root in current.resolve().parents:
        try:
            current.rmdir()
        except OSError:
            return
        current = current.parent


__all__ = ["router"]

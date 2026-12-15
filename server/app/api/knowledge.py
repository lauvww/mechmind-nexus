"""机理智枢：知识库接口（规范知识内容 / 知识点关联 / 检索 / 索引状态）。

路由前缀：``/api/v1/mechmind``

设计要点（2026-11-27 重构后）：

- **没有“资料（document）”这一层**：上传的一段文本会切成规范知识内容，
  直接关联到一个或多个知识点；完全重复的正文按 ``content_hash`` 合并成一份。
- 知识内容不保存书名/作者/出版社/文件名/原路径/页码——来源只登记在语料
  台账里，界面与检索都只看到知识点式标题。
- 写操作要求课程编辑权（教师本人或管理员）。
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import delete, func
from sqlmodel import Session, select

from app.core.deps import (
    can_edit,
    can_view,
    ensure_can_edit,
    ensure_can_view,
    get_course_or_404,
)
from app.core.security import get_current_user
from app.core.time import iso_utc
from app.db import get_session
from app.models import (
    ChunkKnowledgePoint,
    ChunkVector,
    Course,
    CourseStatus,
    KnowledgeChunk,
    KnowledgePoint,
    User,
    UserRole,
)
from app.models.user import utcnow
from app.services.knowledge import fts_index, ingestion, retrieval, scope
from app.services.knowledge.cache import invalidate_retrieval

logger = logging.getLogger(__name__)

router = APIRouter()

MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 单次导入 20MB 上限

# 教材入库只接受纯文本：扩展名 + MIME 双重校验。
# 浏览器/命令行对 .md 常报 text/markdown、text/plain 或 application/octet-stream。
_ALLOWED_UPLOAD_MIMES = {
    "",
    "text/plain",
    "text/markdown",
    "text/x-markdown",
    "application/octet-stream",
}


# ---------------------------------------------------------------------------
# 请求/响应模型
# ---------------------------------------------------------------------------


class ChunkCreate(BaseModel):
    """以 JSON 方式导入知识文本。"""

    course_uuid: str = Field(min_length=1)
    kp_ids: list[int] = Field(min_length=1, description="关联的知识点（可跨章节）")
    title: str = Field(default="", max_length=500)
    text: str = Field(min_length=1)
    content_type: str = Field(default="text", pattern="^(text|formula|example|reference)$")


class ChunkUpdate(BaseModel):
    """更新一条知识内容。"""

    title: Optional[str] = None
    content: Optional[str] = None
    content_type: Optional[str] = Field(
        default=None, pattern="^(text|formula|example|reference)$"
    )
    quality_status: Optional[str] = Field(default=None, pattern="^(pending|approved|rejected)$")
    status: Optional[str] = Field(default=None, pattern="^(draft|published|archived)$")
    # core | supplementary | reference：改挂知识点时明确归属，缺省保留原 core
    relation_type: Optional[str] = Field(
        default=None, pattern="^(core|supplementary|reference)$"
    )
    # 内容不能变成无归属：空列表 422；删除内容走 DELETE 接口。
    kp_ids: Optional[list[int]] = Field(default=None, min_length=1)


def chunk_payload(row: KnowledgeChunk, kp_ids: Optional[list[int]] = None) -> dict:
    """知识内容的对外结构。"""
    return {
        "id": row.id,
        "title": row.title,
        "content_type": row.content_type,
        "quality_status": row.quality_status,
        "status": row.status,
        "token_count": row.token_count,
        "char_count": len(row.content or ""),
        "kp_ids": kp_ids or [],
        "created_at": iso_utc(row.created_at),
        "updated_at": iso_utc(row.updated_at),
    }


def _links_for(session: Session, chunk_ids: list[int]) -> dict[int, list[dict]]:
    """批量取内容 → 知识点关联（含知识点编码/标题/关系类型）。"""
    if not chunk_ids:
        return {}
    rows = session.exec(
        select(ChunkKnowledgePoint, KnowledgePoint)
        .join(KnowledgePoint, KnowledgePoint.id == ChunkKnowledgePoint.kp_id)
        .where(ChunkKnowledgePoint.chunk_id.in_(chunk_ids))  # type: ignore[attr-defined]
    ).all()
    result: dict[int, list[dict]] = {}
    for link, point in rows:
        result.setdefault(int(link.chunk_id), []).append(
            {
                "kp_id": int(point.id or 0),
                "code": point.code,
                "title": point.title,
                "relation_type": link.relation_type,
                "review_status": link.review_status,
            }
        )
    return result


# ---------------------------------------------------------------------------
# 索引状态
# ---------------------------------------------------------------------------


@router.get("/knowledge/index/status", summary="索引状态")
def index_status(
    course_uuid: str = Query(...),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """返回内容数、token 估算与每章内容数。"""
    course = get_course_or_404(session, course_uuid)
    ensure_can_edit(user, course)
    state = ingestion.course_index_state(session, course.course_uuid)
    state["bm25_index"] = _index_brief(session, "bm25")
    state["embedding_index"] = _index_brief(session, "embedding")
    return state


def _index_brief(session: Session, index_type: str) -> Optional[dict]:
    if index_type == "bm25":
        # 词法索引已持久化到 SQLite FTS5：这里直接报实际条数，不再假装
        # “进程内索引没有一次构建”。缺失条数即尚未回填/同步的内容。
        state = fts_index.status(session)
        total = state["chunk_count"]
        # search 行存在不等于 FTS 倒排可用：FTS 为空时 built_count 必须是 0。
        built = min(state["search_count"], state["fts_count"])
        return {
            "id": None,
            "model_name": "fts5",
            "model_version": "unicode61",
            "corpus_revision": f"chunks-{total}",
            "total_count": total,
            "built_count": built,
            "failed_count": max(0, total - built),
            "activated_at": None,
        }
    row = ingestion.current_index(session, index_type)
    if row is None:
        return None
    return {
        "id": row.id,
        "model_name": row.model_name,
        "model_version": row.model_version,
        "corpus_revision": row.corpus_revision,
        "total_count": row.total_count,
        "built_count": row.built_count,
        "failed_count": row.failed_count,
        "activated_at": iso_utc(row.activated_at),
    }


@router.post("/knowledge/index", summary="刷新课程检索缓存")
def rebuild_index(
    course_uuid: str = Query(...),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """让课程的知识内容重新参与检索（只清 FTS 统计与向量 scope 视图）。

    FTS5 索引随内容写入同事务同步，不需要“重建”；这里只清进程内统计缓存。
    向量索引由 ``python scripts/ops/cli.py index-build`` 独立增量构建，
    台账由那条命令维护。
    """
    course = get_course_or_404(session, course_uuid)
    ensure_can_edit(user, course)

    state = ingestion.course_index_state(session, course.course_uuid)
    invalidate_retrieval([course.course_uuid])

    from app.services.knowledge import embedding

    if not embedding.available():
        note = "本地向量模型不可用，当前只走词法检索"
    else:
        note = "仅刷新了检索统计缓存；向量索引未重建，如需补齐请运行 python scripts/ops/cli.py index-build --all"
    return {"course_uuid": course.course_uuid, "state": state, "note": note}


@router.get("/knowledge/chunks", summary="查看知识内容（审核/调试用）")
def list_chunks(
    course_uuid: str = Query(...),
    kp_id: Optional[int] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """列出课程的知识内容（按可选知识点过滤），供教师核对索引质量。"""
    course = get_course_or_404(session, course_uuid)
    ensure_can_edit(user, course)

    if kp_id is not None:
        point = session.get(KnowledgePoint, kp_id)
        if point is None or point.course_id != course.id:
            raise HTTPException(status_code=422, detail="知识点不存在或不属于该课程")
        chunk_ids = [
            int(row)
            for row in session.exec(
                select(ChunkKnowledgePoint.chunk_id)
                .join(KnowledgeChunk, KnowledgeChunk.id == ChunkKnowledgePoint.chunk_id)
                .where(
                    ChunkKnowledgePoint.kp_id == kp_id,
                    KnowledgeChunk.status == "published",
                    KnowledgeChunk.quality_status == "approved",
                )
            ).all()
        ]
    else:
        chunk_ids = sorted(
            scope.visible_chunk_ids(session, scope.for_course(course.course_uuid)) or set()
        )
    if not chunk_ids:
        return {"count": 0, "chunks": []}
    rows = list(
        session.exec(
            select(KnowledgeChunk)
            .where(KnowledgeChunk.id.in_(chunk_ids))  # type: ignore[attr-defined]
            .order_by(KnowledgeChunk.id.asc())  # type: ignore[attr-defined]
            .limit(limit)
        ).all()
    )
    links = _links_for(session, [int(row.id or 0) for row in rows])
    return {
        "count": len(rows),
        "chunks": [
            {
                **chunk_payload(row, [item["kp_id"] for item in links.get(int(row.id or 0), [])]),
                "points": links.get(int(row.id or 0), []),
                "content": row.content,
            }
            for row in rows
        ],
    }


# ---------------------------------------------------------------------------
# 检索（供前端"资料检索"页与调试使用）
# ---------------------------------------------------------------------------


@router.get("/knowledge/search", summary="检索知识库")
def search_knowledge(
    course_uuid: str = Query(...),
    q: str = Query(..., min_length=1, max_length=500),
    kp_id: Optional[int] = Query(default=None, description="限定知识点（含其关联知识点）"),
    top_k: int = Query(default=5, ge=1, le=20),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """返回候选内容与"是否有依据"的判定，前端可直接展示引用。"""
    course = get_course_or_404(session, course_uuid)
    ensure_can_view(user, course)
    if kp_id is not None:
        point = session.get(KnowledgePoint, kp_id)
        if point is None or point.course_id != course.id:
            raise HTTPException(status_code=422, detail="知识点不存在或不属于该课程")
        search_scope = scope.for_points(course.course_uuid, [kp_id])
    else:
        search_scope = scope.for_course(course.course_uuid)
    candidates = retrieval.search(session, search_scope, q, top_k=top_k)
    context, citations = retrieval.build_context(candidates)
    return {
        "query": q,
        "has_evidence": retrieval.has_evidence(candidates),
        "min_score": retrieval.DEFAULT_MIN_SCORE,
        "count": len(candidates),
        "candidates": [
            {
                "chunk_id": row.chunk_id,
                "kp_id": row.kp_id,
                "kp_ids": list(row.kp_ids),
                "title": row.title,
                "text": row.text,
                "score": row.score,
                "matched_terms": row.matched_terms,
                "significant_matched": row.significant_matched,
                "content_type": row.content_type,
            }
            for row in candidates
        ],
        "citations": citations,
        "context_preview": context[:1200],
    }


# ---------------------------------------------------------------------------
# 知识内容
# ---------------------------------------------------------------------------


@router.get("/knowledge/chunks/{chunk_id}", summary="单条知识内容详情")
def get_chunk(
    chunk_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """读取一条知识内容（含正文与全部知识点关联）。

    没有关联知识点的孤儿内容只有管理员能读（返回 404，不暴露存在性）；
    有多个关联时，只要其中一门课程对当前用户可见即可——正文本身是共享的。
    """
    row = session.get(KnowledgeChunk, chunk_id)
    if row is None:
        raise HTTPException(status_code=404, detail="知识内容不存在")
    links = _links_for(session, [chunk_id]).get(chunk_id, [])
    if not links:
        if user.role != UserRole.ADMIN:
            raise HTTPException(status_code=404, detail="知识内容不存在")
    else:
        visible = False
        for link in links:
            point = session.get(KnowledgePoint, link["kp_id"])
            if point is None:
                continue
            course = session.get(Course, point.course_id)
            if course is not None and can_view(user, course):
                visible = True
                break
        if not visible:
            raise HTTPException(status_code=404, detail="知识内容不存在")
    return {**chunk_payload(row, [item["kp_id"] for item in links]), "points": links, "content": row.content}


def _validate_kp_ids(session: Session, course_id: int, kp_ids: list[int]) -> list[int]:
    """校验知识点存在且属于该课程，返回去重后的 id。"""
    ids = list(dict.fromkeys(int(kp) for kp in kp_ids))
    rows = session.exec(
        select(KnowledgePoint).where(KnowledgePoint.id.in_(ids))  # type: ignore[attr-defined]
    ).all()
    found = {int(row.id): row for row in rows if row.id is not None}
    missing = [kp for kp in ids if kp not in found]
    if missing:
        raise HTTPException(status_code=404, detail=f"知识点不存在：{missing}")
    foreign = [kp for kp in ids if found[kp].course_id != course_id]
    if foreign:
        raise HTTPException(status_code=422, detail=f"知识点不属于该课程：{foreign}")
    return ids


def _store_chunks(
    session: Session,
    *,
    course_uuid: str,
    kp_ids: list[int],
    title: str,
    text: str,
    content_type: str,
) -> dict:
    """校验并写入知识内容（按 content_hash 去重）。"""
    if not text.strip():
        raise HTTPException(status_code=422, detail="知识正文不能为空")
    course = get_course_or_404(session, course_uuid)
    valid_ids = _validate_kp_ids(session, int(course.id), kp_ids)

    try:
        result = ingestion.import_text(
            session,
            course_uuid=course.course_uuid,
            text=text,
            kp_ids=valid_ids,
            title=title,
            content_type=content_type,
            commit=True,
        )
    except ValueError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    # FTS5 索引与正文同事务写入，内容落库即可检索；这里清掉统计/向量 scope
    # 缓存，避免旧可见集合与新内容混用。
    # 草稿课的资料不进全库可见范围，别为一次备课把全库索引打掉。
    invalidate_retrieval(
        [course.course_uuid],
        affects_global=course.status == CourseStatus.PUBLISHED,
    )

    rows = session.exec(
        select(KnowledgeChunk).where(KnowledgeChunk.id.in_(result["chunk_ids"]))  # type: ignore[attr-defined]
    ).all()
    links = _links_for(session, result["chunk_ids"])
    return {
        "course_uuid": course.course_uuid,
        "kp_ids": valid_ids,
        "chunks": result["chunks"],
        "created": result["created"],
        "reused": result["reused"],
        "items": [
            {
                **chunk_payload(row, [item["kp_id"] for item in links.get(int(row.id or 0), [])]),
                "points": links.get(int(row.id or 0), []),
            }
            for row in rows
        ],
    }


@router.post("/knowledge/chunks", summary="导入知识文本（JSON）")
def create_chunks(
    payload: ChunkCreate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """以 JSON 提交一段正文，切成知识内容并关联到指定知识点。"""
    course = get_course_or_404(session, payload.course_uuid)
    ensure_can_edit(user, course)
    return _store_chunks(
        session,
        course_uuid=course.course_uuid,
        kp_ids=payload.kp_ids,
        title=payload.title,
        text=payload.text,
        content_type=payload.content_type,
    )


def _decode_upload(raw: bytes, filename: str, mime: str = "") -> tuple[str, str]:
    """把上传内容解码成纯文本，返回 ``(文本, content_type)``。

    **只接受 .md / .txt**，并同时校验扩展名与 MIME。PDF 需要在离线阶段完成
    解析与噪声清理（页眉页脚、OCR 错误、排版残留），直接入库会污染知识库；
    需要 PDF 资料时先转成 Markdown 再上传。编码先试 UTF-8（含 BOM），再回退
    GB18030（Windows 中文文本常见），两者都失败则明确拒绝。
    """
    lower = (filename or "").lower()
    if lower.endswith(".pdf"):
        raise HTTPException(
            status_code=422,
            detail="PDF 请先转成 Markdown 或纯文本再上传（PDF 的页眉页脚与 OCR 噪声会污染知识库）",
        )
    if not lower.endswith((".md", ".txt")):
        raise HTTPException(status_code=422, detail="只支持 .md / .txt 文件")

    normalized_mime = (mime or "").split(";", 1)[0].strip().lower()
    if normalized_mime not in _ALLOWED_UPLOAD_MIMES:
        raise HTTPException(
            status_code=415,
            detail=f"文件类型不支持：{normalized_mime or '未知'}（教材入库只接受 .md / .txt 纯文本）",
        )

    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(encoding).strip(), "text"
        except UnicodeDecodeError:
            continue
    raise HTTPException(status_code=422, detail="文件编码无法识别，请另存为 UTF-8 或 GB18030")


@router.post("/knowledge/chunks/upload", summary="导入知识文件（md/txt）")
def upload_chunks(
    course_uuid: str = Form(...),
    kp_ids: str = Form(..., description="逗号分隔的知识点 id"),
    title: str = Form(default=""),
    file: UploadFile = File(...),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """multipart 导入：只接受 txt / md 纯文本，PDF 需先在离线阶段转成 Markdown。"""
    course = get_course_or_404(session, course_uuid)
    ensure_can_edit(user, course)

    if file.size is not None and file.size > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="文件超过 20MB 限制")
    # 多读 1 字节用于判断越界，避免把超大文件整个读进内存。
    raw = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="文件超过 20MB 限制")
    if not raw:
        raise HTTPException(status_code=422, detail="上传文件为空")

    try:
        ids = [int(part) for part in kp_ids.split(",") if part.strip()]
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="kp_ids 必须是逗号分隔的整数") from exc
    if not ids:
        raise HTTPException(status_code=422, detail="请至少选择一个知识点")

    text, content_type = _decode_upload(raw, file.filename or "", file.content_type or "")
    if not text:
        raise HTTPException(status_code=422, detail="未能从文件中提取到文本")

    return _store_chunks(
        session,
        course_uuid=course.course_uuid,
        kp_ids=ids,
        title=title or (file.filename or ""),
        text=text,
        content_type=content_type,
    )


@router.patch("/knowledge/chunks/{chunk_id}", summary="更新知识内容")
def update_chunk(
    chunk_id: int,
    payload: ChunkUpdate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """更新正文/类型/状态，或改挂知识点。

    只改正文不会自动重建向量：词法索引即时同步，语义检索仍是旧向量，
    需要运行 ``python scripts/ops/cli.py index-build``。响应里的
    ``reindex_required`` 提示前端/运维。
    """
    row = session.get(KnowledgeChunk, chunk_id)
    if row is None:
        raise HTTPException(status_code=404, detail="知识内容不存在")

    links = _links_for(session, [chunk_id]).get(chunk_id, [])
    _ensure_can_edit_links(session, links, user)

    data = payload.model_dump(exclude_unset=True)
    for field in ("title", "content", "content_type", "quality_status", "status"):
        if field in data and data[field] is None:
            raise HTTPException(status_code=422, detail=f"{field} 不能为空")

    if "content" in data and data["content"] != row.content:
        from app.models import content_hash as compute_hash

        if not str(data["content"]).strip():
            raise HTTPException(status_code=422, detail="知识正文不能为空")
        duplicate = session.exec(
            select(KnowledgeChunk).where(
                KnowledgeChunk.content_hash == compute_hash(str(data["content"])),
                KnowledgeChunk.id != chunk_id,
            )
        ).first()
        if duplicate is not None:
            raise HTTPException(
                status_code=409,
                detail=f"相同正文已存在（内容 #{duplicate.id}），请直接关联知识点而不是复制内容",
            )
        row.content_hash = compute_hash(str(data["content"]))
        row.token_count = retrieval.count_tokens_estimate(str(data["content"]))
    for field in ("title", "content", "content_type", "quality_status", "status"):
        if field in data:
            setattr(row, field, data[field])
    row.updated_at = utcnow()

    if "kp_ids" in data and data["kp_ids"] is not None:
        wanted = set(_validate_kp_ids_editable(session, list(data["kp_ids"]), user))
        for link in session.exec(
            select(ChunkKnowledgePoint).where(ChunkKnowledgePoint.chunk_id == chunk_id)
        ).all():
            if int(link.kp_id) not in wanted:
                session.delete(link)
        existing = {
            int(link.kp_id)
            for link in session.exec(
                select(ChunkKnowledgePoint).where(ChunkKnowledgePoint.chunk_id == chunk_id)
            ).all()
        }
        # 改挂时不能把 core 降级：显式 relation_type 优先；否则若旧 core
        # 仍在新集合里就保持 core，若旧 core 被移除则自动把第一个新关联补为 core。
        requested = data.get("relation_type")
        old_core_ids = {
            int(link.kp_id)
            for link in session.exec(
                select(ChunkKnowledgePoint).where(
                    ChunkKnowledgePoint.chunk_id == chunk_id,
                    ChunkKnowledgePoint.relation_type == "core",
                )
            ).all()
        }
        kept_core = old_core_ids & wanted
        # 新关联的阅读顺序：接在该知识点已有正文之后，而不是复用 chunk_id。
        # order_index 表示"在此知识点内的教材顺序"，改挂进来的内容属于后补材料。
        next_order: dict[int, int] = {}
        for kp_id in wanted - existing:
            current_max = session.exec(
                select(func.max(ChunkKnowledgePoint.order_index)).where(
                    ChunkKnowledgePoint.kp_id == kp_id
                )
            ).one()
            next_order[kp_id] = int(current_max or 0) + 1
        for kp_id in wanted:
            if kp_id in existing:
                if requested and kp_id in kept_core:
                    for link in session.exec(
                        select(ChunkKnowledgePoint).where(
                            ChunkKnowledgePoint.chunk_id == chunk_id,
                            ChunkKnowledgePoint.kp_id == kp_id,
                        )
                    ).all():
                        link.relation_type = requested
                continue
            if requested:
                relation_type = requested
            elif kept_core:
                relation_type = "supplementary"
            else:
                relation_type = "core"
                kept_core.add(kp_id)
            session.add(
                ChunkKnowledgePoint(
                    chunk_id=chunk_id,
                    kp_id=kp_id,
                    relation_type=relation_type,
                    review_status="approved",
                    order_index=next_order.get(kp_id, chunk_id),
                )
            )
    session.add(row)
    # FTS5 行与正文同事务：正文改了必须重算 search_text/doc_len。
    if "content" in data:
        fts_index.upsert_chunk_session(session, chunk_id, str(row.content), str(row.title))
    else:
        fts_index.ensure_chunk_session(session, chunk_id, str(row.content), str(row.title))
    session.commit()
    session.refresh(row)
    fresh_links = _links_for(session, [chunk_id]).get(chunk_id, [])
    # 改挂知识点会同时影响旧关联与新关联所在的课程
    affected_points = {item["kp_id"] for item in links} | {
        item["kp_id"] for item in fresh_links
    }
    affected_courses, published = scope.course_uuids_of_points(session, affected_points)
    invalidate_retrieval(affected_courses, affects_global=published)
    return {
        **chunk_payload(row, [item["kp_id"] for item in fresh_links]),
        "reindex_required": True,
    }


def _ensure_can_edit_links(
    session: Session, links: list[dict], user: User
) -> set[int]:
    """内容被多门课复用时，必须能编辑**所有**关联课程才允许修改。

    内容表没有"归属课程"字段：一段正文可以同时挂在多门课的知识点上。
    只按第一条关联判权限，会让任课教师改掉别的课程正在用的正文。
    返回关联课程 id 集合，供新增关联时的校验使用。
    """
    course_ids: set[int] = set()
    for link in links:
        point = session.get(KnowledgePoint, link["kp_id"])
        if point is None or point.id is None:
            continue
        course_ids.add(int(point.course_id))
    if not course_ids:
        raise HTTPException(status_code=409, detail="该内容没有关联知识点，无法判定权限")
    for course_id in sorted(course_ids):
        course = session.get(Course, course_id)
        if course is None:
            raise HTTPException(status_code=409, detail="关联的课程已不存在")
        ensure_can_edit(user, course)
    return course_ids


def _validate_kp_ids_editable(
    session: Session, kp_ids: list[int], user: User
) -> list[int]:
    """新关联的知识点：必须存在，且其课程当前用户可编辑。"""
    unique = list(dict.fromkeys(int(kp) for kp in kp_ids))
    if not unique:
        raise HTTPException(status_code=422, detail="请至少选择一个知识点")
    points = {
        int(row.id): row
        for row in session.exec(
            select(KnowledgePoint).where(KnowledgePoint.id.in_(unique))  # type: ignore[attr-defined]
        ).all()
        if row.id is not None
    }
    missing = [kp for kp in unique if kp not in points]
    if missing:
        raise HTTPException(status_code=422, detail=f"知识点不存在：{missing}")
    for kp_id in unique:
        course = session.get(Course, points[kp_id].course_id)
        if course is None:
            raise HTTPException(status_code=422, detail=f"知识点 {kp_id} 的课程不存在")
        if not can_edit(user, course):
            raise HTTPException(
                status_code=403,
                detail=f"不能关联到无权编辑的课程：{course.name}",
            )
    return unique


@router.delete("/knowledge/chunks/{chunk_id}", summary="删除知识内容")
def delete_chunk(
    chunk_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """删除一条知识内容（关联与向量随外键级联）。"""
    row = session.get(KnowledgeChunk, chunk_id)
    if row is None:
        raise HTTPException(status_code=404, detail="知识内容不存在")
    links = _links_for(session, [chunk_id]).get(chunk_id, [])
    _ensure_can_edit_links(session, links, user)
    affected_courses, published = scope.course_uuids_of_points(
        session, [item["kp_id"] for item in links]
    )

    # 向量与正文同一事务：先删向量再删正文，任一步失败整体回滚，
    # 不会出现“正文还在、向量已删”的半状态。
    session.exec(
        delete(ChunkVector).where(ChunkVector.chunk_id == chunk_id)  # type: ignore[attr-defined]
    )
    # FTS5 行显式删除（DELETE 触发器同步 FTS）；外键 CASCADE 是第二道保险。
    fts_index.delete_chunk_session(session, chunk_id)
    session.delete(row)
    session.commit()
    # 这次写操作删了 ChunkVector：必须清全库矩阵，不能只清 scope 视图。
    invalidate_retrieval(
        affected_courses, affects_global=published, vectors_changed=True
    )
    return {"deleted": chunk_id}


__all__ = ["chunk_payload", "router"]

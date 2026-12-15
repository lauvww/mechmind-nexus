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
from app.config import settings
from app.services.knowledge import evidence, ingestion, retrieval, scope, vector_index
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
    state["knowledge_point_index"] = _index_brief(session, "knowledge_point")
    state["knowledge_unit_index"] = _index_brief(session, "knowledge_unit")
    state["semantic_segment_index"] = _index_brief(session, "semantic_segment")
    state["knowledge_engine"] = vector_index.index_state(session)
    return state


def _index_brief(session: Session, index_type: str) -> Optional[dict]:
    """最近一次该粒度的索引构建台账（失败返回最近记录）。"""
    from app.models import KnowledgeIndex
    from sqlmodel import select as sql_select

    row = session.exec(
        sql_select(KnowledgeIndex)
        .where(KnowledgeIndex.index_type == index_type)
        .order_by(KnowledgeIndex.id.desc())  # type: ignore[attr-defined]
    ).first()
    if row is None:
        return None
    return {
        "id": row.id,
        "index_type": row.index_type,
        "model_name": row.model_name,
        "model_version": row.model_version,
        "encoding_config_version": row.encoding_config_version,
        "index_version": row.index_version,
        "corpus_revision": row.corpus_revision,
        "status": row.status,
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
    """清空检索缓存（范围可见集合、召回计划与多粒度向量矩阵缓存）。

    三粒度向量索引由 ``python scripts/ops/cli.py index-build`` 增量构建；
    内容变更后关联向量会标记 stale，需要运行构建命令补齐。
    """
    course = get_course_or_404(session, course_uuid)
    ensure_can_edit(user, course)

    state = ingestion.course_index_state(session, course.course_uuid)
    invalidate_retrieval([course.course_uuid])

    from app.services.knowledge import embedding

    if not embedding.available():
        note = "本地向量模型不可用，语义检索不可用"
    else:
        note = "仅刷新了检索缓存；向量索引未重建，如需补齐请运行 python scripts/ops/cli.py index-build --all"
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
    """语义检索 + Evidence Engine 报告（保持 has_evidence/citations 契约）。"""
    course = get_course_or_404(session, course_uuid)
    ensure_can_view(user, course)
    if kp_id is not None:
        point = session.get(KnowledgePoint, kp_id)
        if point is None or point.course_id != course.id:
            raise HTTPException(status_code=422, detail="知识点不存在或不属于该课程")
        search_scope = scope.for_points(course.course_uuid, [kp_id])
    else:
        search_scope = scope.for_course(course.course_uuid)
    response = retrieval.retrieve(
        session, search_scope, q, top_k=top_k,
        config=retrieval.RetrievalConfig.from_settings(),
    )
    report = evidence.evaluate_evidence(
        session,
        q,
        response,
        use_llm=bool(settings.evidence_llm_enabled),
        user_id=int(user.id),
    )
    context, citations = retrieval.build_context(response.candidates)
    return {
        "query": q,
        "has_evidence": report.status in ("SUFFICIENT", "PARTIAL"),
        "evidence_status": report.status,
        "usable": report.usable,
        "evidence_report": report.to_dict(),
        "evidence_ids": report.evidence_ids,
        "count": len(response.candidates),
        "candidates": [
            {
                "chunk_id": row.chunk_id,
                "kp_id": row.kp_id,
                "kp_ids": list(row.kp_ids),
                "title": row.title,
                "text": row.text,
                "score": row.score,
                "fused_score": round(row.fused_score, 6),
                "rerank_score": round(row.rerank_score, 4)
                if row.rerank_score is not None
                else None,
                "segment_id": row.best_segment_id,
                "segment_text": row.best_segment_text,
                "sources": list(row.sources),
                "channel_scores": {
                    key: round(value, 6) for key, value in row.channel_scores.items()
                },
                "channel_ranks": dict(row.channel_ranks),
                "content_type": row.content_type,
                "course_uuid": row.course_uuid,
            }
            for row in response.candidates
        ],
        "citations": report.citations or citations,
        "context_preview": context[:1200],
        "retrieval_timings_ms": {
            key: round(value, 3) for key, value in response.timings_ms.items()
        },
        "rerank_used": response.rerank_used,
        "rerank_error": response.rerank_error,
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
    # 内容已入库并标记关联向量过期；清掉检索缓存，避免旧可见集合/旧矩阵被使用。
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

    更新正文/标题/状态/关联后，关联知识点、知识单元与语义片段向量会被标记
    stale，检索只使用 ready 且内容版本匹配的向量；需要运行
    ``python scripts/ops/cli.py index-build`` 重建。响应里的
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
    fresh_links_before_commit = _links_for(session, [chunk_id]).get(chunk_id, [])
    affected_points = {item["kp_id"] for item in links} | {
        item["kp_id"] for item in fresh_links_before_commit
    }
    # 内容/标题/状态/关联变化：知识单元、语义片段、关联知识点聚合向量全部标记 stale，
    # 检索只读 ready 且内容版本匹配的行，重建前不会混用旧内容向量。
    vector_index.mark_chunk_stale(session, chunk_id, extra_kp_ids=affected_points)
    session.commit()
    session.refresh(row)
    fresh_links = _links_for(session, [chunk_id]).get(chunk_id, [])
    affected_courses, published = scope.course_uuids_of_points(session, affected_points)
    invalidate_retrieval(
        affected_courses, affects_global=published, vectors_changed=True
    )
    return {
        **chunk_payload(row, [item["kp_id"] for item in fresh_links]),
        "reindex_required": True,
        "evidence_status": "UNCERTAIN",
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

    # 关联知识点聚合依据变化 → 标记其向量 stale；知识单元/片段随外键级联删除。
    vector_index.mark_points_stale(session, [item["kp_id"] for item in links])
    vector_index.mark_chunk_stale(session, chunk_id)
    session.exec(
        delete(ChunkVector).where(ChunkVector.chunk_id == chunk_id)  # type: ignore[attr-defined]
    )
    session.delete(row)
    session.commit()
    # 这次写操作删了 ChunkVector：必须清全库矩阵，不能只清 scope 视图。
    invalidate_retrieval(
        affected_courses, affects_global=published, vectors_changed=True
    )
    return {"deleted": chunk_id}


__all__ = ["chunk_payload", "router"]

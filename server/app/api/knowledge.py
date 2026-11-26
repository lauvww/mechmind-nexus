"""机理智枢：知识库接口（课程知识点 / 资料上传 / 索引）。

路由前缀：``/api/v1/mechmind``

设计要点：
- 全部依赖登录用户；写操作要求课程编辑权（教师本人或管理员）；
- 资料上传支持三种来源：JSON 直传文本、multipart 传 txt/md、PDF（pypdf 解析）；
- 索引是显式动作（``POST /knowledge/index``），不会在上传时隐式重建全课程索引，
  这样教师可以先批量上传再一次性索引。
"""

from __future__ import annotations

import io
import logging
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.core.deps import ensure_can_edit, ensure_can_view, get_course_or_404
from app.core.security import get_current_user
from app.db import get_session
from app.models import KnowledgeChunk, KnowledgeDocument, KnowledgePoint, User
from app.models.user import utcnow
from app.services import indexing, retrieval

logger = logging.getLogger(__name__)

router = APIRouter()

MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 单份资料 20MB 上限


# ---------------------------------------------------------------------------
# 请求/响应模型
# ---------------------------------------------------------------------------


class DocumentCreate(BaseModel):
    """以 JSON 方式上传知识文本。"""

    course_uuid: str = Field(min_length=1)
    kp_id: Optional[int] = None
    title: str = Field(min_length=1, max_length=500)
    source_type: str = Field(default="manual", pattern="^(manual|txt|md|pdf)$")
    license: str = Field(default="", max_length=255)
    filename: str = ""
    raw_text: str = Field(min_length=1)
    auto_index: bool = True


def document_payload(document: KnowledgeDocument) -> dict:
    """资料的对外结构（不含正文，避免响应过大）。"""
    return {
        "id": document.id,
        "course_uuid": document.course_uuid,
        "kp_id": document.kp_id,
        "title": document.title,
        "source_type": document.source_type,
        "license": document.license,
        "filename": document.filename,
        "chunk_count": document.chunk_count,
        "indexed_at": document.indexed_at.isoformat() if document.indexed_at else None,
        "char_count": len(document.raw_text or ""),
        "created_at": document.created_at.isoformat() if document.created_at else None,
    }


# ---------------------------------------------------------------------------
# 索引状态
# ---------------------------------------------------------------------------


@router.get("/knowledge/index/status", summary="索引状态")
def index_status(
    course_uuid: str = Query(...),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """返回文档数、分块数与各文档索引时间。"""
    course = get_course_or_404(session, course_uuid)
    ensure_can_edit(user, course)
    return indexing.course_index_state(session, course.course_uuid)


@router.post("/knowledge/index", summary="重建课程索引（分块 + BM25）")
def rebuild_index(
    course_uuid: str = Query(...),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """对课程下所有资料重新分块并重建 BM25 索引。"""
    course = get_course_or_404(session, course_uuid)
    ensure_can_edit(user, course)
    result = indexing.index_course(session, course.course_uuid)
    return {**result, "state": indexing.course_index_state(session, course.course_uuid)}


@router.get("/knowledge/chunks", summary="查看分块（审核/调试用）")
def list_chunks(
    course_uuid: str = Query(...),
    document_id: Optional[int] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """列出分块正文，方便教师核对索引质量与引用来源。"""
    course = get_course_or_404(session, course_uuid)
    ensure_can_edit(user, course)
    statement = select(KnowledgeChunk).where(KnowledgeChunk.course_uuid == course.course_uuid)
    if document_id is not None:
        statement = statement.where(KnowledgeChunk.document_id == document_id)
    rows = list(
        session.exec(statement.order_by(KnowledgeChunk.id.asc()).limit(limit)).all()  # type: ignore[attr-defined]
    )
    return {
        "count": len(rows),
        "chunks": [
            {
                "id": row.id,
                "document_id": row.document_id,
                "kp_id": row.kp_id,
                "chunk_index": row.chunk_index,
                "tokens": row.tokens,
                "text": row.text,
            }
            for row in rows
        ],
    }


# ---------------------------------------------------------------------------
# 检索（供前端"资料检索"页与调试使用）
# ---------------------------------------------------------------------------


@router.get("/knowledge/search", summary="检索知识库（BM25）")
def search_knowledge(
    course_uuid: str = Query(...),
    q: str = Query(..., min_length=1, max_length=500),
    top_k: int = Query(default=5, ge=1, le=20),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """返回候选分块与"是否有依据"的判定，前端可直接展示引用。"""
    course = get_course_or_404(session, course_uuid)
    ensure_can_view(user, course)
    candidates = retrieval.search(session, course.course_uuid, q, top_k=top_k)
    context, citations = retrieval.build_context(candidates)
    return {
        "query": q,
        "has_evidence": retrieval.has_evidence(candidates),
        "min_score": retrieval.DEFAULT_MIN_SCORE,
        "count": len(candidates),
        "candidates": [
            {
                "chunk_id": row.chunk_id,
                "document_id": row.document_id,
                "kp_id": row.kp_id,
                "title": row.title,
                "text": row.text,
                "score": row.score,
                "matched_terms": row.matched_terms,
                "significant_matched": row.significant_matched,
            }
            for row in candidates
        ],
        "citations": citations,
        "context_preview": context[:1200],
    }


# ---------------------------------------------------------------------------
# 资料
# ---------------------------------------------------------------------------


@router.get("/knowledge/documents", summary="列出知识库资料")
def list_documents(
    course_uuid: str = Query(...),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """返回课程下的资料列表（不含正文，避免响应过大）。

    每条资料附带所属知识点的 ``code`` 与 ``title``，前端可直接展示
    「10-2 齿轮传动的失效形式及设计准则」，而不是内部 id ``#65``。
    """
    course = get_course_or_404(session, course_uuid)
    ensure_can_view(user, course)
    rows = list(
        session.exec(
            select(KnowledgeDocument)
            .where(KnowledgeDocument.course_uuid == course.course_uuid)
            .order_by(KnowledgeDocument.id.asc())
        ).all()
    )
    point_ids = {row.kp_id for row in rows if row.kp_id is not None}
    points: dict[int, KnowledgePoint] = {}
    if point_ids:
        for point in session.exec(
            select(KnowledgePoint).where(
                KnowledgePoint.id.in_(point_ids)  # type: ignore[attr-defined]
            )
        ).all():
            if point.id is not None:
                points[int(point.id)] = point

    documents = []
    for row in rows:
        payload = document_payload(row)
        point = points.get(row.kp_id) if row.kp_id is not None else None
        payload["kp_code"] = point.code if point else ""
        payload["kp_title"] = point.title if point else ""
        documents.append(payload)
    return {"count": len(rows), "documents": documents}


def _store_document(
    session: Session,
    *,
    course_uuid: str,
    kp_id: Optional[int],
    title: str,
    source_type: str,
    license: str,
    filename: str,
    raw_text: str,
    auto_index: bool,
) -> dict:
    """校验并写入资料，可选立即建立索引。"""
    if kp_id is not None:
        point = session.get(KnowledgePoint, kp_id)
        if point is None:
            raise HTTPException(status_code=404, detail="知识点不存在")
        if point.course_uuid != course_uuid:
            raise HTTPException(status_code=422, detail="知识点不属于该课程")
    if not raw_text.strip():
        raise HTTPException(status_code=422, detail="资料正文不能为空")
    # 允许 license 为空：用户明确要求知识库「只做纯粹的知识点」，不出现来源痕迹。
    # 前端 CitationList.vue 对 license 是 v-if 渲染，空串即不显示任何来源标签。
    # 授权状态仍完整记录在 data/raw/<域>/<资料>.meta.yaml（license: 用户自备，
    # license_verified: false，provenance: 用户自备），可离线追溯，不进数据库。

    document = KnowledgeDocument(
        course_uuid=course_uuid,
        kp_id=kp_id,
        title=title.strip(),
        source_type=source_type,
        license=license.strip(),
        filename=filename,
        raw_text=raw_text,
        chunk_count=0,
        created_at=utcnow(),
    )
    session.add(document)
    # 先 flush 拿 id；索引成功时 index_document 内部提交，索引失败则整笔（文档+分块）
    # 随会话关闭回滚，不会留下“文档已入库但没有分块”的半成品。
    session.flush()
    chunk_count = 0
    if auto_index:
        chunk_count = indexing.index_document(session, document)
    else:
        session.commit()
    session.refresh(document)
    return {**document_payload(document), "indexed_chunks": chunk_count}


@router.post("/knowledge/documents", summary="上传知识文本（JSON）")
def create_document(
    payload: DocumentCreate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """以 JSON 直接提交文本资料。"""
    course = get_course_or_404(session, payload.course_uuid)
    ensure_can_edit(user, course)
    return _store_document(
        session,
        course_uuid=course.course_uuid,
        kp_id=payload.kp_id,
        title=payload.title,
        source_type=payload.source_type,
        license=payload.license,
        filename=payload.filename,
        raw_text=payload.raw_text,
        auto_index=payload.auto_index,
    )


def _decode_upload(raw: bytes, filename: str) -> tuple[str, str]:
    """把上传内容解码成纯文本，返回 ``(文本, source_type)``。"""
    lower = (filename or "").lower()
    if lower.endswith(".pdf"):
        try:
            from pypdf import PdfReader
        except ImportError as exc:  # pragma: no cover - requirements 已固定 pypdf
            raise HTTPException(status_code=500, detail="服务端缺少 pypdf，无法解析 PDF") from exc
        try:
            reader = PdfReader(io.BytesIO(raw))
            text = "\n".join((page.extract_text() or "") for page in reader.pages)
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"PDF 解析失败：{exc}") from exc
        return text.strip(), "pdf"
    if lower.endswith(".md"):
        return raw.decode("utf-8", errors="replace").strip(), "md"
    if lower.endswith(".txt"):
        return raw.decode("utf-8", errors="replace").strip(), "txt"
    raise HTTPException(status_code=422, detail="只支持 .txt / .md / .pdf 文件")


@router.post("/knowledge/documents/upload", summary="上传资料文件（txt/md/pdf）")
def upload_document(
    course_uuid: str = Form(...),
    title: str = Form(...),
    license: str = Form(default=""),
    kp_id: Optional[int] = Form(default=None),
    auto_index: bool = Form(default=True),
    file: UploadFile = File(...),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """multipart 上传：txt / md 直读，PDF 用 pypdf 抽取文本。"""
    course = get_course_or_404(session, course_uuid)
    ensure_can_edit(user, course)

    raw = file.file.read()
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="文件超过 20MB 限制")
    if not raw:
        raise HTTPException(status_code=422, detail="上传文件为空")

    text, source_type = _decode_upload(raw, file.filename or "")
    if not text:
        raise HTTPException(status_code=422, detail="未能从文件中提取到文本")

    return _store_document(
        session,
        course_uuid=course.course_uuid,
        kp_id=kp_id,
        title=title,
        source_type=source_type,
        license=license,
        filename=file.filename or "",
        raw_text=text,
        auto_index=auto_index,
    )


@router.delete("/knowledge/documents/{document_id}", summary="删除资料")
def delete_document(
    document_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """删除资料及其全部分块。"""
    document = session.get(KnowledgeDocument, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="资料不存在")
    course = get_course_or_404(session, document.course_uuid)
    ensure_can_edit(user, course)
    removed = indexing.delete_document_chunks(session, document_id)
    session.delete(document)
    session.commit()
    return {"deleted": document_id, "removed_chunks": removed}


__all__ = ["document_payload", "router"]

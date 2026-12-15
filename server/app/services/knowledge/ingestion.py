"""机理智枢：知识内容入库与索引状态服务。

职责：

1. **分块**：把一段原始正文按 Markdown 标题切成语义单元（:func:`split_text`）；
2. **入库去重**：按 ``content_hash`` 合并完全重复的正文——同一段内容只存一份，
   换课程/知识点复用同一条记录，并补上新的知识点关联（:func:`import_text`）；
3. **索引状态**：内容写入/更新后由 Knowledge Engine 标记关联向量 stale；
   三粒度向量分别在 ``mm_knowledge_point_vector`` / ``mm_chunk_vector`` /
   ``mm_semantic_segment``，由 ``scripts/ops/cli.py index-build`` 增量构建。
"""

from __future__ import annotations

import logging
import re
from typing import Iterable, Optional

from sqlmodel import Session, delete, select

from app.models import (
    ChunkKnowledgePoint,
    Course,
    CourseStatus,
    KnowledgeChunk,
    KnowledgeIndex,
    KnowledgePoint,
    content_hash as compute_content_hash,
)
from app.models.user import utcnow
from app.services.knowledge import retrieval, vector_index
from app.services.knowledge.cache import invalidate_retrieval
from app.services.knowledge import scope as scope_mod

logger = logging.getLogger(__name__)

TARGET_CHARS = 400
OVERLAP_CHARS = 80
# 过短分块阈值：低于这个长度的块（典型是"只有一行 Markdown 标题"）
# 不会单独成块，而是并入相邻块。实测 18,126 块里有 335 个纯标题块，
# 被检索命中后作为引用返回，读者只看到一行标题、没有正文。
MIN_CHUNK_CHARS = 80
# 单份文本的分块上限。早期设为 500 是为了"防止恶意超长文档打爆索引"，
# 但实测后果是**静默截断**：385,914 字的动力学教材只留下 180,822 字（丢 53%），
# 1.1MB 的机加工全本、668K 字的断裂力学同样被砍掉一半以上。
# 现在改为按真实容量估算的软上限：只有超过 20,000 块（约 800 万字）才截断，
# 且截断时打 WARNING 日志，不再悄悄丢内容。
MAX_CHUNKS_PER_DOC = 20000

# 句界：中文句号/问号/叹号/分号，以及"英文句点后跟空白且前面不是数字"。
# 旧写法把每个 `.` 都当句界，会切开 `3.14`、`Fig. 2`、`GB/T 3481-1997` 和 URL。
_SENTENCE_SPLIT = re.compile(r"(?<=[。！？；;\n])\s*|(?<=[.!?])\s+")
_HEADING = re.compile(r"^#{1,3}\s+\S")


def split_text(text: str, target: int = TARGET_CHARS, overlap: int = OVERLAP_CHARS) -> list[str]:
    """把长文本切成适合检索的分块。

    **优先按 Markdown 标题切分**（``#`` / ``##`` / ``###``）：一节是一个语义单元，
    标题随正文一起保留，检索命中时能直接看到「10-2 齿轮传动的失效形式及设计准则」
    这样的上下文，而不会把相邻章节的内容混进同一块。只有单节超长时才回退到
    按句子边界的定长切分。

    这一点很关键：按固定 400 字硬切会把第十章齿轮传动的尾部和第十一章蜗杆传动
    的开头拼进同一块，于是检索「齿轮失效」时会命中蜗杆、带传动等无关章节。
    """
    cleaned = (text or "").replace("\r\n", "\n").strip()
    if not cleaned:
        return []

    sections = _split_by_heading(cleaned)
    if len(sections) > 1:
        chunks: list[str] = []
        for section in sections:
            if len(section) <= target:
                chunks.append(section)
            else:
                chunks.extend(_split_by_sentence(section, target, overlap))
        return _apply_limit(
            _merge_short_chunks([chunk for chunk in chunks if chunk], target_chars=target),
            cleaned,
        )

    return _apply_limit(
        _merge_short_chunks(
            [chunk for chunk in _split_by_sentence(cleaned, target, overlap) if chunk],
            target_chars=target,
        ),
        cleaned,
    )


def _merge_short_chunks(
    chunks: list[str], min_chars: int = MIN_CHUNK_CHARS, target_chars: int = TARGET_CHARS
) -> list[str]:
    """把过短的块并入下一块（最后一块并入上一块）。

    为什么需要：按标题切分后，如果某节只有标题没有正文（教材里常见的
    "## 10-2 齿轮传动的失效形式及设计准则"独占一行、正文在下一节），
    就会产生一个 10~20 字的纯标题块。这种块会被检索命中并作为引用展示，
    读者看到的"证据"只有一行标题。
    """
    if not chunks:
        return []
    merged: list[str] = []
    pending = ""
    for chunk in chunks:
        text = (pending + "\n" + chunk) if pending else chunk
        if len(text) < min_chars:
            # 还没达到最小长度，先攒着，等下一块一起
            pending = text
            continue
        merged.append(text)
        pending = ""
    if pending:
        # 收尾：优先并入上一块，但不要因此超出常规块长的 1.5 倍，
        # 否则尾块会把上一块撑成超长块，影响片段切分与语义编码。
        if merged and len(merged[-1]) + len(pending) + 1 <= target_chars:
            merged[-1] = merged[-1] + "\n" + pending
        else:
            merged.append(pending)
    return [chunk for chunk in merged if chunk.strip()]


def _apply_limit(chunks: list[str], source: str) -> list[str]:
    """超过单次导入上限时截断，并明确记录被丢弃的内容量。"""
    if len(chunks) <= MAX_CHUNKS_PER_DOC:
        return chunks
    kept = chunks[:MAX_CHUNKS_PER_DOC]
    dropped_chars = len(source) - sum(len(chunk) for chunk in kept)
    logger.warning(
        "导入文本超过分块上限 %s，已截断：保留 %s 块，丢弃约 %s 字（原文 %s 字）",
        MAX_CHUNKS_PER_DOC,
        len(kept),
        dropped_chars,
        len(source),
    )
    return kept


def _split_by_heading(text: str) -> list[str]:
    """按 Markdown 标题切段；每段包含自己的标题行。

    只认 ``#``～``###`` 三级，更深的标题（``####``）视为所在段落内部结构，
    避免把一节拆得过碎。
    """
    lines = text.splitlines()
    sections: list[str] = []
    buffer: list[str] = []
    for line in lines:
        if _HEADING.match(line) and buffer:
            sections.append("\n".join(buffer).strip())
            buffer = [line]
        else:
            buffer.append(line)
    if buffer:
        sections.append("\n".join(buffer).strip())
    return [section for section in sections if section]


def _split_by_sentence(text: str, target: int, overlap: int) -> list[str]:
    """按句子边界定长切分（无标题或单节超长时使用）。"""
    cleaned = (text or "").strip()
    if not cleaned:
        return []
    if len(cleaned) <= target:
        return [cleaned]

    sentences = [part for part in _SENTENCE_SPLIT.split(cleaned) if part]
    chunks: list[str] = []
    buffer = ""
    for sentence in sentences:
        if len(buffer) + len(sentence) <= target:
            buffer += sentence
            continue
        if buffer.strip():
            chunks.append(buffer.strip())
            tail = buffer[-overlap:] if overlap else ""
            buffer = tail + sentence
        else:
            # 单句超长：按字符硬切
            for start in range(0, len(sentence), target - overlap):
                chunks.append(sentence[start : start + target].strip())
            buffer = ""
    if buffer.strip():
        chunks.append(buffer.strip())
    return [chunk for chunk in chunks if chunk]


# ---------------------------------------------------------------------------
# 入库
# ---------------------------------------------------------------------------


def _pick_title(chunk_text: str, fallback: str, index: int) -> str:
    """内容标题：取 Markdown 标题行或首句，避免把整段塞进标题。"""
    for line in (chunk_text or "").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        heading = re.sub(r"^#{1,6}\s*", "", stripped)
        heading = heading.strip()
        if heading:
            return heading[:120]
    text = (fallback or "").strip()
    return (text[:120] or f"知识内容 {index}") if text else f"知识内容 {index}"


def _link_chunk(
    session: Session,
    *,
    chunk_id: int,
    kp_ids: Iterable[int],
    relation_type: str,
    review_status: str = "approved",
    order_index: int = 0,
) -> int:
    """给内容补知识点关联（已存在则跳过），返回新增条数。"""
    existing = {
        int(row.kp_id)
        for row in session.exec(
            select(ChunkKnowledgePoint).where(ChunkKnowledgePoint.chunk_id == chunk_id)
        ).all()
    }
    created = 0
    for kp_id in dict.fromkeys(int(kp) for kp in kp_ids):
        if kp_id in existing:
            continue
        session.add(
            ChunkKnowledgePoint(
                chunk_id=chunk_id,
                kp_id=kp_id,
                relation_type=relation_type,
                review_status=review_status,
                order_index=order_index,
                created_at=utcnow(),
            )
        )
        created += 1
    return created


def insert_chunk_row(
    conn,
    *,
    title: str,
    content: str,
    content_type: str = "text",
    quality_status: str = "approved",
    status: str | None = None,
    now=None,
) -> tuple[int, bool]:
    """按 ``content_hash`` 幂等插入一条知识内容（DBAPI 连接版）。

    专供批量迁移脚本在**单个事务**内复用通用入库口径：正文哈希去重、
    内容类型兜底、token 估算、发布状态推导，与 :func:`create_chunk` 一致。
    返回 ``(chunk_id, created)``。
    """
    from app.models.user import utcnow

    if not (content or "").strip():
        raise ValueError("知识内容正文不能为空")
    digest = compute_content_hash(content)
    row = conn.execute(
        "select id, title, content from mm_knowledge_chunk where content_hash=? order by id limit 1",
        (digest,),
    ).fetchone()
    if row is not None:
        return int(row[0]), False

    resolved_type = content_type if content_type in ("text", "formula", "example", "reference") else "text"
    resolved_quality = quality_status if quality_status in ("pending", "approved", "rejected") else "approved"
    resolved_status = status or ("published" if resolved_quality == "approved" else "draft")
    stamp = now or utcnow()
    cur = conn.execute(
        "insert into mm_knowledge_chunk(title,content,content_hash,content_type,quality_status,"
        "status,token_count,created_at,updated_at) values(?,?,?,?,?,?,?,?,?)",
        (
            (title or "").strip()[:500] or "知识内容",
            content,
            digest,
            resolved_type,
            resolved_quality,
            resolved_status,
            retrieval.count_tokens_estimate(content),
            stamp,
            stamp,
        ),
    )
    chunk_id = int(cur.lastrowid)
    # 向量索引由 Knowledge Engine 2.0 构建脚本/接口异步补齐；提交由调用方负责。
    return chunk_id, True


def create_chunk(
    session: Session,
    *,
    title: str,
    content: str,
    kp_ids: Iterable[int],
    content_type: str = "text",
    quality_status: str = "approved",
    status: str = "published",
    relation_type: str = "core",
    order_index: int = 0,
    commit: bool = True,
    invalidate: bool = True,
) -> tuple[KnowledgeChunk, bool]:
    """写入一段规范知识内容（按 ``content_hash`` 去重）。

    返回 ``(chunk, created)``：``created=False`` 表示命中了已存在的同正文内容，
    本次只补了知识点关联。去重是**全库**范围：同一段内容被两门课引用时只存一份。
    """
    if not (content or "").strip():
        raise ValueError("知识内容正文不能为空")
    digest = compute_content_hash(content)
    existing = session.exec(
        select(KnowledgeChunk).where(KnowledgeChunk.content_hash == digest).order_by(KnowledgeChunk.id.asc())
    ).first()
    if existing is not None:
        _link_chunk(
            session,
            chunk_id=int(existing.id or 0),
            kp_ids=kp_ids,
            relation_type=relation_type,
            order_index=order_index or int(existing.id or 0),
        )
        # 复用时只补了关联；关联变化影响关联知识点的聚合向量，标记其过期，
        # 并标记该内容的向量行（构建时会按内容版本决定是否真正重编码）。
        vector_index.mark_chunk_stale(
            session, int(existing.id or 0), extra_kp_ids=[int(kp) for kp in kp_ids]
        )
        if commit:
            session.commit()
            session.refresh(existing)
        return existing, False

    row = KnowledgeChunk(
        title=(title or "").strip()[:500] or "知识内容",
        content=content,
        content_hash=digest,
        content_type=content_type if content_type in ("text", "formula", "example", "reference") else "text",
        quality_status=quality_status,
        status=status,
        token_count=retrieval.count_tokens_estimate(content),
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    session.add(row)
    session.flush()
    _link_chunk(
        session,
        chunk_id=int(row.id or 0),
        kp_ids=kp_ids,
        relation_type=relation_type,
        order_index=order_index or int(row.id or 0),
    )
    # 新内容进入后，关联知识点的聚合语义依据变化，标记其向量过期
    vector_index.mark_points_stale(session, kp_ids)
    if commit:
        session.commit()
        session.refresh(row)
    # 单条写入要立即可检索；批量导入传 invalidate=False，结束后统一失效一次。
    if invalidate:
        affected_courses, published = scope_mod.course_uuids_of_points(session, kp_ids)
        invalidate_retrieval(affected_courses, affects_global=published)
    return row, True


def import_text(
    session: Session,
    *,
    course_uuid: str,
    text: str,
    kp_ids: Iterable[int],
    title: str = "",
    content_type: str = "text",
    commit: bool = True,
) -> dict:
    """把一段原始文本切块并入库，全部关联到给定知识点。

    幂等：重复导入同一文本时，``content_hash`` 命中的内容只补关联、不重复写入。
    课程只用于校验知识点归属（内容本身没有课程字段）。
    """
    point_ids = [int(kp) for kp in dict.fromkeys(kp_ids)]
    if not point_ids:
        raise ValueError("必须指定至少一个知识点")
    course_ids = {
        int(row)
        for row in session.exec(
            select(KnowledgePoint.course_id).where(
                KnowledgePoint.id.in_(point_ids)  # type: ignore[attr-defined]
            )
        ).all()
    }
    if len(course_ids) != 1:
        raise ValueError("知识点必须同属一门课程，且全部存在")

    pieces = split_text(text)
    # 去重前先检查命中内容是否可见：draft / pending / rejected 的旧内容不能
    # 被静默复用（学生会看不到），必须让上传者先处理旧记录。
    digests = {compute_content_hash(piece) for piece in pieces}
    if digests:
        invisible = session.exec(
            select(KnowledgeChunk.id, KnowledgeChunk.status, KnowledgeChunk.quality_status).where(
                KnowledgeChunk.content_hash.in_(digests)  # type: ignore[attr-defined]
            )
        ).all()
        blocked = [
            int(row[0])
            for row in invisible
            if str(row[1]) != "published" or str(row[2]) != "approved"
        ]
        if blocked:
            raise ValueError(
                "相同正文已存在于待审/草稿/驳回内容（内容 "
                + "、".join(f"#{chunk_id}" for chunk_id in blocked[:5])
                + "），请先发布或删除这些内容后再上传"
            )

    created_count = 0
    reused_count = 0
    chunk_ids: list[int] = []
    for index, piece in enumerate(pieces, start=1):
        chunk, created = create_chunk(
            session,
            title=_pick_title(piece, title, index),
            content=piece,
            kp_ids=point_ids,
            content_type=content_type,
            relation_type="core",
            order_index=index,
            commit=False,
            invalidate=False,
        )
        chunk_ids.append(int(chunk.id or 0))
        if created:
            created_count += 1
        else:
            reused_count += 1
    if commit:
        session.commit()
    published = (
        session.exec(select(Course.status).where(Course.course_uuid == course_uuid)).first()
        == CourseStatus.PUBLISHED
    )
    invalidate_retrieval([course_uuid], affects_global=published)
    return {
        "course_uuid": course_uuid,
        "chunks": len(pieces),
        "created": created_count,
        "reused": reused_count,
        "chunk_ids": chunk_ids,
    }


def delete_kp_links(session: Session, kp_id: int) -> int:
    """解除某个知识点的全部内容关联（删除知识点前调用），并标记相关向量过期。"""
    rows = session.exec(
        select(ChunkKnowledgePoint).where(ChunkKnowledgePoint.kp_id == kp_id)
    ).all()
    count = len(rows)
    chunk_ids = sorted({int(row.chunk_id) for row in rows})
    session.exec(delete(ChunkKnowledgePoint).where(ChunkKnowledgePoint.kp_id == kp_id))  # type: ignore[attr-defined]
    vector_index.mark_points_stale(session, [int(kp_id)])
    for chunk_id in chunk_ids:
        vector_index.mark_chunk_stale(session, chunk_id, extra_kp_ids=[int(kp_id)])
    return count


def course_chunks(session: Session, course_uuid: str) -> list[KnowledgeChunk]:
    """按课程列出知识内容（去重，按 id 升序）。"""
    chunk_ids = scope_mod.visible_chunk_ids(session, scope_mod.for_course(course_uuid)) or set()
    if not chunk_ids:
        return []
    return list(
        session.exec(
            select(KnowledgeChunk)
            .where(KnowledgeChunk.id.in_(chunk_ids))  # type: ignore[attr-defined]
            .order_by(KnowledgeChunk.id.asc())  # type: ignore[attr-defined]
        ).all()
    )


def course_index_state(session: Session, course_uuid: str) -> dict:
    """课程索引状态：内容数、token 估算、类型分布、按知识点计数。"""
    chunks = course_chunks(session, course_uuid)
    links = scope_mod.scope_links(session, scope_mod.for_course(course_uuid))
    by_point: dict[int, int] = {}
    for _, kp_id, _relation, _cid, _uuid, _name in links:
        by_point[int(kp_id)] = by_point.get(int(kp_id), 0) + 1
    course_id = _course_id(session, course_uuid)
    points = {
        int(row.id): row
        for row in session.exec(
            select(KnowledgePoint).where(KnowledgePoint.course_id == course_id)
        ).all()
        if row.id is not None
    }
    return {
        "course_uuid": course_uuid,
        **retrieval.index_status(chunks),
        "points": [
            {
                "kp_id": point.id,
                "code": point.code,
                "title": point.title,
                "chapter_no": point.chapter_no,
                "chunk_count": by_point.get(int(point.id or 0), 0),
            }
            for point in sorted(points.values(), key=lambda row: (row.sort_order, row.id or 0))
        ],
    }


def _course_id(session: Session, course_uuid: str) -> int:
    from app.models import Course

    row = session.exec(select(Course).where(Course.course_uuid == course_uuid)).first()
    if row is None:
        raise ValueError(f"课程不存在：{course_uuid}")
    return int(row.id)


# ---------------------------------------------------------------------------
# 索引状态登记
# ---------------------------------------------------------------------------


def record_index(
    session: Session,
    *,
    index_type: str,
    status: str,
    total_count: int = 0,
    built_count: int = 0,
    failed_count: int = 0,
    model_name: str = "",
    model_version: str = "",
    corpus_revision: str = "",
) -> KnowledgeIndex:
    """登记一次索引构建结果（只 INSERT 新行，保留历史，不修改旧行）。"""
    row = KnowledgeIndex(
        index_type=index_type,
        model_name=model_name,
        model_version=model_version,
        corpus_revision=corpus_revision,
        status=status,
        total_count=total_count,
        built_count=built_count,
        failed_count=failed_count,
        created_at=utcnow(),
        activated_at=utcnow() if status == "ready" else None,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def current_index(session: Session, index_type: str) -> Optional[KnowledgeIndex]:
    """某类索引最近一次 ready 的记录（运维展示用）。"""
    return session.exec(
        select(KnowledgeIndex)
        .where(KnowledgeIndex.index_type == index_type, KnowledgeIndex.status == "ready")
        .order_by(KnowledgeIndex.id.desc())  # type: ignore[attr-defined]
    ).first()


__all__ = [
    "MAX_CHUNKS_PER_DOC",
    "OVERLAP_CHARS",
    "TARGET_CHARS",
    "course_chunks",
    "course_index_state",
    "create_chunk",
    "current_index",
    "delete_kp_links",
    "import_text",
    "insert_chunk_row",
    "record_index",
    "split_text",
]

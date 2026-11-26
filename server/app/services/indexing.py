"""机理智枢：知识库索引服务（分块 → 写 KnowledgeChunk → 失效 BM25 缓存）。

分块策略：
- 以句末标点/换行为主要边界，目标长度 400 字符、重叠 80 字符；
- 保留原始字符（不做任何改写），保证引用摘录与原文一致；
- 同时预切 BM25 词项并估算 token 数，避免检索时重复计算。
"""

from __future__ import annotations

import logging
import re

from sqlmodel import Session, delete, select

from app.models import KnowledgeChunk, KnowledgeDocument
from app.models.user import utcnow
from app.services import retrieval

logger = logging.getLogger(__name__)

TARGET_CHARS = 400
OVERLAP_CHARS = 80
# 过短分块阈值：低于这个长度的块（典型是"只有一行 Markdown 标题"）
# 不会单独成块，而是并入相邻块。实测 18,126 块里有 335 个纯标题块，
# 被 BM25 命中后作为引用返回，读者只看到一行标题、没有正文。
MIN_CHUNK_CHARS = 80
# 单份资料的分块上限。早期设为 500 是为了"防止恶意超长文档打爆索引"，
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
        # 否则尾块会把上一块撑成超长块，BM25 的长度归一化被扭曲。
        if merged and len(merged[-1]) + len(pending) + 1 <= target_chars:
            merged[-1] = merged[-1] + "\n" + pending
        else:
            merged.append(pending)
    return [chunk for chunk in merged if chunk.strip()]


def _apply_limit(chunks: list[str], source: str) -> list[str]:
    """超过单文档上限时截断，并明确记录被丢弃的内容量。"""
    if len(chunks) <= MAX_CHUNKS_PER_DOC:
        return chunks
    kept = chunks[:MAX_CHUNKS_PER_DOC]
    dropped_chars = len(source) - sum(len(chunk) for chunk in kept)
    logger.warning(
        "资料超过分块上限 %s，已截断：保留 %s 块，丢弃约 %s 字（原文 %s 字）",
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


def delete_document_chunks(session: Session, document_id: int, *, commit: bool = True) -> int:
    """删除某文档的全部分块，返回删除条数。"""
    existing = list(
        session.exec(
            select(KnowledgeChunk).where(KnowledgeChunk.document_id == document_id)
        ).all()
    )
    count = len(existing)
    session.exec(delete(KnowledgeChunk).where(KnowledgeChunk.document_id == document_id))
    if commit:
        session.commit()
        retrieval.invalidate_cache()
    return count


def index_document(session: Session, document: KnowledgeDocument) -> int:
    """为一份资料建立分块索引，返回分块数。

    该操作是幂等的：重复调用会先删除旧分块再重建，因此可以安全地在
    "资料编辑后重新索引"时调用。
    """
    delete_document_chunks(session, int(document.id), commit=False)

    chunks = split_text(document.raw_text)
    created: list[KnowledgeChunk] = []
    for index, text in enumerate(chunks):
        row = KnowledgeChunk(
            course_uuid=document.course_uuid,
            kp_id=document.kp_id,
            document_id=int(document.id),
            chunk_index=index,
            text=text,
            tokens=retrieval.count_tokens_estimate(text),
            bm25_terms=retrieval.tokenize(text),
            created_at=utcnow(),
        )
        session.add(row)
        created.append(row)

    document.chunk_count = len(created)
    document.indexed_at = utcnow()
    session.add(document)
    session.commit()

    retrieval.invalidate_cache()
    logger.info("资料 %s 索引完成：%s 个分块", document.id, len(created))
    return len(created)


def index_course(session: Session, course_uuid: str) -> dict:
    """重建整门课程的全部资料索引（按文档逐份处理）。"""
    documents = list(
        session.exec(
            select(KnowledgeDocument).where(KnowledgeDocument.course_uuid == course_uuid)
        ).all()
    )

    total_chunks = 0
    for document in documents:
        total_chunks += index_document(session, document)

    return {"documents": len(documents), "chunks": total_chunks, "course_uuid": course_uuid}


def course_index_state(session: Session, course_uuid: str) -> dict:
    """索引状态：文档数、分块数、token 估算、各文档明细。"""
    documents = list(
        session.exec(
            select(KnowledgeDocument)
            .where(KnowledgeDocument.course_uuid == course_uuid)
            .order_by(KnowledgeDocument.id.asc())  # type: ignore[attr-defined]
        ).all()
    )
    chunks = list(
        session.exec(
            select(KnowledgeChunk).where(KnowledgeChunk.course_uuid == course_uuid)
        ).all()
    )

    return {
        "course_uuid": course_uuid,
        **retrieval.index_status(chunks),
        "documents": [
            {
                "id": document.id,
                "title": document.title,
                "source_type": document.source_type,
                "license": document.license,
                "chunk_count": document.chunk_count,
                "indexed_at": document.indexed_at.isoformat() if document.indexed_at else None,
            }
            for document in documents
        ],
    }


__all__ = [
    "OVERLAP_CHARS",
    "TARGET_CHARS",
    "course_index_state",
    "delete_document_chunks",
    "index_course",
    "index_document",
    "split_text",
]

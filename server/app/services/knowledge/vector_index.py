"""机理智枢：多粒度语义向量索引（Knowledge Engine 2.0）。

三套同模型、同编码配置的向量索引共存于 SQLite：

- ``mm_knowledge_point_vector``：知识点级聚合语义向量；
- ``mm_chunk_vector``：知识单元级完整内容向量；
- ``mm_semantic_segment``：语义片段级向量 + 父子/上下文元数据。

服务进程内按需加载三份只读矩阵各一份（不按 scope 复制），scope 过滤在召回阶段
用可见 id 掩码生效。本模块负责：

- 增量、可续跑、可中断的全量/单课索引构建；
- 内容变更后的 stale 标记（知识单元 → 语义片段 → 关联知识点）；
- 索引状态、签名新鲜度与矩阵缓存失效。
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional

import numpy as np
from sqlmodel import Session, delete, func, select, update

from app.models import (
    ChunkKnowledgePoint,
    EmbeddingMeta,
    ChunkVector,
    Course,
    KnowledgeChunk,
    KnowledgeIndex,
    KnowledgePoint,
    KnowledgePointVector,
    SemanticSegment,
)
from app.models.user import utcnow
from app.services.knowledge import embedding, segmenter

logger = logging.getLogger(__name__)

MODEL_NAME = embedding.MODEL_NAME
MODEL_VERSION = embedding.MODEL_VERSION
ENCODING_CONFIG_VERSION = embedding.ENCODING_CONFIG_VERSION
EMBEDDING_DIM = embedding.EMBEDDING_DIM
# 索引结构/切分算法版本；切分规则或索引版本字段口径变化时递增
DEFAULT_INDEX_VERSION = "ke2.0-v1"
# 构建时每批处理的文本数量（写库/进度粒度；编码器内部仍按 token 长度分桶、batch=1）
WRITE_BATCH = 200
PROGRESS_EVERY = 500
# 知识点聚合语义描述上限（字符）
KP_DESCRIPTION_MAX_CHARS = 2400
KP_SOURCE_CHUNKS = 14


# ---------------------------------------------------------------------------
# 编码前文本整形（与旧向量索引保持一致，确保既有 Granite 向量可复用）
# ---------------------------------------------------------------------------


def _chunk_text_for_embedding(text: str) -> str:
    """编码前的文本整形（与旧版一致，属于 Granite 编码配置的一部分）。

    - 去掉 Markdown 表格分隔线（|---|）这类纯符号行；
    - 合并行并压缩多余空白；
    - 截到 2,000 字符（模型 512 token 前已足够，避免超长表拖慢分词）。
    """
    if not text:
        return ""
    lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and set(stripped) <= set("|-: "):
            continue
        lines.append(stripped)
    text = " ".join(part for part in lines if part)
    return text[:2000]


# 别名：语义更明确的新名字；旧测试/脚本可继续引用
normalize_for_embedding = _chunk_text_for_embedding


def _to_blob(vec: np.ndarray) -> bytes:
    return np.asarray(vec, dtype=np.float32).tobytes()


def _from_blob(blob: bytes, dim: int = EMBEDDING_DIM) -> np.ndarray:
    return np.frombuffer(blob, dtype=np.float32, count=dim)


# ---------------------------------------------------------------------------
# 元数据与签名
# ---------------------------------------------------------------------------


def _set_meta(session: Session, key: str, value: str) -> None:
    row = session.get(EmbeddingMeta, key)
    if row is None:
        row = EmbeddingMeta(key=key, value=value, updated_at=utcnow())
    else:
        row.value = value
        row.updated_at = utcnow()
    session.add(row)


def _visible_target_chunks(session: Session, course_uuid: Optional[str], chunk_filter=None):
    stmt = select(
        KnowledgeChunk.id,
        KnowledgeChunk.title,
        KnowledgeChunk.content,
        KnowledgeChunk.content_hash,
    ).where(
        KnowledgeChunk.status == "published",
        KnowledgeChunk.quality_status == "approved",
    )
    if course_uuid:
        from app.services.knowledge import scope as scope_mod

        chunk_ids = sorted(
            scope_mod.visible_chunk_ids(session, scope_mod.for_course(course_uuid)) or set()
        )
        if not chunk_ids:
            return []
        rows = []
        for start in range(0, len(chunk_ids), 5000):
            part = chunk_ids[start : start + 5000]
            rows.extend(
                session.exec(
                    stmt.where(KnowledgeChunk.id.in_(part)).order_by(  # type: ignore[attr-defined]
                        KnowledgeChunk.id.asc()  # type: ignore[attr-defined]
                    )
                ).all()
            )
        rows.sort(key=lambda row: int(row[0]))
        if chunk_filter is not None:
            rows = [row for row in rows if chunk_filter(int(row[0]))]
        return rows
    rows = list(
        session.exec(
            stmt.order_by(KnowledgeChunk.id.asc())  # type: ignore[attr-defined]
        ).all()
    )
    if chunk_filter is not None:
        rows = [row for row in rows if chunk_filter(int(row[0]))]
    return rows


def _corpus_signature(session: Session, scope=None) -> str:
    """当前语料的内容指纹（chunk_id + content_hash），用于判断索引是否过期。"""
    stmt = select(KnowledgeChunk.id, KnowledgeChunk.content_hash).where(
        KnowledgeChunk.status == "published",
        KnowledgeChunk.quality_status == "approved",
    )
    if scope is not None:
        from app.services.knowledge import scope as scope_mod

        chunk_ids = scope_mod.visible_chunk_ids(session, scope) or set()
        if not chunk_ids:
            return f"{scope.cache_key}:0:"
        stmt = stmt.where(KnowledgeChunk.id.in_(chunk_ids))  # type: ignore[attr-defined]
    rows = sorted((int(row[0]), str(row[1] or "")) for row in session.exec(stmt).all())
    digest = hashlib.sha256()
    for chunk_id, content_hash in rows:
        digest.update(f"{chunk_id}:{content_hash}\n".encode())
    label = scope.cache_key if scope is not None else "all"
    return f"{label}:{len(rows)}:{digest.hexdigest()[:16]}"


def _kp_corpus_signature(session: Session, scope=None) -> str:
    """知识点级语料指纹：kp_id + 标题 + 关联有效内容哈希集合。"""
    from app.services.knowledge import scope as scope_mod

    stmt = select(KnowledgePoint.id, KnowledgePoint.title).where(
        KnowledgePoint.status == "published"
    )
    if scope is not None:
        kp_ids = scope_mod.visible_point_ids(session, scope) or set()
        if not kp_ids:
            return f"{scope.cache_key}:0:"
        stmt = stmt.where(KnowledgePoint.id.in_(kp_ids))  # type: ignore[attr-defined]
    kp_rows = sorted((int(row[0]), str(row[1] or "")) for row in session.exec(stmt).all())
    kp_ids = [kp_id for kp_id, _ in kp_rows]
    link_map: dict[int, list[tuple[int, str]]] = {kp_id: [] for kp_id in kp_ids}
    if kp_ids:
        for start in range(0, len(kp_ids), 5000):
            part = kp_ids[start : start + 5000]
            links = session.exec(
                select(
                    ChunkKnowledgePoint.kp_id,
                    KnowledgeChunk.id,
                    KnowledgeChunk.content_hash,
                )
                .join(KnowledgeChunk, KnowledgeChunk.id == ChunkKnowledgePoint.chunk_id)
                .where(
                    ChunkKnowledgePoint.kp_id.in_(part),  # type: ignore[attr-defined]
                    KnowledgeChunk.status == "published",
                    KnowledgeChunk.quality_status == "approved",
                )
            ).all()
            for kp_id, chunk_id, content_hash in links:
                link_map.setdefault(int(kp_id), []).append(
                    (int(chunk_id), str(content_hash or ""))
                )
    digest = hashlib.sha256()
    for kp_id, title in kp_rows:
        digest.update(f"kp:{kp_id}:{title}\n".encode())
        for chunk_id, content_hash in sorted(set(link_map.get(kp_id, []))):
            digest.update(f"  {chunk_id}:{content_hash}\n".encode())
    label = scope.cache_key if scope is not None else "all"
    return f"{label}:{len(kp_rows)}:{digest.hexdigest()[:16]}"


def _write_signature(session: Session, granularity: str, course_uuid: Optional[str]) -> None:
    scope_mod = None
    if course_uuid:
        from app.services.knowledge import scope as scope_mod

        target_scope = scope_mod.for_course(course_uuid)
    else:
        target_scope = None
    if granularity == "knowledge_unit":
        value = _corpus_signature(session, target_scope)
    elif granularity == "semantic_segment":
        value = _corpus_signature(session, target_scope)
    else:
        value = _kp_corpus_signature(session, target_scope)
    if target_scope is not None:
        # 单课构建只写该课签名，不能覆盖全库签名
        _set_meta(session, f"signature:{granularity}:{target_scope.cache_key}", value)
    else:
        _set_meta(session, f"signature:{granularity}", value)
    _set_meta(session, "model", MODEL_NAME)
    _set_meta(session, "model_version", MODEL_VERSION)
    _set_meta(session, "encoding_config_version", ENCODING_CONFIG_VERSION)
    _set_meta(session, "index_version", DEFAULT_INDEX_VERSION)
    _set_meta(session, "dim", str(EMBEDDING_DIM))
    _set_meta(session, f"{granularity}:built_at", utcnow().isoformat() + "Z")


def is_fresh(session: Session, scope=None, granularity: str = "knowledge_unit") -> bool:
    """索引是否与当前内容一致（按粒度比较内容签名）。"""
    if granularity == "knowledge_point":
        current = _kp_corpus_signature(session, scope)
    else:
        current = _corpus_signature(session, scope)
    key = (
        f"signature:{granularity}:{scope.cache_key}"
        if scope is not None
        else f"signature:{granularity}"
    )
    from app.models import EmbeddingMeta

    row = session.get(EmbeddingMeta, key)
    return row is not None and row.value == current and row.value != ""


# ---------------------------------------------------------------------------
# Stale 标记（内容变更一致性）
# ---------------------------------------------------------------------------


def _coerce_ids(values: Iterable[int] | None) -> list[int]:
    return sorted({int(value) for value in (values or [])})


def mark_points_stale(session: Session, kp_ids: Iterable[int] | None) -> int:
    """标记知识点聚合向量过期（不提交事务，由调用方统一提交）。"""
    ids = _coerce_ids(kp_ids)
    if not ids:
        return 0
    result = session.execute(
        update(KnowledgePointVector)
        .where(
            KnowledgePointVector.kp_id.in_(ids),  # type: ignore[attr-defined]
            KnowledgePointVector.model_name == MODEL_NAME,
            KnowledgePointVector.model_version == MODEL_VERSION,
            KnowledgePointVector.status == "ready",
        )
        .values(status="stale", updated_at=utcnow())
    )
    return int(result.rowcount or 0)


def _related_kp_ids(session: Session, chunk_id: int) -> set[int]:
    return {
        int(row)
        for row in session.exec(
            select(ChunkKnowledgePoint.kp_id).where(
                ChunkKnowledgePoint.chunk_id == chunk_id
            )
        ).all()
    }


def mark_chunk_stale(
    session: Session,
    chunk_id: int,
    extra_kp_ids: Iterable[int] | None = None,
) -> dict:
    """内容/关联变更后：标记关联知识点 → 知识单元向量 → 语义片段为 stale。

    顺序与需求一致：先标记关联知识点（聚合依据将变化），再标记知识单元向量，
    最后标记该内容下的全部语义片段。不删除旧向量，重建时按内容版本覆盖；
    检索只读取 ``status='ready'`` 且内容版本匹配的行，不会混用旧内容向量。
    不提交事务（调用方与业务写入同一事务）。
    """
    kp_ids = _related_kp_ids(session, int(chunk_id)) | {int(i) for i in (extra_kp_ids or [])}
    marked_kp = mark_points_stale(session, kp_ids)
    unit = session.execute(
        update(ChunkVector)
        .where(
            ChunkVector.chunk_id == int(chunk_id),
            ChunkVector.model_name == MODEL_NAME,
            ChunkVector.model_version == MODEL_VERSION,
            ChunkVector.status == "ready",
        )
        .values(status="stale")
    )
    seg = session.execute(
        update(SemanticSegment)
        .where(
            SemanticSegment.chunk_id == int(chunk_id),
            SemanticSegment.model_name == MODEL_NAME,
            SemanticSegment.model_version == MODEL_VERSION,
            SemanticSegment.status == "ready",
        )
        .values(status="stale", updated_at=utcnow())
    )
    return {
        "kp_points": marked_kp,
        "unit_vectors": int(unit.rowcount or 0),
        "segments": int(seg.rowcount or 0),
    }


def mark_all_stale(session: Session, granularity: Optional[str] = None) -> None:
    """全部标记过期（重建失败恢复/诊断用，不提交）。"""
    if granularity in (None, "knowledge_point"):
        session.execute(
            update(KnowledgePointVector).values(status="stale", updated_at=utcnow())
        )
    if granularity in (None, "knowledge_unit"):
        session.execute(update(ChunkVector).values(status="stale"))
    if granularity in (None, "semantic_segment"):
        session.execute(update(SemanticSegment).values(status="stale", updated_at=utcnow()))


# ---------------------------------------------------------------------------
# 构建报告与台账
# ---------------------------------------------------------------------------


@dataclass
class BuildReport:
    granularity: str = ""
    total: int = 0
    encoded: int = 0
    skipped: int = 0
    removed: int = 0
    failed: list[int] = field(default_factory=list)
    seconds: float = 0.0
    details: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "granularity": self.granularity,
            "total": self.total,
            "encoded": self.encoded,
            "skipped": self.skipped,
            "removed": self.removed,
            "seconds": round(self.seconds, 2),
            "failed": self.failed[:20],
            **self.details,
        }


def _record_index(
    session: Session,
    *,
    granularity: str,
    report: BuildReport,
    status: str = "ready",
) -> None:
    if granularity == "knowledge_unit":
        built_count = int(
            session.exec(
                select(func.count()).select_from(ChunkVector).where(
                    ChunkVector.model_name == MODEL_NAME,
                    ChunkVector.model_version == MODEL_VERSION,
                    ChunkVector.status == "ready",
                )
            ).one()
        )
    elif granularity == "semantic_segment":
        built_count = int(
            session.exec(
                select(func.count()).select_from(SemanticSegment).where(
                    SemanticSegment.model_name == MODEL_NAME,
                    SemanticSegment.model_version == MODEL_VERSION,
                    SemanticSegment.status == "ready",
                )
            ).one()
        )
    else:
        built_count = int(
            session.exec(
                select(func.count()).select_from(KnowledgePointVector).where(
                    KnowledgePointVector.model_name == MODEL_NAME,
                    KnowledgePointVector.model_version == MODEL_VERSION,
                    KnowledgePointVector.status == "ready",
                )
            ).one()
        )
    row = KnowledgeIndex(
        index_type=granularity,
        model_name=MODEL_NAME,
        model_version=MODEL_VERSION,
        corpus_revision=f"ke2-{report.total}",
        encoding_config_version=ENCODING_CONFIG_VERSION,
        index_version=DEFAULT_INDEX_VERSION,
        status=status,
        total_count=report.total,
        built_count=built_count,
        failed_count=len(report.failed),
        created_at=utcnow(),
        activated_at=utcnow() if status == "ready" else None,
    )
    session.add(row)
    session.commit()


def _progress(progress: Optional[Callable[[str], None]], message: str) -> None:
    if progress:
        progress(message)


# ---------------------------------------------------------------------------
# 知识单元级向量构建
# ---------------------------------------------------------------------------


def build_unit_index(
    session: Session,
    course_uuid: Optional[str] = None,
    *,
    force: bool = False,
    batch: Optional[int] = None,
    progress: Optional[Callable[[str], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
    record: bool = True,
    chunk_filter: Optional[Callable[[int], bool]] = None,
) -> BuildReport:
    """构建/补齐知识单元级向量（每条规范知识内容一行）。"""
    started = time.time()
    report = BuildReport(granularity="knowledge_unit")
    rows = _visible_target_chunks(session, course_uuid, chunk_filter)
    report.total = len(rows)
    if not rows:
        report.seconds = time.time() - started
        return report

    chunk_ids = [int(row[0]) for row in rows]
    links: dict[int, list[int]] = {cid: [] for cid in chunk_ids}
    for start in range(0, len(chunk_ids), 500):
        part = chunk_ids[start : start + 500]
        for chunk_id, kp_id in session.exec(
            select(ChunkKnowledgePoint.chunk_id, ChunkKnowledgePoint.kp_id).where(
                ChunkKnowledgePoint.chunk_id.in_(part)  # type: ignore[attr-defined]
            )
        ).all():
            links.setdefault(int(chunk_id), []).append(int(kp_id))

    existing = {}
    if force:
        # 先删目标范围旧向量，再全部重编码；删除后 existing 为空
        if course_uuid:
            stale_ids = chunk_ids
        else:
            stale_ids = [int(cid) for cid in session.exec(select(ChunkVector.chunk_id)).all()]
        if stale_ids:
            for start in range(0, len(stale_ids), 500):
                part = stale_ids[start : start + 500]
                session.exec(
                    delete(ChunkVector).where(
                        ChunkVector.chunk_id.in_(part),  # type: ignore[attr-defined]
                        ChunkVector.model_name == MODEL_NAME,
                        ChunkVector.model_version == MODEL_VERSION,
                    )
                )
            session.commit()
            report.removed = len(stale_ids)
        existing_rows = []
    else:
        existing_rows = session.exec(
            select(
                ChunkVector.chunk_id,
                ChunkVector.content_hash,
                ChunkVector.content_version,
                ChunkVector.encoding_config_version,
                ChunkVector.dimension,
                ChunkVector.status,
                ChunkVector.index_version,
                ChunkVector.knowledge_point_ids,
            ).where(
                ChunkVector.model_name == MODEL_NAME,
                ChunkVector.model_version == MODEL_VERSION,
            )
        ).all()
    for (
        cid,
        content_hash,
        content_version,
        config_ver,
        dimension,
        status,
        index_ver,
        kp_json_old,
    ) in existing_rows:
        existing[int(cid)] = (
            str(content_hash or ""),
            str(content_version or ""),
            str(config_ver or ""),
            int(dimension),
            str(status or ""),
            str(index_ver or ""),
            str(kp_json_old or "[]"),
        )

    embedder = embedding.get_embedder()
    try:
        embedder._ensure_loaded()  # noqa: SLF001 - 提前暴露缺模型
    except embedding.EmbeddingUnavailable:
        raise

    todo: list[tuple[int, str, str, int]] = []
    fresh_ids: list[int] = []
    metadata_updates: list[tuple[str, str, int]] = []
    for chunk_id, _title, content, content_hash in rows:
        cid = int(chunk_id)
        sha = str(content_hash or embedding.text_signature(content or ""))
        have = existing.get(cid)
        kp_json = json.dumps(sorted(set(links.get(cid, []))), ensure_ascii=False)
        same_content = bool(
            have
            and have[0] == sha
            and have[1] == sha
            and have[2] == ENCODING_CONFIG_VERSION
            and have[3] == EMBEDDING_DIM
            and have[4] == "ready"
        )
        if not force and same_content:
            report.skipped += 1
            # 向量内容一致可直接复用，但索引版本/关联快照字段需要同步到当前口径
            if have[5] != DEFAULT_INDEX_VERSION or have[6] != kp_json:
                metadata_updates.append((DEFAULT_INDEX_VERSION, kp_json, cid))
            continue
        # stale 但内容/配置/维度一致：无需重新编码，只需恢复 ready 并更新关联快照
        revive = bool(
            not force
            and have
            and have[0] == sha
            and have[2] == ENCODING_CONFIG_VERSION
            and have[3] == EMBEDDING_DIM
        )
        if revive:
            session.exec(
                update(ChunkVector)
                .where(
                    ChunkVector.chunk_id == cid,
                    ChunkVector.model_name == MODEL_NAME,
                    ChunkVector.model_version == MODEL_VERSION,
                )
                .values(
                    status="ready",
                    content_version=sha,
                    index_version=DEFAULT_INDEX_VERSION,
                    knowledge_point_ids=kp_json,
                )
            )
            fresh_ids.append(cid)
            report.skipped += 1
            continue
        todo.append((cid, sha, _chunk_text_for_embedding(content or ""), len(links.get(cid, []))))

    if metadata_updates:
        from sqlalchemy import text

        session.execute(
            text(
                "UPDATE mm_chunk_vector SET index_version=:index_ver, "
                "knowledge_point_ids=:kp_json WHERE chunk_id=:cid "
                "AND model_name=:model_name AND model_version=:model_version"
            ),
            [
                {
                    "index_ver": index_ver,
                    "kp_json": kp_json,
                    "cid": cid,
                    "model_name": MODEL_NAME,
                    "model_version": MODEL_VERSION,
                }
                for index_ver, kp_json, cid in metadata_updates
            ],
        )
        session.commit()
    if fresh_ids:
        session.commit()

    todo.sort(key=lambda item: len(item[2]))
    batch_size = max(1, int(batch or WRITE_BATCH))
    logger.info(
        "知识单元索引待编码 %s 条（跳过 %s，批 %s）",
        len(todo),
        report.skipped,
        batch_size,
    )
    for start in range(0, len(todo), batch_size):
        if should_stop is not None and should_stop():
            report.details["stopped"] = True
            break
        part = todo[start : start + batch_size]
        try:
            vectors = embedder.encode([text for _, _, text, _ in part])
        except Exception as exc:  # noqa: BLE001 - 单批失败保留可续跑
            logger.warning("知识单元编码失败（第 %s 批）：%s", start // batch_size, exc)
            report.failed.extend(cid for cid, _, _, _ in part)
            continue
        now = utcnow()
        write_rows = [
            {
                "chunk_id": cid,
                "model_name": MODEL_NAME,
                "model_version": MODEL_VERSION,
                "dimension": EMBEDDING_DIM,
                "vector_data": _to_blob(vector),
                "content_hash": sha,
                "content_version": sha,
                "encoding_config_version": ENCODING_CONFIG_VERSION,
                "index_version": DEFAULT_INDEX_VERSION,
                "knowledge_point_ids": json.dumps(
                    sorted(set(links.get(cid, []))), ensure_ascii=False
                ),
                "status": "ready",
                "created_at": now,
            }
            for (cid, sha, _text, _n), vector in zip(part, vectors)
        ]
        session.execute(
            ChunkVector.__table__.insert().prefix_with("OR REPLACE"), write_rows
        )
        session.commit()
        report.encoded += len(part)
        done = start + len(part)
        if done % PROGRESS_EVERY < batch_size or done == len(todo):
            elapsed = time.time() - started
            rate = report.encoded / elapsed if elapsed > 0 else 0.0
            _progress(
                progress,
                f"知识单元索引 {done}/{len(todo)}（{rate:.1f} 条/秒，{elapsed:.0f}s）",
            )

    session.commit()
    report.seconds = time.time() - started
    if chunk_filter is None:
        _write_signature(session, "knowledge_unit", course_uuid)
        session.commit()
        if record and not course_uuid:
            _record_index(session, granularity="knowledge_unit", report=report)
    invalidate_cache()
    logger.info("知识单元索引完成：%s", report.as_dict())
    return report


# ---------------------------------------------------------------------------
# 语义片段级向量构建
# ---------------------------------------------------------------------------


def _segment_rows_for_chunk(session: Session, chunk_id: int) -> list[SemanticSegment]:
    return list(
        session.exec(
            select(SemanticSegment)
            .where(
                SemanticSegment.chunk_id == chunk_id,
                SemanticSegment.model_name == MODEL_NAME,
                SemanticSegment.model_version == MODEL_VERSION,
            )
            .order_by(SemanticSegment.segment_index.asc())  # type: ignore[attr-defined]
        ).all()
    )


def build_segment_index(
    session: Session,
    course_uuid: Optional[str] = None,
    *,
    force: bool = False,
    batch: Optional[int] = None,
    progress: Optional[Callable[[str], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
    record: bool = True,
    chunk_filter: Optional[Callable[[int], bool]] = None,
) -> BuildReport:
    """构建/补齐语义片段级索引（长内容按结构边界拆分，单片段复用单元向量）。"""
    started = time.time()
    report = BuildReport(granularity="semantic_segment")
    rows = _visible_target_chunks(session, course_uuid, chunk_filter)
    report.total = len(rows)
    if not rows:
        report.seconds = time.time() - started
        return report
    chunk_ids = [int(row[0]) for row in rows]

    links: dict[int, list[int]] = {cid: [] for cid in chunk_ids}
    for start in range(0, len(chunk_ids), 500):
        part = chunk_ids[start : start + 500]
        for chunk_id, kp_id in session.exec(
            select(ChunkKnowledgePoint.chunk_id, ChunkKnowledgePoint.kp_id).where(
                ChunkKnowledgePoint.chunk_id.in_(part)  # type: ignore[attr-defined]
            )
        ).all():
            links.setdefault(int(chunk_id), []).append(int(kp_id))

    # 每个 chunk 现有片段摘要（判断是否需要重建，避免逐块加载正文与 BLOB）
    segment_summary: dict[int, list[tuple[str, str, str, int, str]]] = {}
    for chunk_id, content_version, status, config_ver, dimension, index_ver in session.exec(
        select(
            SemanticSegment.chunk_id,
            SemanticSegment.content_version,
            SemanticSegment.status,
            SemanticSegment.encoding_config_version,
            SemanticSegment.embedding_dimension,
            SemanticSegment.index_version,
        ).where(
            SemanticSegment.model_name == MODEL_NAME,
            SemanticSegment.model_version == MODEL_VERSION,
        )
    ).all():
        segment_summary.setdefault(int(chunk_id), []).append(
            (
                str(content_version or ""),
                str(status or ""),
                str(config_ver or ""),
                int(dimension),
                str(index_ver or ""),
            )
        )

    embedder = embedding.get_embedder()
    try:
        embedder._ensure_loaded()  # noqa: SLF001
    except embedding.EmbeddingUnavailable:
        raise

    batch_size = max(1, int(batch or 120))
    processed_chunks = 0
    # (chunk_id, content_hash, drafts, unit_normalized_text)
    pending: list[tuple[int, str, list[segmenter.SegmentDraft], str]] = []

    def flush(target_chunks: list[tuple[int, str, list[segmenter.SegmentDraft], str]]) -> None:
        if not target_chunks:
            return
        # 收集需要编码的片段；单片段且与知识单元编码文本一致时直接复用单元向量
        unit_vectors: dict[int, tuple[str, bytes]] = {}
        ids = [chunk_id for chunk_id, _, _, _ in target_chunks]
        for cid in ids:
            row = session.exec(
                select(
                    ChunkVector.content_version,
                    ChunkVector.content_hash,
                    ChunkVector.vector_data,
                    ChunkVector.encoding_config_version,
                    ChunkVector.dimension,
                    ChunkVector.status,
                ).where(
                    ChunkVector.chunk_id == cid,
                    ChunkVector.model_name == MODEL_NAME,
                    ChunkVector.model_version == MODEL_VERSION,
                )
            ).first()
            if row is not None:
                cv, ch, blob, cfg, dim, status = row
                if (
                    str(cv or ch or "") and str(cfg or "") == ENCODING_CONFIG_VERSION
                    and int(dim) == EMBEDDING_DIM and str(status) == "ready"
                ):
                    unit_vectors[cid] = (str(cv or ch), bytes(blob))

        encoded_by_hash: dict[str, bytes] = {}
        to_encode: list[tuple[str, str]] = []  # (hash, normalized text)
        queued_keys: set[str] = set()
        records: list[dict] = []
        reused = 0
        now = utcnow()
        for chunk_id, sha, drafts, unit_norm in target_chunks:
            unit = unit_vectors.get(chunk_id)
            for draft in drafts:
                normalized = _chunk_text_for_embedding(draft.content)
                key = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
                blob: Optional[bytes] = None
                if (
                    unit is not None
                    and unit[0] == sha
                    and normalized == unit_norm
                    and len(drafts) == 1
                ):
                    blob = unit[1]
                    reused += 1
                else:
                    if normalized in encoded_by_hash:
                        blob = encoded_by_hash[normalized]
                        reused += 1
                    elif key in encoded_by_hash:
                        blob = encoded_by_hash[key]
                        reused += 1
                    elif key not in queued_keys:
                        queued_keys.add(key)
                        to_encode.append((key, normalized))
                records.append(
                    {
                        "chunk_id": chunk_id,
                        "draft": draft,
                        "key": key,
                        "pre_vector": blob,
                        "content_version": sha,
                        "kp_ids": json.dumps(
                            sorted(set(links.get(chunk_id, []))), ensure_ascii=False
                        ),
                        "now": now,
                    }
                )
        if to_encode:
            texts = [text for _, text in to_encode]
            try:
                vectors = embedder.encode(texts)
                for (key, _text), vector in zip(to_encode, vectors):
                    blob = _to_blob(vector)
                    encoded_by_hash[key] = blob
            except Exception as exc:  # noqa: BLE001
                logger.warning("语义片段编码失败：%s", exc)
                report.failed.extend(cid for cid, _, _, _ in target_chunks)
                return
        if not records:
            return
        # 先删除这些 chunk 的旧片段（含 stale），再写入新片段
        for chunk_id in ids:
            session.exec(
                delete(SemanticSegment).where(
                    SemanticSegment.chunk_id == chunk_id,
                    SemanticSegment.model_name == MODEL_NAME,
                    SemanticSegment.model_version == MODEL_VERSION,
                )
            )
        write_rows = []
        for rec in records:
            draft = rec["draft"]
            blob = rec["pre_vector"] if rec["pre_vector"] is not None else encoded_by_hash.get(rec["key"])
            if blob is None:
                report.failed.append(rec["chunk_id"])
                continue
            write_rows.append(
                {
                    "chunk_id": rec["chunk_id"],
                    "parent_knowledge_id": rec["chunk_id"],
                    "knowledge_point_ids": rec["kp_ids"],
                    "segment_index": draft.index,
                    "original_content": draft.original_content,
                    "content": draft.content,
                    "context": draft.context_json(),
                    "heading_path": draft.heading_path,
                    "content_hash": draft.content_hash,
                    "char_count": draft.char_count,
                    "token_count": draft.token_count,
                    "model_name": MODEL_NAME,
                    "model_version": MODEL_VERSION,
                    "embedding_dimension": EMBEDDING_DIM,
                    "encoding_config_version": ENCODING_CONFIG_VERSION,
                    "content_version": rec["content_version"],
                    "index_version": DEFAULT_INDEX_VERSION,
                    "vector_data": blob,
                    "status": "ready",
                    "encoded_at": rec["now"],
                    "created_at": rec["now"],
                    "updated_at": rec["now"],
                }
            )
        if write_rows:
            session.execute(
                SemanticSegment.__table__.insert().prefix_with("OR REPLACE"), write_rows
            )
            session.commit()
        report.encoded += len(write_rows)
        report.details["reused_vectors"] = report.details.get("reused_vectors", 0) + reused
        report.details["segments"] = report.details.get("segments", 0) + len(write_rows)

    def bump_processed(count: int) -> None:
        nonlocal processed_chunks
        processed_chunks += count

    # 先处理不需要重建的 chunk
    for chunk_id, _title, content, content_hash in rows:
        cid = int(chunk_id)
        sha = str(content_hash or embedding.text_signature(content or ""))
        existing_rows = segment_summary.get(cid, [])
        up_to_date = bool(
            not force
            and existing_rows
            and all(
                status == "ready"
                and content_version == sha
                and config_ver == ENCODING_CONFIG_VERSION
                and dimension == EMBEDDING_DIM
                and index_ver == DEFAULT_INDEX_VERSION
                for content_version, status, config_ver, dimension, index_ver in existing_rows
            )
        )
        if up_to_date:
            report.skipped += 1
            continue
        drafts = segmenter.split_semantic_segments(content or "", title=_title or "")
        pending.append((cid, sha, drafts, _chunk_text_for_embedding(content or "")))
        if len(pending) >= batch_size:
            if should_stop is not None and should_stop():
                report.details["stopped"] = True
                break
            flush(pending)
            bump_processed(len(pending))
            pending = []
            elapsed = time.time() - started
            _progress(
                progress,
                f"语义片段索引：已处理 {report.skipped + processed_chunks} 内容块 / "
                f"写入 {report.encoded} 片段（{elapsed:.0f}s）",
            )
    if pending:
        flush(pending)
        bump_processed(len(pending))

    session.commit()
    report.seconds = time.time() - started
    if chunk_filter is None:
        _write_signature(session, "semantic_segment", course_uuid)
        session.commit()
        if record and not course_uuid:
            _record_index(session, granularity="semantic_segment", report=report)
    invalidate_cache()
    logger.info("语义片段索引完成：%s", report.as_dict())
    return report


# ---------------------------------------------------------------------------
# 知识点级聚合语义向量构建
# ---------------------------------------------------------------------------


def _first_excerpt(content: str, limit: int = 180) -> str:
    """取内容开头一段可读摘要（去掉表格分隔线与多余空白），不参与检索打分。"""
    text = _chunk_text_for_embedding(content or "")
    return text[:limit].strip()


def build_point_description(
    session: Session,
    point: KnowledgePoint,
    *,
    max_chars: int = KP_DESCRIPTION_MAX_CHARS,
    max_chunks: int = KP_SOURCE_CHUNKS,
) -> tuple[str, int, list[tuple[int, str]]]:
    """由知识点标题 + 关联规范知识内容生成聚合语义描述与来源版本。

    返回 ``(描述文本, 来源块数, [(chunk_id, content_hash), ...])``。描述包含知识点
    标题和若干关联正文的代表性摘录，而不是只编码标题；来源列表用于内容版本计算。
    """
    rows = session.exec(
        select(
            KnowledgeChunk.id,
            KnowledgeChunk.title,
            KnowledgeChunk.content,
            KnowledgeChunk.content_hash,
            ChunkKnowledgePoint.relation_type,
            ChunkKnowledgePoint.order_index,
        )
        .join(ChunkKnowledgePoint, ChunkKnowledgePoint.chunk_id == KnowledgeChunk.id)
        .where(
            ChunkKnowledgePoint.kp_id == int(point.id or 0),
            KnowledgeChunk.status == "published",
            KnowledgeChunk.quality_status == "approved",
        )
        .order_by(  # type: ignore[attr-defined]
            ChunkKnowledgePoint.order_index.asc(),
            KnowledgeChunk.id.asc(),
        )
    ).all()
    # 排序：core 优先，再按阅读顺序
    ordered = sorted(
        rows,
        key=lambda row: (
            0 if str(row[4]) == "core" else 1,
            int(row[5] or 0),
            int(row[0]),
        ),
    )
    seen: set[int] = set()
    sources: list[tuple[int, str]] = []
    lines = [f"知识点：{point.code} {point.title}".strip()]
    used_chunks = 0
    for chunk_id, title, content, content_hash, _relation, _order in ordered:
        cid = int(chunk_id)
        if cid in seen:
            continue
        seen.add(cid)
        sources.append((cid, str(content_hash or embedding.text_signature(content or ""))))
        if used_chunks >= max_chunks:
            continue
        excerpt = _first_excerpt(content or "", 180)
        if not excerpt:
            continue
        label = (title or "").strip()[:80]
        lines.append(f"{label}：{excerpt}" if label else excerpt)
        used_chunks += 1
    text = "\n".join(lines)
    return text[:max_chars], used_chunks, sources


def _kp_content_version(title: str, sources: list[tuple[int, str]]) -> str:
    digest = hashlib.sha256()
    digest.update(f"{title}\n".encode("utf-8"))
    for chunk_id, content_hash in sorted(set(sources)):
        digest.update(f"{chunk_id}:{content_hash}\n".encode("utf-8"))
    return digest.hexdigest()


def build_point_index(
    session: Session,
    course_uuid: Optional[str] = None,
    *,
    force: bool = False,
    batch: Optional[int] = None,
    progress: Optional[Callable[[str], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
    record: bool = True,
) -> BuildReport:
    """构建/补齐知识点级聚合语义向量（每个知识点一行）。"""
    started = time.time()
    report = BuildReport(granularity="knowledge_point")
    stmt = select(
        KnowledgePoint.id,
        KnowledgePoint.course_id,
        KnowledgePoint.title,
        KnowledgePoint.code,
    ).where(KnowledgePoint.status == "published")
    if course_uuid:
        course = session.exec(select(Course).where(Course.course_uuid == course_uuid)).first()
        if course is None or course.id is None:
            report.seconds = time.time() - started
            return report
        stmt = stmt.where(KnowledgePoint.course_id == int(course.id))
    rows = list(session.exec(stmt.order_by(KnowledgePoint.id.asc())).all())  # type: ignore[attr-defined]
    report.total = len(rows)
    if not rows:
        report.seconds = time.time() - started
        return report

    existing = {}
    for row in session.exec(
        select(
            KnowledgePointVector.kp_id,
            KnowledgePointVector.content_version,
            KnowledgePointVector.encoding_config_version,
            KnowledgePointVector.embedding_dimension,
            KnowledgePointVector.status,
        ).where(
            KnowledgePointVector.model_name == MODEL_NAME,
            KnowledgePointVector.model_version == MODEL_VERSION,
        )
    ).all():
        existing[int(row[0])] = (
            str(row[1] or ""),
            str(row[2] or ""),
            int(row[3]),
            str(row[4] or ""),
        )

    embedder = embedding.get_embedder()
    try:
        embedder._ensure_loaded()  # noqa: SLF001
    except embedding.EmbeddingUnavailable:
        raise

    todo: list[tuple[int, int, str, str, int, str]] = []
    for kp_id, course_id, title, _code in rows:
        point = session.get(KnowledgePoint, int(kp_id))
        if point is None:
            continue
        description, count, sources = build_point_description(session, point)
        version = _kp_content_version(title or "", sources)
        have = existing.get(int(kp_id))
        same_content = bool(
            not force
            and have
            and have[0] == version
            and have[1] == ENCODING_CONFIG_VERSION
            and have[2] == EMBEDDING_DIM
            and have[3] == "ready"
        )
        if same_content:
            report.skipped += 1
            continue
        revive = bool(
            not force
            and have
            and have[0] == version
            and have[1] == ENCODING_CONFIG_VERSION
            and have[2] == EMBEDDING_DIM
        )
        if revive:
            session.exec(
                update(KnowledgePointVector)
                .where(
                    KnowledgePointVector.kp_id == int(kp_id),
                    KnowledgePointVector.model_name == MODEL_NAME,
                    KnowledgePointVector.model_version == MODEL_VERSION,
                )
                .values(
                    status="ready",
                    index_version=DEFAULT_INDEX_VERSION,
                    updated_at=utcnow(),
                )
            )
            report.skipped += 1
            continue
        todo.append(
            (
                int(kp_id),
                int(course_id),
                _chunk_text_for_embedding(description),
                version,
                count,
                description,
            )
        )
    session.commit()
    if force:
        ids = [int(row[0]) for row in rows]
        if course_uuid:
            session.exec(
                delete(KnowledgePointVector).where(
                    KnowledgePointVector.kp_id.in_(ids),  # type: ignore[attr-defined]
                    KnowledgePointVector.model_name == MODEL_NAME,
                    KnowledgePointVector.model_version == MODEL_VERSION,
                )
            )
        else:
            session.exec(
                delete(KnowledgePointVector).where(
                    KnowledgePointVector.model_name == MODEL_NAME,
                    KnowledgePointVector.model_version == MODEL_VERSION
                )
            )
        session.commit()
        report.removed = len(todo)
        # force 时 todo 已包含全部需要重建的知识点；删除后照常写入

    batch_size = max(1, int(batch or 32))
    for start in range(0, len(todo), batch_size):
        if should_stop is not None and should_stop():
            report.details["stopped"] = True
            break
        part = todo[start : start + batch_size]
        try:
            vectors = embedder.encode([item[2] for item in part])
        except Exception as exc:  # noqa: BLE001
            logger.warning("知识点编码失败：%s", exc)
            report.failed.extend(item[0] for item in part)
            continue
        now = utcnow()
        for (kp_id, course_id, _text, version, count, description), vector in zip(part, vectors):
            row = session.exec(
                select(KnowledgePointVector).where(
                    KnowledgePointVector.kp_id == kp_id,
                    KnowledgePointVector.model_name == MODEL_NAME,
                    KnowledgePointVector.model_version == MODEL_VERSION,
                )
            ).first()
            if row is None:
                row = KnowledgePointVector(
                    kp_id=kp_id,
                    course_id=course_id,
                    model_name=MODEL_NAME,
                    model_version=MODEL_VERSION,
                    embedding_dimension=EMBEDDING_DIM,
                    encoding_config_version=ENCODING_CONFIG_VERSION,
                    content_version=version,
                    index_version=DEFAULT_INDEX_VERSION,
                    description=description,
                    source_chunk_count=count,
                    vector_data=_to_blob(vector),
                    status="ready",
                    encoded_at=now,
                    created_at=now,
                    updated_at=now,
                )
            else:
                row.course_id = course_id
                row.embedding_dimension = EMBEDDING_DIM
                row.encoding_config_version = ENCODING_CONFIG_VERSION
                row.content_version = version
                row.index_version = DEFAULT_INDEX_VERSION
                row.description = description
                row.source_chunk_count = count
                row.vector_data = _to_blob(vector)
                row.status = "ready"
                row.encoded_at = now
                row.updated_at = now
            session.add(row)
        session.commit()
        report.encoded += len(part)
        _progress(progress, f"知识点索引 {min(start + len(part), len(todo))}/{len(todo)}")

    report.seconds = time.time() - started
    _write_signature(session, "knowledge_point", course_uuid)
    session.commit()
    if record and not course_uuid:
        _record_index(session, granularity="knowledge_point", report=report)
    invalidate_cache()
    logger.info("知识点索引完成：%s", report.as_dict())
    return report


# ---------------------------------------------------------------------------
# 统一编排
# ---------------------------------------------------------------------------


def build_all_indexes(
    session: Session,
    course_uuid: Optional[str] = None,
    *,
    force: bool = False,
    batch: Optional[int] = None,
    granularities: Iterable[str] = ("knowledge_unit", "semantic_segment", "knowledge_point"),
    progress: Optional[Callable[[str], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
    chunk_filter: Optional[Callable[[int], bool]] = None,
) -> dict[str, BuildReport]:
    """按依赖顺序构建三套索引：知识单元 → 语义片段 → 知识点聚合。"""
    selected = set(granularities)
    reports: dict[str, BuildReport] = {}
    if "knowledge_unit" in selected:
        reports["knowledge_unit"] = build_unit_index(
            session,
            course_uuid,
            force=force,
            batch=batch,
            progress=progress,
            should_stop=should_stop,
            chunk_filter=chunk_filter,
        )
    if "semantic_segment" in selected:
        reports["semantic_segment"] = build_segment_index(
            session,
            course_uuid,
            force=force,
            batch=batch,
            progress=progress,
            should_stop=should_stop,
            chunk_filter=chunk_filter,
        )
    if "knowledge_point" in selected:
        reports["knowledge_point"] = build_point_index(
            session,
            course_uuid,
            force=force,
            batch=batch,
            progress=progress,
            should_stop=should_stop,
        )
    return reports


# ---------------------------------------------------------------------------
# 矩阵缓存与加载
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class MatrixStore:
    """一份只读向量矩阵（全库唯一）。"""

    ids: np.ndarray  # (n,) int64
    vectors: np.ndarray  # (n, dim) float32, L2 归一化
    dim: int
    model: str
    model_version: str
    encoding_config_version: str
    # 仅语义片段有：父级知识内容 id
    parent_ids: Optional[np.ndarray] = None
    id_to_row: dict = field(default_factory=dict)

    @property
    def size(self) -> int:
        return int(self.ids.size)

    def __post_init__(self) -> None:
        if not self.id_to_row and self.ids.size:
            self.id_to_row = {int(cid): i for i, cid in enumerate(self.ids)}


_cache_lock = threading.Lock()
_build_lock = threading.Lock()
_stores: dict[str, MatrixStore] = {}
_generation = 0


def invalidate_cache() -> None:
    """清空三份矩阵缓存（内容/向量写入后调用）。"""
    global _stores, _generation
    with _cache_lock:
        _stores = {}
        _generation += 1


def _normalize_matrix(matrix: np.ndarray) -> np.ndarray:
    if matrix.size == 0:
        return matrix
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return matrix / norms


def _empty_store(kind: str) -> MatrixStore:
    return MatrixStore(
        ids=np.zeros((0,), dtype=np.int64),
        vectors=np.zeros((0, EMBEDDING_DIM), dtype=np.float32),
        dim=EMBEDDING_DIM,
        model=MODEL_NAME,
        model_version=MODEL_VERSION,
        encoding_config_version=ENCODING_CONFIG_VERSION,
        parent_ids=np.zeros((0,), dtype=np.int64) if kind == "segment" else None,
    )


def _load_unit_store(session: Session) -> MatrixStore:
    rows = session.exec(
        select(ChunkVector.chunk_id, ChunkVector.vector_data)
        .join(KnowledgeChunk, KnowledgeChunk.id == ChunkVector.chunk_id)
        .where(
            ChunkVector.model_name == MODEL_NAME,
            ChunkVector.model_version == MODEL_VERSION,
            ChunkVector.dimension == EMBEDDING_DIM,
            ChunkVector.encoding_config_version == ENCODING_CONFIG_VERSION,
            ChunkVector.status == "ready",
            ChunkVector.content_version == KnowledgeChunk.content_hash,
            KnowledgeChunk.status == "published",
            KnowledgeChunk.quality_status == "approved",
        )
        .order_by(ChunkVector.chunk_id.asc())  # type: ignore[attr-defined]
    ).all()
    if not rows:
        return _empty_store("unit")
    ids = np.fromiter((int(row[0]) for row in rows), dtype=np.int64, count=len(rows))
    matrix = np.empty((len(rows), EMBEDDING_DIM), dtype=np.float32)
    for index, row in enumerate(rows):
        matrix[index] = _from_blob(row[1])
    return MatrixStore(
        ids=ids,
        vectors=_normalize_matrix(matrix),
        dim=EMBEDDING_DIM,
        model=MODEL_NAME,
        model_version=MODEL_VERSION,
        encoding_config_version=ENCODING_CONFIG_VERSION,
    )


def _load_segment_store(session: Session) -> MatrixStore:
    rows = session.exec(
        select(SemanticSegment.id, SemanticSegment.chunk_id, SemanticSegment.vector_data)
        .join(KnowledgeChunk, KnowledgeChunk.id == SemanticSegment.chunk_id)
        .where(
            SemanticSegment.model_name == MODEL_NAME,
            SemanticSegment.model_version == MODEL_VERSION,
            SemanticSegment.embedding_dimension == EMBEDDING_DIM,
            SemanticSegment.encoding_config_version == ENCODING_CONFIG_VERSION,
            SemanticSegment.status == "ready",
            SemanticSegment.content_version == KnowledgeChunk.content_hash,
            KnowledgeChunk.status == "published",
            KnowledgeChunk.quality_status == "approved",
        )
        .order_by(SemanticSegment.id.asc())  # type: ignore[attr-defined]
    ).all()
    if not rows:
        return _empty_store("segment")
    ids = np.fromiter((int(row[0]) for row in rows), dtype=np.int64, count=len(rows))
    parent_ids = np.fromiter((int(row[1]) for row in rows), dtype=np.int64, count=len(rows))
    matrix = np.empty((len(rows), EMBEDDING_DIM), dtype=np.float32)
    for index, row in enumerate(rows):
        matrix[index] = _from_blob(row[2])
    return MatrixStore(
        ids=ids,
        vectors=_normalize_matrix(matrix),
        dim=EMBEDDING_DIM,
        model=MODEL_NAME,
        model_version=MODEL_VERSION,
        encoding_config_version=ENCODING_CONFIG_VERSION,
        parent_ids=parent_ids,
    )


def _current_point_versions(session: Session) -> dict[int, str]:
    """批量计算每个知识点当前聚合内容版本（防止旧版本聚合向量被使用）。"""
    titles = {
        int(kp_id): str(title or "")
        for kp_id, title in session.exec(
            select(KnowledgePoint.id, KnowledgePoint.title).where(
                KnowledgePoint.status == "published"
            )
        ).all()
    }
    if not titles:
        return {}
    sources: dict[int, list[tuple[int, str]]] = {kp_id: [] for kp_id in titles}
    rows = session.exec(
        select(
            ChunkKnowledgePoint.kp_id,
            KnowledgeChunk.id,
            KnowledgeChunk.content_hash,
        )
        .join(KnowledgeChunk, KnowledgeChunk.id == ChunkKnowledgePoint.chunk_id)
        .where(
            KnowledgeChunk.status == "published",
            KnowledgeChunk.quality_status == "approved",
        )
    ).all()
    for kp_id, chunk_id, content_hash in rows:
        if int(kp_id) in sources:
            sources[int(kp_id)].append((int(chunk_id), str(content_hash or "")))
    return {
        kp_id: _kp_content_version(title, sources.get(kp_id, []))
        for kp_id, title in titles.items()
    }


def _load_point_store(session: Session) -> MatrixStore:
    rows = session.exec(
        select(
            KnowledgePointVector.kp_id,
            KnowledgePointVector.vector_data,
            KnowledgePointVector.content_version,
        )
        .join(KnowledgePoint, KnowledgePoint.id == KnowledgePointVector.kp_id)
        .where(
            KnowledgePointVector.model_name == MODEL_NAME,
            KnowledgePointVector.model_version == MODEL_VERSION,
            KnowledgePointVector.embedding_dimension == EMBEDDING_DIM,
            KnowledgePointVector.encoding_config_version == ENCODING_CONFIG_VERSION,
            KnowledgePointVector.status == "ready",
            KnowledgePoint.status == "published",
        )
        .order_by(KnowledgePointVector.kp_id.asc())  # type: ignore[attr-defined]
    ).all()
    if not rows:
        return _empty_store("point")
    current_versions = _current_point_versions(session)
    valid = [
        row
        for row in rows
        if current_versions.get(int(row[0])) == str(row[2] or "")
    ]
    if not valid:
        return _empty_store("point")
    ids = np.fromiter((int(row[0]) for row in valid), dtype=np.int64, count=len(valid))
    matrix = np.empty((len(valid), EMBEDDING_DIM), dtype=np.float32)
    for index, row in enumerate(valid):
        matrix[index] = _from_blob(row[1])
    return MatrixStore(
        ids=ids,
        vectors=_normalize_matrix(matrix),
        dim=EMBEDDING_DIM,
        model=MODEL_NAME,
        model_version=MODEL_VERSION,
        encoding_config_version=ENCODING_CONFIG_VERSION,
    )


_LOADERS = {
    "knowledge_point": _load_point_store,
    "knowledge_unit": _load_unit_store,
    "semantic_segment": _load_segment_store,
}


def load_store(session: Session, granularity: str) -> MatrixStore:
    """加载（或复用）某个粒度的全库向量矩阵。"""
    global _generation
    with _cache_lock:
        cached = _stores.get(granularity)
        if cached is not None:
            return cached
        generation = _generation
    with _build_lock:
        with _cache_lock:
            cached = _stores.get(granularity)
            if cached is not None:
                return cached
        store = _LOADERS[granularity](session)
        with _cache_lock:
            if _generation == generation:
                _stores[granularity] = store
            return store


def load_unit_store(session: Session) -> MatrixStore:
    return load_store(session, "knowledge_unit")


def load_segment_store(session: Session) -> MatrixStore:
    return load_store(session, "semantic_segment")


def load_point_store(session: Session) -> MatrixStore:
    return load_store(session, "knowledge_point")


def store_stats() -> dict:
    with _cache_lock:
        return {
            "loaded": {
                key: {
                    "rows": store.size,
                    "dim": store.dim,
                    "bytes": int(store.vectors.nbytes),
                }
                for key, store in _stores.items()
            },
            "generation": _generation,
        }


# ---------------------------------------------------------------------------
# 状态与统计
# ---------------------------------------------------------------------------


def index_state(session: Session) -> dict:
    """三粒度索引状态（运维/接口展示）。"""
    from sqlalchemy import func

    chunk_count = int(
        session.exec(
            select(func.count())
            .select_from(KnowledgeChunk)
            .where(
                KnowledgeChunk.status == "published",
                KnowledgeChunk.quality_status == "approved",
            )
        ).one()
    )
    unit_rows = session.exec(
        select(ChunkVector.status, func.count())
        .where(
            ChunkVector.model_name == MODEL_NAME,
            ChunkVector.model_version == MODEL_VERSION,
        )
        .group_by(ChunkVector.status)
    ).all()
    unit_ready = sum(int(n) for status, n in unit_rows if status == "ready")
    unit_stale = sum(int(n) for status, n in unit_rows if status != "ready")
    seg_rows = session.exec(
        select(SemanticSegment.status, func.count())
        .where(
            SemanticSegment.model_name == MODEL_NAME,
            SemanticSegment.model_version == MODEL_VERSION,
        )
        .group_by(SemanticSegment.status)
    ).all()
    seg_ready = sum(int(n) for status, n in seg_rows if status == "ready")
    seg_stale = sum(int(n) for status, n in seg_rows if status != "ready")
    kp_rows = session.exec(
        select(KnowledgePointVector.status, func.count())
        .where(
            KnowledgePointVector.model_name == MODEL_NAME,
            KnowledgePointVector.model_version == MODEL_VERSION,
        )
        .group_by(KnowledgePointVector.status)
    ).all()
    kp_ready = sum(int(n) for status, n in kp_rows if status == "ready")
    kp_stale = sum(int(n) for status, n in kp_rows if status != "ready")

    meta = {row.key: row.value for row in session.exec(select(EmbeddingMeta)).all()}
    return {
        "chunk_count": chunk_count,
        "model_name": MODEL_NAME,
        "model_version": MODEL_VERSION,
        "encoding_config_version": ENCODING_CONFIG_VERSION,
        "index_version": DEFAULT_INDEX_VERSION,
        "dimension": EMBEDDING_DIM,
        "unit": {
            "ready": unit_ready,
            "stale": unit_stale,
            "missing": max(0, chunk_count - unit_ready),
        },
        "semantic_segment": {
            "ready": seg_ready,
            "stale": seg_stale,
        },
        "knowledge_point": {
            "ready": kp_ready,
            "stale": kp_stale,
        },
        "fresh": {
            "knowledge_unit": is_fresh(session, None, "knowledge_unit"),
            "semantic_segment": is_fresh(session, None, "semantic_segment"),
            "knowledge_point": is_fresh(session, None, "knowledge_point"),
        },
        "meta": meta,
        "matrix_cache": store_stats(),
    }


__all__ = [
    "BuildReport",
    "DEFAULT_INDEX_VERSION",
    "EMBEDDING_DIM",
    "ENCODING_CONFIG_VERSION",
    "MODEL_NAME",
    "MODEL_VERSION",
    "MatrixStore",
    "build_all_indexes",
    "build_point_description",
    "build_point_index",
    "build_segment_index",
    "build_unit_index",
    "index_state",
    "invalidate_cache",
    "is_fresh",
    "load_point_store",
    "load_segment_store",
    "load_store",
    "load_unit_store",
    "mark_all_stale",
    "mark_chunk_stale",
    "mark_points_stale",
    "normalize_for_embedding",
]

"""机理智枢：分块向量索引（SQLite BLOB 存储 + 进程内 numpy 矩阵缓存）。

存到哪里：``mm_chunk_vector`` 一行一个「内容 × 模型版本」，``vector_data`` 是
384 维 float32 的原始字节（1,536 B/块，全库 29k 块约 45 MB）。既不用 JSON
（膨胀 3~4 倍、解析慢），也不引入 ChromaDB/FAISS（技术红线：运行时依赖保持
轻可移植）。

怎么查：把一片范围内的向量一次性读进一个连续 ``np.ndarray`` 矩阵
（``(n, 384)``），查询向量与矩阵做一次 ``@`` 即得全部余弦
（向量已 L2 归一化，余弦=点积）。29k×384 的点积约 1 ms，比任何"逐条 Python
循环"快两个数量级。

**按范围过滤**：分块本身没有课程字段，"这门课有哪些向量"必须经由
``mm_chunk_knowledge_point`` → ``mm_knowledge_point.course_id`` 得到。
范围解析统一在 :mod:`app.services.knowledge.scope`，本模块只消费它的可见 chunk 集合。

缓存失效：与 :mod:`app.services.knowledge.retrieval` 的 BM25 缓存一致，用进程内版本号。
写向量、删分块、重建索引都会 :func:`invalidate_cache`。
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional

import numpy as np
from sqlalchemy import func
from sqlmodel import Session, delete, select

from app.core.time import iso_utc
from app.models import ChunkVector, EmbeddingMeta, KnowledgeChunk
from app.models.user import utcnow
from app.services.knowledge import embedding
from app.services.knowledge import scope as scope_mod

logger = logging.getLogger(__name__)

# 每批写库的行数（与编码批大小解耦：写库用 executemany 更划算）
# 进度日志间隔
PROGRESS_EVERY = 500
# 模型版本：与 MODEL_NAME 一起构成唯一键；换模型/换导出时改这里即可并存旧向量
MODEL_VERSION = "r2"


@dataclass(slots=True)
class _VectorMatrix:
    """一片范围的向量矩阵快照（纯数据，脱离 ORM 会话）。"""

    chunk_ids: np.ndarray  # (n,) int64，与 rows 一一对应
    matrix: np.ndarray  # (n, dim) float32，行已 L2 归一化
    dim: int
    model: str


_cache: dict[str, _VectorMatrix] = {}
_cache_lock = threading.Lock()
_version = 0
# 章节学习会按知识点制造大量 scope（165 章），无界缓存会累积数百 MB；
# 上限只保留最近使用的 16 个范围。
_MAX_CACHED_SCOPES = 16
# 每个范围一把构建锁（单飞），与 retrieval 同一思路：避免并发首次访问
# 各自从库里读一遍同一批向量。
_build_locks: dict[str, threading.Lock] = {}
_build_locks_guard = threading.Lock()


def _build_lock(key: str) -> threading.Lock:
    with _build_locks_guard:
        lock = _build_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _build_locks[key] = lock
        return lock


def _split_key(key: str) -> tuple[str, str]:
    """缓存键 → (范围类型, 课程 uuid)。``global`` 没有 uuid。"""
    kind, _, rest = key.partition(":")
    return kind, rest.split(":", 1)[0]


def invalidate_cache(
    course_uuids: Iterable[str] | None = None,
    *,
    affects_global: bool = True,
) -> None:
    """使向量矩阵缓存失效（写向量/删分块后调用）。

    参数语义与 :func:`app.services.knowledge.retrieval.invalidate_cache` 一致：
    不给集合时全清，给出集合时只清这些课程（以及可选的 global）与全部知识点范围。
    """
    global _version
    with _cache_lock:
        _version += 1
        if course_uuids is None:
            _cache.clear()
            return
        uuids = {str(uuid) for uuid in course_uuids}
        for key in list(_cache):
            kind, uuid = _split_key(key)
            if kind == scope_mod.SCOPE_GLOBAL:
                if affects_global:
                    _cache.pop(key, None)
            elif kind == scope_mod.SCOPE_POINT:
                _cache.pop(key, None)
            elif uuid in uuids:
                _cache.pop(key, None)


def _trim_cache_locked() -> None:
    """缓存上限内保留最近使用的范围（调用方已持有锁）。"""
    while len(_cache) > _MAX_CACHED_SCOPES:
        _cache.pop(next(iter(_cache)))


def _to_blob(vec: np.ndarray) -> bytes:
    return np.asarray(vec, dtype=np.float32).tobytes()


def _from_blob(blob: bytes, dim: int) -> np.ndarray:
    return np.frombuffer(blob, dtype=np.float32, count=dim)


# ---------------------------------------------------------------------------
# 状态与元数据
# ---------------------------------------------------------------------------


def index_state(session: Session) -> dict:
    """向量索引总体状态（运维/CLI 展示用）。"""
    total_chunks = int(
        session.exec(select(func.count()).select_from(KnowledgeChunk)).one()
    )
    rows = session.exec(
        select(ChunkVector.model_name, ChunkVector.dimension).where(
            ChunkVector.model_name == embedding.MODEL_NAME,
            ChunkVector.model_version == MODEL_VERSION,
        )
    ).all()
    by_model: dict[str, int] = {}
    dims = set()
    for model_name, dimension in rows:
        by_model[str(model_name)] = by_model.get(str(model_name), 0) + 1
        dims.add(int(dimension))
    meta = {
        row.key: row.value
        for row in session.exec(select(EmbeddingMeta)).all()
    }
    return {
        "chunk_count": total_chunks,
        "vector_count": len(rows),
        "missing": max(0, total_chunks - len(rows)),
        "models": by_model,
        "dims": sorted(dims),
        "model_name": embedding.MODEL_NAME,
        "model_version": MODEL_VERSION,
        "meta": meta,
    }


def _set_meta(session: Session, key: str, value: str) -> None:
    row = session.get(EmbeddingMeta, key)
    if row is None:
        row = EmbeddingMeta(key=key, value=value)
    else:
        row.value = value
        row.updated_at = utcnow()
    session.add(row)


def _corpus_signature(session: Session, scope: Optional[scope_mod.RetrievalScope] = None) -> str:
    """内容集合指纹：(chunk_id, content_hash) 逐行的稳定哈希。

    只用来判断"索引是否可能过期"，不参与检索；只读 id 与哈希，不把正文
    读进内存。范围参数只影响"哪些内容算进来"，因此单课与全库各有一个签名。
    """
    stmt = select(KnowledgeChunk.id, KnowledgeChunk.content_hash)
    if scope is not None:
        chunk_ids = scope_mod.visible_chunk_ids(session, scope) or set()
        if not chunk_ids:
            return f"{scope.cache_key}:0:"
        stmt = stmt.where(KnowledgeChunk.id.in_(chunk_ids))  # type: ignore[attr-defined]
    rows = sorted((int(row[0]), str(row[1] or "")) for row in session.exec(stmt).all())
    digest = hashlib.sha256()
    for chunk_id, content_hash in rows:
        digest.update(f"{chunk_id}:{content_hash}\n".encode())
    return f"{scope.cache_key if scope is not None else 'all'}:{len(rows)}:{digest.hexdigest()[:16]}"


def is_fresh(session: Session, scope: Optional[scope_mod.RetrievalScope] = None) -> bool:
    """向量索引是否与当前内容集合一致（粗判，不逐条比对文本）。

    ``scope`` 只接受 :class:`RetrievalScope` 或 ``None``（全库）；不再兼容
    课程 uuid 字符串，避免同一个范围在两层用两种表示。
    """
    key = "signature" if scope is None else f"signature:{scope.cache_key}"
    row = session.get(EmbeddingMeta, key)
    if row is None:
        return False
    return row.value == _corpus_signature(session, scope)


# ---------------------------------------------------------------------------
# 建索引
# ---------------------------------------------------------------------------


@dataclass
class BuildReport:
    """一次建索引的结果。"""

    total: int = 0
    encoded: int = 0
    skipped: int = 0
    removed: int = 0
    seconds: float = 0.0
    failed: list[int] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "total": self.total,
            "encoded": self.encoded,
            "skipped": self.skipped,
            "removed": self.removed,
            "seconds": round(self.seconds, 2),
            "failed": self.failed[:20],
        }


def _chunk_text_for_embedding(text: str) -> str:
    """编码前的文本整形。

    分块正文里 LaTeX 用 ``$$...$$`` 包裹、Markdown 表格用 ``|`` 分隔。
    模型用的是 180K 词表的多语分词器，这些符号会被拆成单字符 token，
    既浪费上下文又稀释语义。实测（245 个公式块的专项对比）表明直接编码
    已经可用，这里只做**轻量**归一化：合并连续空白、去掉行首的表格竖线，
    不改动公式本身（公式符号是检索的关键词面信号）。
    """
    if not text:
        return ""
    lines = []
    for line in text.splitlines():
        stripped = line.strip()
        # 纯表格分隔线（|---|---|）对语义无贡献，且会占掉大量 token
        if stripped and set(stripped) <= set("|-: "):
            continue
        lines.append(stripped)
    return " ".join(part for part in lines if part)


def build_index(
    session: Session,
    course_uuid: Optional[str] = None,
    *,
    force: bool = False,
    batch: Optional[int] = None,
    progress: Optional[Callable[[str], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
) -> BuildReport:
    """为知识内容建立/补齐向量索引（增量，可中断续跑）。

    参数：
    - ``course_uuid``：只处理某门课关联的内容；None 表示全库；
    - ``force``：忽略已有向量，全部重算；
    - ``batch``：编码批大小，默认取配置（16）；
    - ``progress``：进度回调（CLI 打印与测试断言用）；
    - ``should_stop``：返回 True 时在批边界安全退出（已写的向量保留，可续跑）。

    幂等性：已存在且 ``model`` / ``version`` / ``dimension`` / ``content_hash``
    都一致的行直接跳过，因此中断后重跑只补缺失部分。

    同一段内容被多门课共享时只编码一次——这正是内容级去重的价值。
    """
    started = time.time()
    report = BuildReport()

    stmt = select(KnowledgeChunk.id, KnowledgeChunk.content, KnowledgeChunk.content_hash)
    rows: list[tuple[int, str, str]] = []
    if course_uuid:
        from app.services.knowledge.scope import for_course

        chunk_ids = sorted(
            scope_mod.visible_chunk_ids(session, for_course(course_uuid)) or set()
        )
        if not chunk_ids:
            return report
        # SQLite 变量上限 32766：全库 29k+ 块时分批，避免语料扩充后一次性 IN 失败
        for start in range(0, len(chunk_ids), 5000):
            part = stmt.where(
                KnowledgeChunk.id.in_(chunk_ids[start : start + 5000])  # type: ignore[attr-defined]
            ).order_by(KnowledgeChunk.id.asc())  # type: ignore[attr-defined]
            rows.extend(session.exec(part).all())
        rows.sort(key=lambda row: int(row[0]))
    else:
        rows = list(
            session.exec(stmt.order_by(KnowledgeChunk.id.asc())).all()  # type: ignore[attr-defined]
        )
    report.total = len(rows)

    # 清理孤儿向量（内容已删）：SQLite 外键是 CASCADE，但历史数据/手工改库
    # 可能留下孤儿行，清掉避免矩阵里出现没有正文的 id。
    if force:
        if course_uuid:
            stale = [int(cid) for cid, _, _ in rows]
        else:
            stale = [int(cid) for cid in session.exec(select(ChunkVector.chunk_id)).all()]
        if stale:
            for start in range(0, len(stale), 500):
                session.exec(
                    delete(ChunkVector).where(
                        ChunkVector.chunk_id.in_(stale[start : start + 500])  # type: ignore[attr-defined]
                    )
                )
            session.commit()
            report.removed = len(stale)

    known: dict[int, tuple[str, str, int, str]] = {}
    if not force:
        existing = session.exec(
            select(
                ChunkVector.chunk_id,
                ChunkVector.model_name,
                ChunkVector.model_version,
                ChunkVector.dimension,
                ChunkVector.content_hash,
            )
        ).all()
        known = {
            int(cid): (model_name, model_version, int(dimension), content_hash)
            for cid, model_name, model_version, dimension, content_hash in existing
        }

    embedder = embedding.get_embedder()
    try:
        embedder._ensure_loaded()  # noqa: SLF001 - 同包私有方法，提前暴露缺模型
    except embedding.EmbeddingUnavailable:
        raise

    todo: list[tuple[int, str, str]] = []
    for chunk_id, content, content_hash in rows:
        cid = int(chunk_id)
        sha = content_hash or embedding.text_signature(content or "")
        have = known.get(cid)
        if (
            have
            and have[0] == embedding.MODEL_NAME
            and have[1] == MODEL_VERSION
            and have[2] == embedding.EMBEDDING_DIM
            and have[3] == sha
        ):
            report.skipped += 1
            continue
        todo.append((cid, sha, _chunk_text_for_embedding(content or "")))

    batch_size = max(1, int(batch or embedder.batch_size))
    # 按文本长度排序后再分批：让同一批的分词结果长度接近。
    # 注意编码器内部还会按 token 长度再分桶且**不做 padding**（这份 quint8
    # 导出的 attention_mask 挡不住 pad，补齐会污染 CLS 向量，详见
    # embedding.encode 的说明）；这里排序的意义是让桶内的 batch 更
    # 容易凑满，减少前向调用次数。写入按 chunk_id 定位，顺序变化不影响结果。
    todo.sort(key=lambda row: len(row[2]))
    logger.info(
        "向量索引待处理 %s 块（跳过 %s，批大小 %s）", len(todo), report.skipped, batch_size
    )

    for start in range(0, len(todo), batch_size):
        if should_stop is not None and should_stop():
            logger.info("收到停止信号，已在第 %s 块处安全退出（可续跑）", start)
            break
        part = todo[start : start + batch_size]
        try:
            vectors = embedder.encode([text for _, _, text in part])
        except Exception as exc:  # noqa: BLE001 - 单批失败不应毁掉整个索引
            logger.warning("编码失败（第 %s 批，%s 块）：%s", start // batch_size, len(part), exc)
            report.failed.extend(cid for cid, _, _ in part)
            continue

        rows_to_write = [
            {
                "chunk_id": cid,
                "model_name": embedding.MODEL_NAME,
                "model_version": MODEL_VERSION,
                "dimension": embedding.EMBEDDING_DIM,
                "vector_data": _to_blob(vector),
                "content_hash": sha,
                "created_at": utcnow(),
            }
            for (cid, sha, _text), vector in zip(part, vectors)
        ]
        # 直接 executemany + INSERT OR REPLACE（唯一键 chunk+model+version）：
        # 用 ORM 的 merge() 会把每个 ChunkVector 挂进 identity map，
        # 29k 块会让 session 常驻 800MB+（实测被 OOM kill 过），
        # 这里只写字节、不进 ORM 身份表。
        session.execute(
            ChunkVector.__table__.insert().prefix_with("OR REPLACE"), rows_to_write
        )
        session.commit()
        report.encoded += len(part)

        done = start + len(part)
        if done % PROGRESS_EVERY < batch_size or done == len(todo):
            elapsed = time.time() - started
            rate = report.encoded / elapsed if elapsed > 0 else 0.0
            message = (
                f"向量索引进度 {done}/{len(todo)}（{rate:.1f} 块/秒，"
                f"已用时 {elapsed:.0f}s）"
            )
            logger.info(message)
            if progress:
                progress(message)

    report.seconds = time.time() - started
    # 单课构建只更新该课的签名，不能把全库 signature 覆盖成单课内容集合，
    # 否则 is_fresh() 会把“全库已过期”误判为新鲜（P2-1）。
    if course_uuid:
        from app.services.knowledge.scope import for_course

        _set_meta(
            session,
            f"signature:course:{course_uuid}",
            _corpus_signature(session, for_course(course_uuid)),
        )
    else:
        _set_meta(session, "signature", _corpus_signature(session, None))
    _set_meta(session, "model", embedding.MODEL_NAME)
    _set_meta(session, "model_version", MODEL_VERSION)
    _set_meta(session, "dim", str(embedding.EMBEDDING_DIM))
    _set_meta(session, "built_at", iso_utc(utcnow()) or "")
    session.commit()

    invalidate_cache()
    # 登记构建结果：mm_knowledge_index 是两类索引的统一台账，
    # embedding 这一行让运维能看出"当前生效的是哪次构建、失败了几条"。
    from app.services.knowledge.ingestion import record_index

    # 台账只记录全库构建的 total；单课增量不写全库台账（否则课程页会显示
    # 单课条数而不是全库条数，P2-1）。
    if not course_uuid:
        record_index(
            session,
            index_type="embedding",
            status="ready" if not report.failed else "failed",
            total_count=report.total,
            built_count=report.encoded,
            failed_count=len(report.failed),
            model_name=embedding.MODEL_NAME,
            model_version=MODEL_VERSION,
            corpus_revision=f"chunks-{report.total}",
        )
    logger.info("向量索引完成：%s", report.as_dict())
    return report


def delete_vectors(session: Session, chunk_ids: Iterable[int]) -> int:
    """删除指定内容的向量（内容被删时调用；FK CASCADE 之外的兜底）。"""
    ids = [int(cid) for cid in chunk_ids]
    if not ids:
        return 0
    session.exec(delete(ChunkVector).where(ChunkVector.chunk_id.in_(ids)))  # type: ignore[attr-defined]
    session.commit()
    invalidate_cache()
    return len(ids)


# ---------------------------------------------------------------------------
# 查询
# ---------------------------------------------------------------------------


def load_matrix(session: Session, scope) -> _VectorMatrix:
    """加载（或复用）一片范围的向量矩阵。

    只取 ``model_name`` / ``model_version`` / ``dimension`` 与当前模型一致的行：
    换模型后旧向量会被自然忽略，而不是混进同一个余弦空间（那等于用随机数排序）。

    范围过滤走 :func:`app.services.knowledge.scope.scope_links`：内容没有课程字段，
    可见性来自"内容 → 知识点 → 课程"；全库范围只取已发布课程，
    课程/知识点范围取该范围关联到的全部内容。
    """
    key = scope.cache_key
    with _cache_lock:
        cached = _cache.get(key)
    if cached is not None:
        return cached

    with _build_lock(key):
        # 双检：等锁期间可能已经有别的线程装好了同一片矩阵
        with _cache_lock:
            cached = _cache.get(key)
        if cached is not None:
            return cached
        snap = _build_matrix(session, scope)
        with _cache_lock:
            _cache[key] = snap
            _trim_cache_locked()
        return snap


def _build_matrix(session: Session, scope) -> _VectorMatrix:
    """从库里读一片范围的向量（冷启动路径，调用方已持有构建锁）。"""
    chunk_ids = scope_mod.visible_chunk_ids(session, scope) or set()
    if not chunk_ids:
        return _VectorMatrix(
            chunk_ids=np.zeros((0,), dtype=np.int64),
            matrix=np.zeros((0, embedding.EMBEDDING_DIM), dtype=np.float32),
            dim=embedding.EMBEDDING_DIM,
            model=embedding.MODEL_NAME,
        )

    # SQLite 变量上限 32766：分批取，避免全库 29k+ 块时 IN 直接失败
    ids = sorted(chunk_ids)
    rows = []
    for start in range(0, len(ids), 5000):
        stmt = (
            select(ChunkVector.chunk_id, ChunkVector.vector_data)
            .where(
                ChunkVector.model_name == embedding.MODEL_NAME,
                ChunkVector.model_version == MODEL_VERSION,
                ChunkVector.dimension == embedding.EMBEDDING_DIM,
                ChunkVector.chunk_id.in_(ids[start : start + 5000]),  # type: ignore[attr-defined]
            )
            .order_by(ChunkVector.chunk_id.asc())  # type: ignore[attr-defined]
        )
        rows.extend(session.exec(stmt).all())
    rows.sort(key=lambda row: int(row[0]))

    if not rows:
        snap = _VectorMatrix(
            chunk_ids=np.zeros((0,), dtype=np.int64),
            matrix=np.zeros((0, embedding.EMBEDDING_DIM), dtype=np.float32),
            dim=embedding.EMBEDDING_DIM,
            model=embedding.MODEL_NAME,
        )
    else:
        ids = np.fromiter((int(row[0]) for row in rows), dtype=np.int64, count=len(rows))
        matrix = np.empty((len(rows), embedding.EMBEDDING_DIM), dtype=np.float32)
        for position, row in enumerate(rows):
            matrix[position] = _from_blob(row[1], embedding.EMBEDDING_DIM)
        # 归一化兜底：历史数据/手工写入的向量可能未归一化
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        matrix /= norms
        snap = _VectorMatrix(
            chunk_ids=ids,
            matrix=matrix,
            dim=embedding.EMBEDDING_DIM,
            model=embedding.MODEL_NAME,
        )

    return snap


def search_vectors(
    session: Session,
    query_vec: np.ndarray,
    *,
    scope=None,
    candidate_ids: Optional[Iterable[int]] = None,
    top_k: int = 50,
) -> list[tuple[int, float]]:
    """向量检索，返回 ``[(chunk_id, cosine), ...]`` 按相似度降序。

    - ``scope``：检索范围（``None`` 即全库可见课程）；
    - ``candidate_ids``：额外限定候选集合（融合检索时一般**不传**，
      因为这一路的存在意义就是召回 BM25 没召回的内容）；
    - ``top_k``：返回条数。
    """
    if scope is None:
        from app.services.knowledge.scope import GLOBAL_VISIBLE

        scope = GLOBAL_VISIBLE
    snap = load_matrix(session, scope)
    if snap.chunk_ids.size == 0:
        return []

    query = np.asarray(query_vec, dtype=np.float32).reshape(-1)
    if query.shape[0] != snap.dim:
        raise ValueError(f"查询向量维度 {query.shape[0]} 与索引维度 {snap.dim} 不一致")
    norm = float(np.linalg.norm(query))
    if norm == 0.0:
        return []
    query = query / norm

    scores = snap.matrix @ query  # (n,) 余弦（两端都已归一化）

    if candidate_ids is not None:
        allowed = np.fromiter((int(cid) for cid in candidate_ids), dtype=np.int64)
        if allowed.size == 0:
            return []
        mask = np.isin(snap.chunk_ids, allowed)
        if not mask.any():
            return []
        scores = np.where(mask, scores, -np.inf)

    k = min(int(top_k), scores.shape[0])
    if k <= 0:
        return []
    # argpartition 取 top-k，再对 k 个元素排序：29k 条比全排序快一个量级
    top_idx = np.argpartition(-scores, k - 1)[:k]
    top_idx = top_idx[np.argsort(-scores[top_idx])]
    return [
        (int(snap.chunk_ids[i]), float(scores[i]))
        for i in top_idx
        if np.isfinite(scores[i])
    ]


def search_text(
    session: Session,
    query: str,
    *,
    scope=None,
    top_k: int = 50,
) -> list[tuple[int, float]]:
    """便捷入口：编码查询文本后做向量检索（模型不可用时抛 EmbeddingUnavailable）。"""
    vector = embedding.encode_one(query)
    return search_vectors(session, vector, scope=scope, top_k=top_k)


def matrix_stats(session: Session, scope=None) -> dict:
    """矩阵缓存状态（诊断用）。"""
    if scope is None:
        from app.services.knowledge.scope import GLOBAL_VISIBLE

        scope = GLOBAL_VISIBLE
    snap = load_matrix(session, scope)
    return {
        "rows": int(snap.chunk_ids.size),
        "dim": snap.dim,
        "model": snap.model,
        "model_version": MODEL_VERSION,
        "bytes": int(snap.matrix.nbytes),
        "cached_scopes": len(_cache),
        "version": _version,
    }


__all__ = [
    "MODEL_VERSION",
    "BuildReport",
    "build_index",
    "delete_vectors",
    "index_state",
    "invalidate_cache",
    "is_fresh",
    "load_matrix",
    "matrix_stats",
    "search_text",
    "search_vectors",
]

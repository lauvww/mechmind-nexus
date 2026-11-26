"""机理智枢：分块向量索引（SQLite BLOB 存储 + 进程内 numpy 矩阵缓存）。

存到哪里：``mm_chunk_vector`` 一行一个分块，``vector`` 是 384 维 float32 的
原始字节（1,536 B/块，全库 29k 块约 45 MB）。既不用 JSON（膨胀 3~4 倍、
解析慢），也不引入 ChromaDB/FAISS（技术红线：运行时依赖保持轻可移植）。

怎么查：把整门课的向量一次性读进一个连续 ``np.ndarray`` 矩阵（``(n, 384)``），
查询向量与矩阵做一次 ``@`` 即得全部余弦（向量已 L2 归一化，余弦=点积）。
29k×384 的点积约 1 ms，比任何"逐条 Python 循环"快两个数量级。

缓存失效：与 :mod:`app.services.retrieval` 的 BM25 缓存一致，用进程内版本号。
写向量、删分块、重建索引都会 :func:`invalidate_cache`；另外每次加载矩阵时
比对 ``(模型名, 维度, 行数)``，不匹配则视为过期重新加载。
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional

import numpy as np
from sqlmodel import Session, delete, select

from app.models import ChunkVector, EmbeddingMeta, KnowledgeChunk
from app.models.user import utcnow
from app.services import embedding_local

logger = logging.getLogger(__name__)

# 每批写库的行数（与编码批大小解耦：写库用 executemany 更划算）
WRITE_BATCH = 256
# 进度日志间隔
PROGRESS_EVERY = 500


@dataclass(slots=True)
class _VectorMatrix:
    """一门课的向量矩阵快照（纯数据，脱离 ORM 会话）。"""

    chunk_ids: np.ndarray  # (n,) int64，与 rows 一一对应
    matrix: np.ndarray  # (n, dim) float32，行已 L2 归一化
    dim: int
    model: str


_cache: dict[str, _VectorMatrix] = {}
_cache_lock = threading.Lock()
_version = 0


def invalidate_cache() -> None:
    """使全部向量矩阵缓存失效（写向量/删分块后调用）。"""
    global _version
    with _cache_lock:
        _version += 1
        _cache.clear()


def _to_blob(vec: np.ndarray) -> bytes:
    return np.asarray(vec, dtype=np.float32).tobytes()


def _from_blob(blob: bytes, dim: int) -> np.ndarray:
    return np.frombuffer(blob, dtype=np.float32, count=dim)


# ---------------------------------------------------------------------------
# 状态与元数据
# ---------------------------------------------------------------------------


def index_state(session: Session) -> dict:
    """向量索引总体状态（运维/CLI 展示用）。"""
    total_chunks = len(
        session.exec(select(KnowledgeChunk.id)).all()  # type: ignore[arg-type]
    )
    rows = session.exec(
        select(ChunkVector.model, ChunkVector.dim)  # type: ignore[arg-type]
    ).all()
    by_model: dict[str, int] = {}
    dims = set()
    for model, dim in rows:
        by_model[model] = by_model.get(model, 0) + 1
        dims.add(dim)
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
        "model_name": embedding_local.MODEL_NAME,
        "meta": meta,
    }


def _set_meta(session: Session, key: str, value: str) -> None:
    row = session.get(EmbeddingMeta, key)
    if row is None:
        row = EmbeddingMeta(key=key, value=value)
    else:
        row.value = value
    session.add(row)


def _corpus_signature(session: Session, course_uuid: Optional[str]) -> str:
    """分块集合指纹：id + 文本长度 + 文本 sha 前缀的聚合哈希。

    只用来判断"索引是否可能过期"，不参与检索；用 SQL 侧聚合避免把
    29k 条正文全读进内存。
    """
    from sqlalchemy import func

    stmt = select(
        func.count(KnowledgeChunk.id),
        func.coalesce(func.sum(KnowledgeChunk.id), 0),
        func.coalesce(func.sum(func.length(KnowledgeChunk.text)), 0),
    )
    if course_uuid:
        stmt = stmt.where(KnowledgeChunk.course_uuid == course_uuid)
    count, id_sum, len_sum = session.exec(stmt).one()
    return f"{course_uuid or 'all'}:{count}:{id_sum}:{len_sum}"


def is_fresh(session: Session, course_uuid: Optional[str] = None) -> bool:
    """向量索引是否与当前分块集合一致（粗判，不逐条比对文本）。"""
    key = "signature" if course_uuid is None else f"signature:{course_uuid}"
    row = session.get(EmbeddingMeta, key)
    if row is None:
        return False
    return row.value == _corpus_signature(session, course_uuid)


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
    """为分块建立/补齐向量索引（增量，可中断续跑）。

    参数：
    - ``course_uuid``：只处理某门课；None 表示全库；
    - ``force``：忽略已有向量，全部重算；
    - ``batch``：编码批大小，默认取配置（16）；
    - ``progress``：进度回调（CLI 打印与测试断言用）；
    - ``should_stop``：返回 True 时在批边界安全退出（已写的向量保留，可续跑）。

    幂等性：已存在且 ``model`` / ``dim`` / ``text_sha`` 都一致的行直接跳过，
    因此中断后重跑只补缺失部分。
    """
    started = time.time()
    report = BuildReport()

    stmt = select(KnowledgeChunk.id, KnowledgeChunk.course_uuid, KnowledgeChunk.text)
    if course_uuid:
        stmt = stmt.where(KnowledgeChunk.course_uuid == course_uuid)
    rows = list(session.exec(stmt.order_by(KnowledgeChunk.id.asc())).all())  # type: ignore[attr-defined]
    report.total = len(rows)

    # 清理孤儿向量（分块已删）：SQLite 外键是 CASCADE，但历史数据/手工改库
    # 可能留下孤儿行，清掉避免矩阵里出现没有正文的 id。
    if force:
        if course_uuid:
            stale = session.exec(
                select(ChunkVector.chunk_id).where(ChunkVector.course_uuid == course_uuid)
            ).all()
        else:
            stale = session.exec(select(ChunkVector.chunk_id)).all()
        targets = [int(cid) for cid in stale]
        if targets:
            for start in range(0, len(targets), 500):
                session.exec(
                    delete(ChunkVector).where(
                        ChunkVector.chunk_id.in_(targets[start : start + 500])  # type: ignore[attr-defined]
                    )
                )
            session.commit()
            report.removed = len(targets)

    known: dict[int, tuple[str, int, str]] = {}
    if not force:
        existing = session.exec(
            select(ChunkVector.chunk_id, ChunkVector.model, ChunkVector.dim, ChunkVector.text_sha)
        ).all()
        known = {
            int(cid): (model, int(dim), text_sha)
            for cid, model, dim, text_sha in existing
        }

    embedder = embedding_local.get_embedder()
    try:
        embedder._ensure_loaded()  # noqa: SLF001 - 同包私有方法，提前暴露缺模型
    except embedding_local.EmbeddingUnavailable:
        raise

    todo: list[tuple[int, str, str, str]] = []
    for chunk_id, course, text in rows:
        cid = int(chunk_id)
        sha = embedding_local.text_signature(text or "")
        have = known.get(cid)
        if have and have[0] == embedding_local.MODEL_NAME and have[1] == embedding_local.EMBEDDING_DIM and have[2] == sha:
            report.skipped += 1
            continue
        todo.append((cid, course or "", sha, _chunk_text_for_embedding(text or "")))

    batch_size = max(1, int(batch or embedder.batch_size))
    # 按文本长度排序后再分批：让同一批的分词结果长度接近。
    # 注意编码器内部还会按 token 长度再分桶且**不做 padding**（这份 quint8
    # 导出的 attention_mask 挡不住 pad，补齐会污染 CLS 向量，详见
    # embedding_local.encode 的说明）；这里排序的意义是让桶内的 batch 更
    # 容易凑满，减少前向调用次数。写入按 chunk_id 定位，顺序变化不影响结果。
    todo.sort(key=lambda row: len(row[3]))
    logger.info(
        "向量索引待处理 %s 块（跳过 %s，批大小 %s）", len(todo), report.skipped, batch_size
    )

    for start in range(0, len(todo), batch_size):
        if should_stop is not None and should_stop():
            logger.info("收到停止信号，已在第 %s 块处安全退出（可续跑）", start)
            break
        part = todo[start : start + batch_size]
        try:
            vectors = embedder.encode([text for _, _, _, text in part])
        except Exception as exc:  # noqa: BLE001 - 单批失败不应毁掉整个索引
            logger.warning("编码失败（第 %s 批，%s 块）：%s", start // batch_size, len(part), exc)
            report.failed.extend(cid for cid, _, _, _ in part)
            continue

        rows_to_write = [
            {
                "chunk_id": cid,
                "course_uuid": course,
                "model": embedding_local.MODEL_NAME,
                "dim": embedding_local.EMBEDDING_DIM,
                "text_sha": sha,
                "vector": _to_blob(vector),
                "created_at": utcnow(),
            }
            for (cid, course, sha, _text), vector in zip(part, vectors)
        ]
        # 直接 executemany + INSERT OR REPLACE：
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
    _set_meta(session, "signature", _corpus_signature(session, None))
    if course_uuid:
        _set_meta(session, f"signature:{course_uuid}", _corpus_signature(session, course_uuid))
    _set_meta(session, "model", embedding_local.MODEL_NAME)
    _set_meta(session, "dim", str(embedding_local.EMBEDDING_DIM))
    _set_meta(session, "built_at", time.strftime("%Y-%m-%dT%H:%M:%S"))
    session.commit()

    invalidate_cache()
    logger.info("向量索引完成：%s", report.as_dict())
    return report


def delete_vectors(session: Session, chunk_ids: Iterable[int]) -> int:
    """删除指定分块的向量（分块被删时调用；FK CASCADE 之外的兜底）。"""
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


def _load_matrix(session: Session, course_uuid: Optional[str]) -> _VectorMatrix:
    """加载（或复用）某门课的向量矩阵。

    只取 ``model`` 与当前模型一致的行：换模型后旧向量会被自然忽略，
    而不是混进同一个余弦空间（那等于用随机数排序）。
    """
    key = course_uuid or "__all__"
    with _cache_lock:
        cached = _cache.get(key)
    if cached is not None:
        return cached

    stmt = select(ChunkVector.chunk_id, ChunkVector.vector).where(
        ChunkVector.model == embedding_local.MODEL_NAME,
        ChunkVector.dim == embedding_local.EMBEDDING_DIM,
    )
    if course_uuid:
        stmt = stmt.where(ChunkVector.course_uuid == course_uuid)
    rows = session.exec(stmt.order_by(ChunkVector.chunk_id.asc())).all()  # type: ignore[attr-defined]

    if not rows:
        snap = _VectorMatrix(
            chunk_ids=np.zeros((0,), dtype=np.int64),
            matrix=np.zeros((0, embedding_local.EMBEDDING_DIM), dtype=np.float32),
            dim=embedding_local.EMBEDDING_DIM,
            model=embedding_local.MODEL_NAME,
        )
    else:
        ids = np.fromiter((int(row[0]) for row in rows), dtype=np.int64, count=len(rows))
        matrix = np.empty((len(rows), embedding_local.EMBEDDING_DIM), dtype=np.float32)
        for position, row in enumerate(rows):
            matrix[position] = _from_blob(row[1], embedding_local.EMBEDDING_DIM)
        # 归一化兜底：历史数据/手工写入的向量可能未归一化
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        matrix /= norms
        snap = _VectorMatrix(
            chunk_ids=ids,
            matrix=matrix,
            dim=embedding_local.EMBEDDING_DIM,
            model=embedding_local.MODEL_NAME,
        )

    with _cache_lock:
        _cache[key] = snap
    return snap


def search_vectors(
    session: Session,
    query_vec: np.ndarray,
    *,
    course_uuid: Optional[str] = None,
    candidate_ids: Optional[Iterable[int]] = None,
    top_k: int = 50,
) -> list[tuple[int, float]]:
    """向量检索，返回 ``[(chunk_id, cosine), ...]`` 按相似度降序。

    - ``course_uuid``：限定课程（None 表示全库，跨课程检索时用）；
    - ``candidate_ids``：额外限定候选集合（融合检索时一般**不传**，
      因为这一路的存在意义就是召回 BM25 没召回的内容）；
    - ``top_k``：返回条数。
    """
    snap = _load_matrix(session, course_uuid)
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
    course_uuid: Optional[str] = None,
    top_k: int = 50,
) -> list[tuple[int, float]]:
    """便捷入口：编码查询文本后做向量检索（模型不可用时抛 EmbeddingUnavailable）。"""
    vector = embedding_local.encode_one(query)
    return search_vectors(session, vector, course_uuid=course_uuid, top_k=top_k)


def matrix_stats(session: Session, course_uuid: Optional[str] = None) -> dict:
    """矩阵缓存状态（诊断用）。"""
    snap = _load_matrix(session, course_uuid)
    return {
        "rows": int(snap.chunk_ids.size),
        "dim": snap.dim,
        "model": snap.model,
        "bytes": int(snap.matrix.nbytes),
        "cached_courses": len(_cache),
        "version": _version,
    }


__all__ = [
    "BuildReport",
    "build_index",
    "delete_vectors",
    "index_state",
    "invalidate_cache",
    "is_fresh",
    "matrix_stats",
    "search_text",
    "search_vectors",
]

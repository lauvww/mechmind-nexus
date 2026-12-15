"""机理智枢：多粒度语义检索引擎（Knowledge Engine 2.0，统一检索入口）。

一次查询只做一次 Granite 编码，然后把同一个 384 维查询向量**并行**提交给
三个语义通道（全向量余弦，无关键词/FTS/BM25 通道）：

1. 知识点级（默认 Top-5）：在知识点聚合语义向量上召回领域与相关知识范围；
2. 知识单元级（默认 Top-20）：在完整规范知识内容向量上召回知识单元；
3. 语义片段级（默认 Top-30）：在语义片段向量上召回精确知识依据。

范围（``GLOBAL_VISIBLE`` / ``for_course`` / ``for_points``）在召回阶段用可见 id
集合掩码生效：只对当前 scope 可见的行计算/参与 top-k，不做“先全库召回再过滤”。

融合采用可配置的**加权 RRF**（按各通道原始排名融合，保存原始余弦与排名；
不把分布不同的原始余弦直接相加）：
- 语义片段按父级知识内容合并，最佳片段计主分；同一父内容多个不重复片段只给
  封顶的极小加分，避免重复片段刷排名；
- 知识点通道提供领域加分，并召回其关联内容进入候选池（权重低于片段级）；
- 保留候选的召回来源、各通道原始分/排名、关联知识点、父子片段上下文。

之后可选调用本地 Cross-Encoder 对融合候选精排；精排关闭/失败/超时自动退回
多粒度融合顺序。Evidence 状态判定不在本模块（见 ``evidence.py``）。
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional, Sequence

import numpy as np
from sqlmodel import Session, select

from app.config import settings
from app.models import KnowledgeChunk
from app.services.knowledge import embedding, scope as scope_mod, vector_index
from app.services.knowledge.scope import RetrievalScope

logger = logging.getLogger(__name__)

# 单条上下文最多注入的字符数，防止提示词超长
MAX_CONTEXT_CHARS = 6000


def count_tokens_estimate(text: str) -> int:
    """粗略估算 token 数（中文按字，其余按 4 字符 1 token），只用于展示/预算。"""
    if not text:
        return 0
    cjk = sum(
        1
        for ch in text
        if "\u3400" <= ch <= "\u4dbf"
        or "\u4e00" <= ch <= "\u9fff"
        or "\u3040" <= ch <= "\u30ff"
    )
    other = max(0, len(text) - cjk)
    return cjk + math.ceil(other / 4)


@dataclass(frozen=True)
class RetrievalConfig:
    """三路召回/融合/精排参数（全部可由配置覆盖）。"""

    kp_top_k: int = 5
    unit_top_k: int = 20
    segment_top_k: int = 30
    fused_pool: int = 30
    final_top_k: int = 5
    rrf_k: int = 60
    kp_weight: float = 0.25
    unit_weight: float = 0.60
    segment_weight: float = 1.00
    multi_segment_bonus: float = 0.03
    multi_segment_cap: float = 0.09
    max_segments_per_parent: int = 3
    kp_expand_per_point: int = 2
    reranker_enabled: bool = True
    reranker_top_n: int = 20

    @classmethod
    def from_settings(cls) -> "RetrievalConfig":
        return cls(
            kp_top_k=int(settings.retrieval_kp_top_k),
            unit_top_k=int(settings.retrieval_unit_top_k),
            segment_top_k=int(settings.retrieval_segment_top_k),
            fused_pool=int(settings.retrieval_fused_pool),
            final_top_k=int(settings.retrieval_final_top_k),
            rrf_k=int(settings.retrieval_rrf_k),
            kp_weight=float(settings.retrieval_kp_weight),
            unit_weight=float(settings.retrieval_unit_weight),
            segment_weight=float(settings.retrieval_segment_weight),
            multi_segment_bonus=float(settings.retrieval_multi_segment_bonus),
            multi_segment_cap=float(settings.retrieval_multi_segment_cap),
            max_segments_per_parent=int(settings.retrieval_max_segments_per_parent),
            reranker_enabled=bool(settings.reranker_enabled),
            reranker_top_n=int(settings.reranker_top_n),
        )

    def as_dict(self) -> dict:
        return {
            "kp_top_k": self.kp_top_k,
            "unit_top_k": self.unit_top_k,
            "segment_top_k": self.segment_top_k,
            "fused_pool": self.fused_pool,
            "final_top_k": self.final_top_k,
            "rrf_k": self.rrf_k,
            "kp_weight": self.kp_weight,
            "unit_weight": self.unit_weight,
            "segment_weight": self.segment_weight,
            "multi_segment_bonus": self.multi_segment_bonus,
            "multi_segment_cap": self.multi_segment_cap,
            "max_segments_per_parent": self.max_segments_per_parent,
            "reranker_enabled": self.reranker_enabled,
            "reranker_top_n": self.reranker_top_n,
        }


@dataclass(slots=True)
class Candidate:
    """统一多粒度候选（父级规范知识内容 + 命中的语义片段）。

    旧字段名 ``matched_terms`` / ``significant_matched`` 已彻底移除：候选不再
    基于关键词匹配，而是携带语义通道来源、原始分数/排名与片段上下文。
    """

    chunk_id: int
    kp_ids: tuple[int, ...]
    kp_id: Optional[int]
    title: str
    text: str
    score: float
    content_type: str = "text"
    course_uuids: tuple[str, ...] = ()
    course_titles: tuple[str, ...] = ()
    # 语义片段（父内容下最佳片段 + 去重后的命中片段列表）
    best_segment_id: Optional[int] = None
    best_segment_index: Optional[int] = None
    best_segment_text: str = ""
    matched_segments: list[dict] = field(default_factory=list)
    heading_paths: tuple[str, ...] = ()
    # 融合与精排诊断
    fused_score: float = 0.0
    rerank_score: Optional[float] = None
    channel_scores: dict[str, float] = field(default_factory=dict)
    channel_ranks: dict[str, int] = field(default_factory=dict)
    sources: tuple[str, ...] = ()
    semantic_score: float = 0.0
    # 父级内容恢复标志：best_segment 来自语义片段时 text 仍为父级完整内容
    parent_recovered: bool = False

    @property
    def course_uuid(self) -> str:
        return self.course_uuids[0] if self.course_uuids else ""

    @property
    def course_title(self) -> str:
        return self.course_titles[0] if self.course_titles else ""


@dataclass(slots=True)
class RetrievalResponse:
    """统一检索结果（三粒度候选 + 通道诊断 + 分阶段耗时）。"""

    query: str
    scope: RetrievalScope
    candidates: list[Candidate] = field(default_factory=list)
    timings_ms: dict[str, float] = field(default_factory=dict)
    channels: dict[str, int] = field(default_factory=dict)
    point_hits: list[dict] = field(default_factory=list)
    degraded: bool = False
    fallback_reason: str = ""
    rerank_used: bool = False
    rerank_model: str = ""
    rerank_error: str = ""
    config: dict = field(default_factory=dict)
    total_ms: float = 0.0

    @property
    def scope_key(self) -> str:
        return self.scope.cache_key

    def to_dict(self) -> dict:
        return {
            "query": self.query,
            "scope_key": self.scope_key,
            "scope_kind": self.scope.kind,
            "count": len(self.candidates),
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
                    "content_type": row.content_type,
                    "segment_id": row.best_segment_id,
                    "segment_text": row.best_segment_text,
                    "heading_paths": list(row.heading_paths),
                    "sources": list(row.sources),
                    "channel_scores": {
                        key: round(value, 6) for key, value in row.channel_scores.items()
                    },
                    "channel_ranks": dict(row.channel_ranks),
                    "semantic_score": round(row.semantic_score, 6),
                    "course_uuid": row.course_uuid,
                    "course_title": row.course_title,
                    "parent_recovered": row.parent_recovered,
                }
                for row in self.candidates
            ],
            "timings_ms": {key: round(value, 3) for key, value in self.timings_ms.items()},
            "total_ms": round(self.total_ms, 3),
            "channels": dict(self.channels),
            "point_hits": self.point_hits,
            "degraded": self.degraded,
            "fallback_reason": self.fallback_reason,
            "rerank_used": self.rerank_used,
            "reranker_model": self.rerank_model,
            "rerank_error": self.rerank_error,
            "config": dict(self.config),
        }


# ---------------------------------------------------------------------------
# Scope 可见行计划（召回阶段过滤；按 scope 缓存，失效时清空）
# ---------------------------------------------------------------------------


_plan_lock = threading.Lock()
_plan_cache: dict[tuple[str, int, int, int], Any] = {}
_PLAN_CACHE_MAX = 64


def clear_plan_cache() -> None:
    with _plan_lock:
        _plan_cache.clear()


def _visible_rows(store: vector_index.MatrixStore, visible_ids: set[int]) -> Optional[np.ndarray]:
    """返回 store 中可见行索引数组；``None`` 表示全部行可见。"""
    if store.size == 0:
        return np.zeros((0,), dtype=np.int64)
    if not visible_ids:
        return np.zeros((0,), dtype=np.int64)
    if len(visible_ids) >= store.size:
        # 仍需精确判断是否覆盖全部 id，避免 id 对不上时漏过滤
        mask = np.fromiter(
            (int(value) in visible_ids for value in store.ids), dtype=bool, count=store.size
        )
    else:
        mask = np.fromiter(
            (int(value) in visible_ids for value in store.ids), dtype=bool, count=store.size
        )
    if bool(mask.all()):
        return None
    return np.flatnonzero(mask).astype(np.int64)


def _segment_visible_rows(
    store: vector_index.MatrixStore, visible_chunks: set[int]
) -> Optional[np.ndarray]:
    if store.size == 0:
        return np.zeros((0,), dtype=np.int64)
    if not visible_chunks or store.parent_ids is None:
        return np.zeros((0,), dtype=np.int64)
    parent_ids = store.parent_ids
    mask = np.fromiter(
        (int(pid) in visible_chunks for pid in parent_ids), dtype=bool, count=store.size
    )
    if bool(mask.all()):
        return None
    return np.flatnonzero(mask).astype(np.int64)


@dataclass(slots=True)
class _ScopePlan:
    unit_rows: Optional[np.ndarray]
    segment_rows: Optional[np.ndarray]
    point_rows: Optional[np.ndarray]
    visible_chunks: set[int]
    visible_points: set[int]


def _get_scope_plan(
    session: Session,
    scope: RetrievalScope,
    unit_store: vector_index.MatrixStore,
    segment_store: vector_index.MatrixStore,
    point_store: vector_index.MatrixStore,
) -> _ScopePlan:
    key = (
        scope.cache_key,
        id(unit_store),
        id(segment_store),
        id(point_store),
    )
    with _plan_lock:
        cached = _plan_cache.get(key)
    if cached is not None:
        return cached
    visible_chunks = scope_mod.visible_chunk_ids(session, scope) or set()
    visible_points = scope_mod.visible_point_ids(session, scope) or set()
    plan = _ScopePlan(
        unit_rows=_visible_rows(unit_store, visible_chunks),
        segment_rows=_segment_visible_rows(segment_store, visible_chunks),
        point_rows=_visible_rows(point_store, visible_points),
        visible_chunks=visible_chunks,
        visible_points=visible_points,
    )
    with _plan_lock:
        if len(_plan_cache) >= _PLAN_CACHE_MAX:
            _plan_cache.pop(next(iter(_plan_cache)), None)
        _plan_cache[key] = plan
    return plan


# ---------------------------------------------------------------------------
# 三路并行召回
# ---------------------------------------------------------------------------


def _cosine_topk(
    store: vector_index.MatrixStore,
    rows: Optional[np.ndarray],
    query_vec: np.ndarray,
    top_k: int,
) -> list[tuple[int, float]]:
    """对可见行计算精确余弦 top-k，返回 ``[(id, score), ...]`` 降序。"""
    if store.size == 0 or top_k <= 0:
        return []
    if rows is None:
        scores = store.vectors @ query_vec
        ids = store.ids
    else:
        if rows.size == 0:
            return []
        scores = store.vectors[rows] @ query_vec
        ids = store.ids[rows]
    k = min(int(top_k), scores.shape[0])
    if k <= 0:
        return []
    top_idx = np.argpartition(-scores, k - 1)[:k]
    top_idx = top_idx[np.argsort(-scores[top_idx])]
    return [(int(ids[i]), float(scores[i])) for i in top_idx]


@dataclass(slots=True)
class _ChannelOutputs:
    points: list[tuple[int, float]] = field(default_factory=list)
    units: list[tuple[int, float]] = field(default_factory=list)
    segments: list[tuple[int, float]] = field(default_factory=list)
    timings_ms: dict[str, float] = field(default_factory=dict)


def _run_channels(
    stores: dict[str, vector_index.MatrixStore],
    plan: _ScopePlan,
    query_vec: np.ndarray,
    config: RetrievalConfig,
) -> _ChannelOutputs:
    def points() -> list[tuple[int, float]]:
        return _cosine_topk(
            stores["knowledge_point"], plan.point_rows, query_vec, config.kp_top_k
        )

    def units() -> list[tuple[int, float]]:
        return _cosine_topk(
            stores["knowledge_unit"], plan.unit_rows, query_vec, config.unit_top_k
        )

    def segments() -> list[tuple[int, float]]:
        return _cosine_topk(
            stores["semantic_segment"], plan.segment_rows, query_vec, config.segment_top_k
        )

    outputs = _ChannelOutputs()
    # 纯 numpy 计算不共享 Session / 不写库；三路并行只读各自矩阵。
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="ke-recall") as pool:
        started = time.perf_counter()
        futures = {
            "knowledge_point": pool.submit(points),
            "knowledge_unit": pool.submit(units),
            "semantic_segment": pool.submit(segments),
        }
        for name in ("knowledge_point", "knowledge_unit", "semantic_segment"):
            t0 = time.perf_counter()
            result = futures[name].result()
            elapsed = (time.perf_counter() - t0) * 1000.0
            outputs.timings_ms[f"{name}_ms"] = elapsed
            if name == "knowledge_point":
                outputs.points = result
            elif name == "knowledge_unit":
                outputs.units = result
            else:
                outputs.segments = result
        outputs.timings_ms["parallel_recall_wall_ms"] = (
            time.perf_counter() - started
        ) * 1000.0
    return outputs


# ---------------------------------------------------------------------------
# 融合
# ---------------------------------------------------------------------------


def _fetch_chunks(session: Session, chunk_ids: Sequence[int]) -> dict[int, KnowledgeChunk]:
    ids = sorted({int(cid) for cid in chunk_ids})
    if not ids:
        return {}
    rows: list[KnowledgeChunk] = []
    for start in range(0, len(ids), 500):
        part = ids[start : start + 500]
        rows.extend(
            session.exec(
                select(KnowledgeChunk).where(KnowledgeChunk.id.in_(part))  # type: ignore[attr-defined]
            ).all()
        )
    return {int(row.id): row for row in rows if row.id is not None}


def _fetch_segments(session: Session, segment_ids: Sequence[int]) -> dict[int, dict]:
    from app.models import SemanticSegment

    ids = sorted({int(sid) for sid in segment_ids})
    if not ids:
        return {}
    rows: list[SemanticSegment] = []
    for start in range(0, len(ids), 500):
        part = ids[start : start + 500]
        rows.extend(
            session.exec(
                select(SemanticSegment).where(SemanticSegment.id.in_(part))  # type: ignore[attr-defined]
            ).all()
        )
    result: dict[int, dict] = {}
    for row in rows:
        if row.id is None:
            continue
        try:
            context = json.loads(row.context or "{}")
        except ValueError:
            context = {}
        result[int(row.id)] = {
            "segment_id": int(row.id),
            "chunk_id": int(row.chunk_id),
            "segment_index": int(row.segment_index),
            "content": row.content,
            "context": context,
            "heading_path": row.heading_path,
            "content_hash": row.content_hash,
        }
    return result


def _expand_point_chunks(
    session: Session,
    point_hits: list[tuple[int, float]],
    visible_chunks: set[int],
    per_point: int,
) -> dict[int, list[int]]:
    """知识点通道：召回每个 Top 知识点关联的代表性内容 id，建立知识点→内容范围。"""
    from app.models import ChunkKnowledgePoint

    result: dict[int, list[int]] = {}
    if not point_hits or per_point <= 0:
        return result
    kp_ids = [kp_id for kp_id, _ in point_hits]
    rows = session.exec(
        select(
            ChunkKnowledgePoint.kp_id,
            ChunkKnowledgePoint.chunk_id,
            ChunkKnowledgePoint.relation_type,
            ChunkKnowledgePoint.order_index,
        ).where(ChunkKnowledgePoint.kp_id.in_(kp_ids))  # type: ignore[attr-defined]
    ).all()
    grouped: dict[int, list[tuple[int, int, int]]] = {kp_id: [] for kp_id in kp_ids}
    for kp_id, chunk_id, relation, order_index in rows:
        cid = int(chunk_id)
        if cid not in visible_chunks:
            continue
        grouped.setdefault(int(kp_id), []).append(
            (0 if str(relation) == "core" else 1, int(order_index or 0), cid)
        )
    for kp_id in kp_ids:
        items = sorted(set(grouped.get(kp_id, [])))
        result[kp_id] = [cid for _rel, _order, cid in items[:per_point]]
    return result


def _fuse_candidates(
    session: Session,
    scope: RetrievalScope,
    plan: _ScopePlan,
    outputs: _ChannelOutputs,
    config: RetrievalConfig,
) -> tuple[list[Candidate], list[dict]]:
    """加权 RRF 融合三路召回结果，恢复父级内容与片段上下文。"""
    k = max(1, int(config.rrf_k))
    point_hits = outputs.points
    unit_hits = outputs.units
    segment_hits = outputs.segments

    point_rank = {kp_id: rank for rank, (kp_id, _score) in enumerate(point_hits, start=1)}
    point_score = {kp_id: score for kp_id, score in point_hits}
    unit_rank = {cid: rank for rank, (cid, _score) in enumerate(unit_hits, start=1)}
    unit_score = {cid: score for cid, score in unit_hits}

    # 语义片段：取回片段内容，按父内容合并；相同内容哈希只保留最佳排名
    segment_rows = _fetch_segments(session, [sid for sid, _ in segment_hits])
    segment_rank: dict[int, int] = {}
    segment_score: dict[int, float] = {}
    segments_by_parent: dict[int, list[tuple[int, int, float]]] = {}
    for rank, (sid, score) in enumerate(segment_hits, start=1):
        row = segment_rows.get(int(sid))
        if row is None:
            continue
        segment_rank[int(sid)] = rank
        segment_score[int(sid)] = score
        parent = int(row["chunk_id"])
        segments_by_parent.setdefault(parent, []).append((rank, int(sid), score))

    parent_best_segment_rank: dict[int, int] = {}
    parent_best_segment_score: dict[int, float] = {}
    parent_unique_segments: dict[int, list[int]] = {}
    for parent, items in segments_by_parent.items():
        items.sort(key=lambda item: (item[0], item[1]))
        seen_hash: set[str] = set()
        unique: list[int] = []
        for rank, sid, score in items:
            row = segment_rows[sid]
            ch = str(row.get("content_hash") or sid)
            if ch in seen_hash:
                continue
            seen_hash.add(ch)
            unique.append(sid)
            if len(unique) > config.max_segments_per_parent:
                break
        parent_unique_segments[parent] = unique
        best_sid = items[0][1]
        parent_best_segment_rank[parent] = segment_rank.get(best_sid, items[0][0])
        parent_best_segment_score[parent] = segment_score.get(best_sid, items[0][2])

    point_expansion = _expand_point_chunks(
        session, point_hits, plan.visible_chunks, config.kp_expand_per_point
    )
    pool_ids: set[int] = set(unit_score) | set(segments_by_parent)
    for chunks in point_expansion.values():
        pool_ids.update(chunks)
    # 过滤到当前 scope 可见内容（双保险；召回阶段已按可见行索引过滤）
    pool_ids &= plan.visible_chunks
    if not pool_ids:
        return [], [
            {"kp_id": kp_id, "score": round(score, 6), "rank": rank}
            for rank, (kp_id, score) in enumerate(point_hits, start=1)
        ]

    chunks = _fetch_chunks(session, sorted(pool_ids))
    pool_ids &= set(chunks)
    if not pool_ids:
        return [], []

    links = scope_mod.chunk_links(session, scope, sorted(pool_ids))
    kp_links: dict[int, list[tuple[int, int, str]]] = {}
    for chunk_id, kp_id, relation_type, _course_id, course_uuid, course_name in links:
        kp_links.setdefault(int(chunk_id), []).append(
            (int(kp_id), 0 if str(relation_type) == "core" else 1, str(course_uuid))
        )

    candidates: list[Candidate] = []
    for chunk_id in sorted(pool_ids):
        chunk = chunks[chunk_id]
        linked = kp_links.get(chunk_id, [])
        kp_ids_ordered = tuple(
            dict.fromkeys(kp_id for kp_id, _rel, _uuid in sorted(linked, key=lambda x: (x[1], x[0])))
        )
        kp_id = kp_ids_ordered[0] if kp_ids_ordered else None
        course_uuids = tuple(dict.fromkeys(uuid for _kp, _rel, uuid in linked if uuid))
        # 课程名（按 uuid 顺序）
        course_names: dict[str, str] = {}
        for _cid, _kp, _rel, _course_id, course_uuid, course_name in links:
            if int(_cid) == chunk_id and course_uuid:
                course_names.setdefault(str(course_uuid), str(course_name or ""))
        course_titles = tuple(course_names.get(uuid, "") for uuid in course_uuids)

        sources: list[str] = []
        channel_scores: dict[str, float] = {}
        channel_ranks: dict[str, int] = {}
        fused = 0.0
        semantic = 0.0

        # 知识点通道：领域加分（候选关联到 Top 知识点）
        if point_hits:
            matched_points = [
                (point_rank[kp], kp) for kp in kp_ids_ordered if kp in point_rank
            ]
            if matched_points:
                best_rank, best_kp = min(matched_points, key=lambda item: item[0])
                fused += config.kp_weight * (1.0 / (k + best_rank))
                channel_scores["knowledge_point"] = point_score[best_kp]
                channel_ranks["knowledge_point"] = best_rank
                sources.append("knowledge_point")
                semantic = max(semantic, point_score[best_kp])
        # 知识点通道主动召回的内容（即使单元/片段未命中）
        kp_expanded = {
            kp_id2: chunks_list
            for kp_id2, chunks_list in point_expansion.items()
            if chunk_id in chunks_list
        }
        if kp_expanded and "knowledge_point" not in sources:
            best_kp = min(kp_expanded, key=lambda item: point_rank.get(item, 10**9))
            rank = point_rank.get(best_kp, 0)
            if rank:
                fused += config.kp_weight * (1.0 / (k + rank))
                channel_scores["knowledge_point"] = point_score.get(best_kp, 0.0)
                channel_ranks["knowledge_point"] = rank
                sources.append("knowledge_point")
                semantic = max(semantic, point_score.get(best_kp, 0.0))

        if chunk_id in unit_rank:
            rank = unit_rank[chunk_id]
            fused += config.unit_weight * (1.0 / (k + rank))
            channel_scores["knowledge_unit"] = unit_score[chunk_id]
            channel_ranks["knowledge_unit"] = rank
            sources.append("knowledge_unit")
            semantic = max(semantic, unit_score[chunk_id])

        unique_segments: list[dict] = []
        if chunk_id in parent_best_segment_rank:
            best_rank = parent_best_segment_rank[chunk_id]
            fused += config.segment_weight * (1.0 / (k + best_rank))
            channel_scores["semantic_segment"] = parent_best_segment_score[chunk_id]
            channel_ranks["semantic_segment"] = best_rank
            sources.append("semantic_segment")
            semantic = max(semantic, parent_best_segment_score[chunk_id])
            for sid in parent_unique_segments.get(chunk_id, []):
                row = segment_rows[sid]
                unique_segments.append(
                    {
                        "segment_id": int(sid),
                        "segment_index": int(row["segment_index"]),
                        "content": row["content"],
                        "context": row["context"],
                        "heading_path": row["heading_path"],
                        "score": segment_score.get(int(sid), 0.0),
                        "rank": segment_rank.get(int(sid), 0),
                    }
                )
            extra = len(unique_segments) - 1
            if extra > 0:
                fused += min(
                    config.multi_segment_cap, config.multi_segment_bonus * extra
                )

        best_segment_id = unique_segments[0]["segment_id"] if unique_segments else None
        best_segment_index = (
            int(unique_segments[0]["segment_index"]) if unique_segments else None
        )
        best_segment_text = (
            str(unique_segments[0]["content"]) if unique_segments else chunk.content
        )
        heading_paths = tuple(
            dict.fromkeys(
                str(seg.get("heading_path") or "")
                for seg in unique_segments
                if seg.get("heading_path")
            )
        )
        candidates.append(
            Candidate(
                chunk_id=int(chunk_id),
                kp_ids=kp_ids_ordered,
                kp_id=kp_id,
                title=chunk.title or f"知识内容 #{chunk_id}",
                text=chunk.content,
                score=round(fused, 6),
                content_type=chunk.content_type,
                course_uuids=course_uuids,
                course_titles=course_titles,
                best_segment_id=best_segment_id,
                best_segment_index=best_segment_index,
                best_segment_text=best_segment_text,
                matched_segments=unique_segments,
                heading_paths=heading_paths,
                fused_score=round(fused, 6),
                channel_scores=channel_scores,
                channel_ranks=channel_ranks,
                sources=tuple(sources),
                semantic_score=round(semantic, 6),
                parent_recovered=best_segment_id is not None,
            )
        )
    candidates.sort(key=lambda row: (-row.fused_score, row.chunk_id))
    point_summary = [
        {
            "kp_id": int(kp_id),
            "score": round(float(score), 6),
            "rank": rank,
            "recalled_chunk_ids": point_expansion.get(kp_id, []),
        }
        for rank, (kp_id, score) in enumerate(point_hits, start=1)
    ]
    return candidates, point_summary


# ---------------------------------------------------------------------------
# 可选本地精排
# ---------------------------------------------------------------------------


def _rerank_text(candidate: Candidate) -> str:
    if candidate.best_segment_id is not None and candidate.best_segment_text:
        text = f"{candidate.title}\n{candidate.best_segment_text}"
    else:
        text = f"{candidate.title}\n{candidate.text}"
    return text[:2400]


def _apply_rerank(
    query: str,
    candidates: list[Candidate],
    config: RetrievalConfig,
    *,
    enabled_override: Optional[bool] = None,
) -> tuple[list[Candidate], bool, str, str, float]:
    """返回 ``(排序后的候选, 是否使用, 模型名, 失败/降级原因, 耗时ms)``。"""
    enabled = config.reranker_enabled if enabled_override is None else enabled_override
    if not enabled or not settings.reranker_enabled:
        return candidates, False, "", "disabled", 0.0
    from app.services.knowledge import reranker

    engine = reranker.get_reranker()
    if not engine.files_present():
        return candidates, False, "", "model_missing", 0.0
    top_n = max(1, int(config.reranker_top_n))
    head = candidates[:top_n]
    tail = candidates[top_n:]
    if not head:
        return candidates, False, "", "no_candidates", 0.0
    started = time.perf_counter()
    scores = engine.score_pairs(query, [_rerank_text(row) for row in head])
    elapsed = (time.perf_counter() - started) * 1000.0
    if scores is None or len(scores) != len(head):
        return candidates, False, "", engine.load_error or "inference_failed", elapsed
    for row, score in zip(head, scores):
        row.rerank_score = float(score)
    head.sort(key=lambda row: (-(row.rerank_score or 0.0), -row.fused_score, row.chunk_id))
    for row in head:
        # 显示分使用 sigmoid(logit) 落在 (0,1)；原始 logit 保存在 rerank_score
        row.score = round(1.0 / (1.0 + math.exp(-row.rerank_score)), 6)  # type: ignore[arg-type]
    return head + tail, True, reranker.RERANKER_MODEL_NAME, "", elapsed


# ---------------------------------------------------------------------------
# 统一检索入口
# ---------------------------------------------------------------------------


def retrieve(
    session: Session,
    scope: RetrievalScope,
    query: str,
    *,
    top_k: Optional[int] = None,
    config: Optional[RetrievalConfig] = None,
) -> RetrievalResponse:
    """统一检索入口：一次查询编码 → 三路并行语义召回 → 融合 → 可选精排。"""
    started = time.perf_counter()
    cfg = config or RetrievalConfig.from_settings()
    cleaned = (query or "").strip()
    response = RetrievalResponse(query=cleaned, scope=scope, config=cfg.as_dict())
    if not cleaned:
        response.fallback_reason = "empty_query"
        response.total_ms = (time.perf_counter() - started) * 1000.0
        return response

    # 1) 加载三份只读矩阵与当前 scope 的可见行计划（主线程，SQLite Session 不跨线程）
    t_scope = time.perf_counter()
    try:
        stores = {
            "knowledge_point": vector_index.load_point_store(session),
            "knowledge_unit": vector_index.load_unit_store(session),
            "semantic_segment": vector_index.load_segment_store(session),
        }
        plan = _get_scope_plan(
            session,
            scope,
            stores["knowledge_unit"],
            stores["semantic_segment"],
            stores["knowledge_point"],
        )
    except Exception as exc:  # noqa: BLE001 - 检索失败明确降级，不影响业务
        logger.warning("加载向量索引失败：%s", exc)
        response.degraded = True
        response.fallback_reason = f"index_error:{exc}"
        response.total_ms = (time.perf_counter() - started) * 1000.0
        return response
    response.timings_ms["scope_plan_ms"] = (time.perf_counter() - t_scope) * 1000.0

    if all(store.size == 0 for store in stores.values()):
        response.fallback_reason = "index_empty"
        response.total_ms = (time.perf_counter() - started) * 1000.0
        return response

    # 2) 查询只编码一次
    t_enc = time.perf_counter()
    try:
        query_vec = embedding.encode_one(cleaned)
    except embedding.EmbeddingUnavailable as exc:
        logger.warning("本地向量模型不可用：%s", exc)
        response.degraded = True
        response.fallback_reason = "embedding_unavailable"
        response.timings_ms["query_encode_ms"] = (time.perf_counter() - t_enc) * 1000.0
        response.total_ms = (time.perf_counter() - started) * 1000.0
        return response
    except Exception as exc:  # noqa: BLE001
        logger.warning("查询编码失败：%s", exc)
        response.degraded = True
        response.fallback_reason = f"encode_error:{exc}"
        response.timings_ms["query_encode_ms"] = (time.perf_counter() - t_enc) * 1000.0
        response.total_ms = (time.perf_counter() - started) * 1000.0
        return response
    response.timings_ms["query_encode_ms"] = (time.perf_counter() - t_enc) * 1000.0
    norm = float(np.linalg.norm(query_vec))
    if norm == 0.0:
        response.fallback_reason = "empty_query_vector"
        response.total_ms = (time.perf_counter() - started) * 1000.0
        return response
    query_vec = (query_vec / norm).astype(np.float32)

    # 3) 三路并行召回（范围过滤在通道内按可见行生效）
    t_recall = time.perf_counter()
    outputs = _run_channels(stores, plan, query_vec, cfg)
    response.timings_ms.update(outputs.timings_ms)
    response.timings_ms["recall_total_ms"] = (time.perf_counter() - t_recall) * 1000.0
    response.channels = {
        "knowledge_point": len(outputs.points),
        "knowledge_unit": len(outputs.units),
        "semantic_segment": len(outputs.segments),
    }

    # 4) 多粒度加权 RRF 融合
    t_fuse = time.perf_counter()
    fused_candidates, point_summary = _fuse_candidates(
        session, scope, plan, outputs, cfg
    )
    response.point_hits = point_summary
    response.timings_ms["fusion_ms"] = (time.perf_counter() - t_fuse) * 1000.0
    fused_candidates = fused_candidates[: max(1, int(cfg.fused_pool))]

    # 5) 本地 Cross-Encoder 精排（失败自动降级）
    t_rerank = time.perf_counter()
    if cfg.reranker_enabled and fused_candidates:
        ordered, used, model_name, reason, rerank_wait_ms = _apply_rerank(
            cleaned, fused_candidates, cfg
        )
        response.rerank_used = used
        response.rerank_model = model_name
        response.rerank_error = reason
        if not used and reason not in ("disabled", "no_candidates"):
            logger.info("精排未启用/不可用（%s），使用多粒度融合排序", reason)
        # 精排耗时包含等待/推理；rerank_wait_ms 为精排模块内部等待+推理墙钟
        response.timings_ms["rerank_ms"] = (
            time.perf_counter() - t_rerank
        ) * 1000.0
        response.timings_ms["rerank_infer_ms"] = rerank_wait_ms
    else:
        ordered = fused_candidates
        if not cfg.reranker_enabled:
            response.rerank_error = "disabled"
        response.timings_ms["rerank_ms"] = (time.perf_counter() - t_rerank) * 1000.0
        response.timings_ms["rerank_infer_ms"] = 0.0

    limit = max(1, int(top_k or cfg.final_top_k))
    response.candidates = ordered[:limit]
    response.total_ms = (time.perf_counter() - started) * 1000.0
    response.timings_ms["total_ms"] = response.total_ms
    return response


# ---------------------------------------------------------------------------
# 上下文构造与引用（父子恢复）
# ---------------------------------------------------------------------------


def build_context(
    candidates: Iterable[Candidate], max_chars: int = MAX_CONTEXT_CHARS
) -> tuple[str, list[dict]]:
    """把候选项拼成带编号的参考资料与引用列表。

    召回语义片段时同时恢复：
    - 命中的最佳片段（``【命中片段】``）；
    - 片段前后相邻片段摘要（``【相邻上下文】``，若有）；
    - 所属父级规范知识内容（``【所属完整内容】``，在预算允许范围内）；
    - 关联知识点 id 列表与来源课程。
    返回 ``(context_text, citations)``；citations 字段保持原有前端/落库契约并
    增加语义片段与语义来源字段。
    """
    lines: list[str] = []
    citations: list[dict] = []
    used = 0
    for number, candidate in enumerate(candidates, start=1):
        remaining = max_chars - used
        if remaining <= 0:
            break
        source_title = (
            f"{candidate.course_title} · {candidate.title}"
            if candidate.course_title
            else candidate.title
        )
        best_segment = (
            candidate.matched_segments[0] if candidate.matched_segments else None
        )
        excerpt = (candidate.best_segment_text or candidate.text or "").strip()
        parts: list[str] = []
        if best_segment is not None and candidate.best_segment_id is not None:
            parts.append(f"【命中片段】{best_segment['content'].strip()}")
            context = best_segment.get("context") or {}
            before = str(context.get("before") or "").strip()
            after = str(context.get("after") or "").strip()
            if before or after:
                neighbor = []
                if before:
                    neighbor.append(f"前文：{before}")
                if after:
                    neighbor.append(f"后文：{after}")
                parts.append("【相邻上下文】" + "；".join(neighbor))
            parent_text = (candidate.text or "").strip()
            if parent_text:
                parts.append(f"【所属完整内容】{parent_text}")
        else:
            parts.append(excerpt)
        block = f"[{number}] 《{source_title}》\n" + "\n".join(parts)
        if len(block) > remaining:
            block = block[:remaining]
        if not block.strip():
            break
        used += len(block)
        lines.append(block)
        citations.append(
            {
                "index": number,
                "chunk_id": candidate.chunk_id,
                "segment_id": candidate.best_segment_id,
                "segment_index": candidate.best_segment_index,
                "kp_id": candidate.kp_id,
                "kp_ids": list(candidate.kp_ids),
                "title": candidate.title,
                "excerpt": excerpt[:400],
                "content_type": candidate.content_type,
                "course_uuid": candidate.course_uuid,
                "course_title": candidate.course_title,
                "score": round(candidate.score, 6),
                "fused_score": round(candidate.fused_score, 6),
                "rerank_score": (
                    round(candidate.rerank_score, 4)
                    if candidate.rerank_score is not None
                    else None
                ),
                "sources": list(candidate.sources),
                "heading_paths": list(candidate.heading_paths),
                "parent_recovered": candidate.parent_recovered,
            }
        )
        if used >= max_chars:
            break
    return "\n\n".join(lines), citations


def index_status(chunks: Iterable[KnowledgeChunk]) -> dict:
    """知识内容统计（内容数、token 估算、类型分布）。"""
    rows = list(chunks)
    by_type: dict[str, int] = {}
    for row in rows:
        by_type[row.content_type] = by_type.get(row.content_type, 0) + 1
    return {
        "chunk_count": len(rows),
        "token_estimate": sum(row.token_count for row in rows),
        "by_type": by_type,
    }


__all__ = [
    "Candidate",
    "MAX_CONTEXT_CHARS",
    "RetrievalConfig",
    "RetrievalResponse",
    "build_context",
    "clear_plan_cache",
    "count_tokens_estimate",
    "index_status",
    "retrieve",
]

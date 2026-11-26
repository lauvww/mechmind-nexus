"""机理智枢：两路召回融合（BM25 ∪ 向量）+ 依据判定的信号计算。

为什么不是"BM25 召回后再用向量重排"（旧 ``_vector_rerank`` 的做法）：
重排只能改变 BM25 已经召回的那几十条的顺序。实测的失败案例
「齿轮的失效形式有哪些」里，正确答案与一段试题列表词面高度重叠、
BM25 把试题列表排在第 1；而真正的语义近邻即使 BM25 完全没召回，
也会被向量这一路独立捞出来。所以必须**两路各自召回，再融合**。

融合方式：**加权分数**（生产）+ **跨语言保位**（补偿）::

    score      = ALPHA · (bm25_raw / 本批最高) + BETA · cosine
    display    = score                      # 0~1，前端"匹配度"
    order      = reserve_cross_lingual_slot(...)   # 中文查询时外文块保第 5 位

为什么是加权分数而不是 RRF
--------------------------
文献里 RRF 更稳，但**在这份语料上实测更差**：RRF 把"只在词面命中"的中文块
和"只在语义命中"的英文块看得同样重（都只是"某一路的第 N 名"），
结果库外问题更容易撞到勉强相关的块——库外拒答 25/30，加权分数是 27/30。
所以保留加权分数融合。

必须记一笔的测量事故
--------------------
最初判断"RRF 更好"的扫描是**错的**：它在 `search_hybrid` 已经按旧公式
截断到 50 条之后才重新排序，等于在错误的候选集上比大小。
在完整并集上重跑后结论反转。**任何融合方式的比较都必须在并集上做**
（`search_hybrid` 的 `fusion=` 参数就是为此保留的 A/B 开关）。

加权分数融合的结构性缺陷（也是保位机制存在的原因）
--------------------------------------------------
中文查询、英文资料作答时，英文块的 BM25 分恒为 0，融合分上限只有
``β·cos ≈ 0.6×0.85 ≈ 0.51``；而一个只在词面相关的中文块能拿
``0.4×1.0 + 0.6×0.83 ≈ 0.90``。于是英文资料永远排在中文字面命中之后：
实测 10 条探针里进 top5 的只有 1/10。`CROSS_LINGUAL_SLOTS` 给外文块
留第 5 名后升到 6/10，其余指标全部不变。

判定用的是**余弦绝对值**（``Candidate.cosine``），不是融合分：
融合分以本批最高分归一化，top1 恒为 1.0，不能用来判断"有没有依据"
（旧代码就踩过这个坑：综合分恒 ≥0.5，0.35 的阈值拦不住任何候选）。

降级：本地模型不可用 → 返回 None，调用方退回纯 BM25；
本地向量索引为空 → 同样返回 None（不能拿"没有向量的课程"去融合）。
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass
from typing import Optional

import numpy as np
from sqlmodel import Session

from app.services import embedding_local, retrieval, vector_index

logger = logging.getLogger(__name__)

# 汉字检测（跨语言判定用）
_CJK_SEARCH = re.compile(r"[\u4e00-\u9fff]")

# 每一路各自召回的条数（任务书要求 50）
RECALL_K = 50

# 加权分数融合参数（生产使用）。由 scripts/calibrate_evidence.py --scan
# 的 fusion_ab 在 30 条库内 + 30 条库外 + 10 组同义问法 + 10 条跨语言探针上
# 与 RRF 做过 A/B：
#   加权分数 α=0.40 → 库外拒答 27/30、章节 90%、必含词 100%、试题类 top1 23%
#   RRF K=10 α=0.60 → 库外拒答 25/30、章节 90%、必含词 100%、试题类 top1 27%
# RRF 在真库上**没有收益**（早期扫描显示有收益，是因为它在被旧公式截断的
# 50 条里重排序，属于测量错误）。所以保留加权分数融合。
ALPHA = 0.40  # BM25 那一路的权重
BETA = 0.60  # 向量那一路的权重
# RRF 参数（仅 A/B 对照用）
RRF_ALPHA = 0.60
RRF_K = 10

# 跨语言"保位"：中文查询时，如果语义上最像的外文块没进前 5 名，
# 就把占第 5 名的那条往后挤一位，把外文块放到第 5 名（**不是第 1 名**）。
# 为什么需要：加权分数融合里外文块的 BM25 分恒为 0，只能拿 β·cos ≈ 0.51，
# 而中文词面命中的块能拿 α·1.0 + β·0.83 ≈ 0.90，于是外文资料在 top5 里
# 只有 1/10。留第 5 位后升到 6/10，且库内放行/库外拒答/口语化/章节/必含词
# **全部不变**（实测见 _BENCHMARK.md §6）。
# 为什么不放第 1 位：试过，章节命中率从 90% 掉到 83%——外文块的融合分
# 天然偏低，它确实不值得排第一，只需要"能进上下文"。
CROSS_LINGUAL_SLOTS = 1
# 保位落点（第几名）。与 tutor 的 top_k=5 对齐，保证真的送达 LLM。
CROSS_LINGUAL_WINDOW = 5

# 判定"外文块"的汉字占比阈值：英文教材分块里可能夹少量中文标题（0~4%），
# 中文分块普遍在 30% 以上（全库中文分块汉字占比中位数 0.72）。


@dataclass(slots=True)
class VectorStats:
    """一次查询在整个课程上的余弦分布（用于多信号判定）。"""

    top1: float = 0.0
    top5_avg: float = 0.0
    mean: float = 0.0
    std: float = 0.0
    rows: int = 0

    @property
    def margin(self) -> float:
        """top1 与 top5 均值之差："有明确答案" vs "一片模糊"。"""
        return round(self.top1 - self.top5_avg, 4)

    @property
    def z(self) -> float:
        """top1 相对整体分布的标准分。"""
        return round((self.top1 - self.mean) / self.std, 3) if self.std > 1e-6 else 0.0


def _stats_from_scores(scores: np.ndarray) -> VectorStats:
    if scores.size == 0:
        return VectorStats()
    ordered = np.sort(scores)[::-1]
    top = ordered[:5]
    return VectorStats(
        top1=float(ordered[0]),
        top5_avg=float(top.mean()),
        mean=float(scores.mean()),
        std=float(scores.std()),
        rows=int(scores.size),
    )


def vector_scores(
    session: Session, query: str, course_uuid: str
) -> tuple[list[tuple[int, float]], VectorStats] | None:
    """向量召回 + 全库余弦分布统计。

    返回 ``(顶 K 命中, 统计)``；模型/索引不可用时返回 None（调用方降级）。
    """
    try:
        snap = vector_index._load_matrix(session, course_uuid)  # noqa: SLF001
    except Exception as exc:  # noqa: BLE001 - 读索引失败也不能让检索挂掉
        logger.warning("读取向量矩阵失败，退回 BM25：%s", exc)
        return None
    if snap.chunk_ids.size == 0:
        return None

    # 先确认这门课真有向量，再载入模型编码。
    # 顺序很重要：反过来会让"没建索引的课程"每次查询都白白载入 400MB 模型
    # （测试环境与刚部署完的服务都会踩到）。
    try:
        query_vec = embedding_local.encode_one(query)
    except embedding_local.EmbeddingUnavailable as exc:
        logger.info("向量检索不可用，退回 BM25：%s", exc)
        return None

    norm = float(np.linalg.norm(query_vec))
    if norm == 0.0:
        return None
    scores = snap.matrix @ (query_vec / norm)
    stats = _stats_from_scores(scores)

    k = min(RECALL_K, scores.shape[0])
    top_idx = np.argpartition(-scores, k - 1)[:k]
    top_idx = top_idx[np.argsort(-scores[top_idx])]
    hits = [(int(snap.chunk_ids[i]), float(scores[i])) for i in top_idx]
    return hits, stats


def global_unseen_share(index, query: str) -> float:
    """查询里"整库一次都没出现"的词项占的 IDF 权重比例。

    与 :func:`retrieval.weighted_coverage` 的 ``unseen_share`` 不同：那个是
    **针对单个候选分块**算的（词在该块里有没有），这里只用整库 df，与候选无关。
    为什么需要它：中文查英文资料时，候选分块里一个中文词都没有，候选级的
    覆盖率与未登录率都会顶到极值，无法用来判断"这门课到底有没有这个主题"；
    而语料级 df 会告诉我们「硬度」「洛氏」「淬透性」这些中文术语在中文资料里
    出现过，只是答案在英文段落里。
    """
    units = retrieval.content_units(query)
    if not units:
        return 0.0
    total = 0.0
    seen = 0.0
    for unit in units:
        df = index.doc_freq.get(unit, 0)
        weight = math.log(1.0 + len(index.chunks) / (df + 1.0))
        total += weight
        if df > 0:
            seen += weight
    if total <= 0:
        return 0.0
    return round(1.0 - seen / total, 4)


def is_cross_lingual(query: str, top_text: str) -> bool:
    """查询含中文、而排名第一的分块几乎不含中文 → 属于跨语言检索。

    阈值取 5% 汉字占比：英文教材分块里可能夹少量中文标题（0~4%），
    中文分块则普遍在 30% 以上（实测全库中文分块的汉字占比中位数 0.72）。
    """
    if not _CJK_SEARCH.search(query or ""):
        return False
    if not top_text:
        return False
    cjk = len(_CJK_SEARCH.findall(top_text))
    return cjk / max(1, len(top_text)) < 0.05


def search_hybrid(
    session: Session,
    course_uuid: str,
    query: str,
    *,
    top_k: int = retrieval.DEFAULT_TOP_K,
    scope_kp_ids: Optional[set[int]] = None,
    fusion: str = "score",
    alpha: Optional[float] = None,
    rrf_k: Optional[int] = None,
) -> Optional[list[retrieval.Candidate]]:
    """两路召回融合。返回 None 表示"本地向量不可用，请退回 BM25"。

    ``fusion`` / ``alpha`` / ``rrf_k`` 只给标定脚本做 A/B 用，生产用默认值
    （加权分数融合）。注意两种融合都必须能在**完整并集**上排序：早期版本的
    权重扫描是在已经被截断的 50 条里重排序，结论严重失真（见 _BENCHMARK.md §4）。

    与纯 BM25 的差异：
    1. BM25 与向量各取 top-50 求并集（不是交集：任一路找到的都要保留）；
    2. 融合分 = ALPHA × 归一化 BM25 + BETA × 余弦；
    3. 中文查询时，若结果里存在"外文块"而它没进前 ``CROSS_LINGUAL_SLOTS`` 名，
       给它留一个位置（见 :func:`reserve_cross_lingual_slot`）；
    4. 每个候选都带上词法诊断字段（覆盖率/稀有词命中）与余弦，
       供 :func:`retrieval.has_evidence` 做多信号判定。
    """
    query_terms = retrieval.tokenize(query)
    if not query_terms:
        return []
    if retrieval._is_numeric_query(retrieval.content_units(query)):  # noqa: SLF001
        return []

    index = retrieval._load_index(session, course_uuid)  # noqa: SLF001
    if not index.chunks:
        return []

    bm25_scores = [float(score) for score in index.bm25.get_scores(query_terms)]
    order = sorted(range(len(index.chunks)), key=lambda i: bm25_scores[i], reverse=True)

    scoped_positions: Optional[set[int]] = None
    if scope_kp_ids:
        scoped_positions = {
            position
            for position, chunk in enumerate(index.chunks)
            if chunk.kp_id in scope_kp_ids
        }
        if not scoped_positions:
            scoped_positions = None

    # --- 路 1：BM25 top-50 -------------------------------------------------
    def _bm25_pool() -> list[int]:
        rows = [
            position
            for position in order
            if bm25_scores[position] > 0
            and (scoped_positions is None or position in scoped_positions)
        ]
        if not rows and scoped_positions is not None:
            # 范围内一条都没命中才退回全课程（与 retrieval.search 一致）
            rows = [position for position in order if bm25_scores[position] > 0]
        return rows[:RECALL_K]

    bm25_pool = _bm25_pool()

    # --- 路 2：向量 top-50 ------------------------------------------------
    vector = vector_scores(session, query, course_uuid)
    if vector is None:
        return None
    vector_hits, stats = vector

    by_chunk_id = {chunk.id: position for position, chunk in enumerate(index.chunks)}
    position_cosine: dict[int, float] = {}
    for chunk_id, cosine in vector_hits:
        position = by_chunk_id.get(chunk_id)
        if position is None:
            continue  # 向量行对应的分块已不在本课程（脏数据），跳过
        if scoped_positions is not None and position not in scoped_positions:
            continue
        position_cosine[position] = cosine

    union = list(dict.fromkeys(bm25_pool + list(position_cosine)))
    if not union:
        return []

    # RRF 名次：两路各自从 1 开始排。没被某一路召回的候选，该路名次记为
    # "无穷大"（用一个大常数代替），而不是像分数融合那样给它 0 分——
    # 这正是让"中文问、英文资料答"能排上来的原因（英文块的 BM25 分恒为 0）。
    bm25_rank = {position: rank for rank, position in enumerate(bm25_pool, start=1)}
    vector_pool = list(position_cosine)
    vector_rank = {position: rank for rank, position in enumerate(vector_pool, start=1)}
    missing_rank = 10**6

    max_bm25 = max((bm25_scores[position] for position in union), default=0.0) or 1.0
    total_chunks = len(index.chunks)
    query_units = retrieval.content_units(query)
    required_coverage = (
        retrieval.MIN_COVERAGE_SHORT
        if len(query_units) <= retrieval.MIN_COVERAGE_SHORT_UNITS
        else retrieval.MIN_COVERAGE
    )
    query_set = set(query_terms)
    significant_query = {
        term
        for term in query_set
        if retrieval._is_significant(term) and term not in retrieval._STOP_BIGRAMS  # noqa: SLF001
    }
    # 整库视角的两个信号，与候选无关，只算一次
    unseen_global = global_unseen_share(index, query)
    # 查询里**语料中确实存在**的词项（df>0）：跨语言时这些是判断"这门课有没有
    # 这个主题"的唯一可靠依据，因为候选分块本身是英文的、一个中文词都不含。
    seen_units = [unit for unit in query_units if index.doc_freq.get(unit, 0) > 0]
    top_hit_text = ""
    if vector_hits:
        top_position = by_chunk_id.get(vector_hits[0][0])
        if top_position is not None:
            top_hit_text = index.chunks[top_position].text
    cross = is_cross_lingual(query, top_hit_text)
    # 候选级 unseen_share 在跨语言场景下必然接近 1（候选里没有中文词可命中），
    # 对判定没有意义，用整库视角替代，避免把"中文问英文资料"一律判死。
    unseen_for_decision = unseen_global

    candidates: list[retrieval.Candidate] = []
    for position in union:
        chunk = index.chunks[position]
        document = index.documents.get(chunk.document_id) or {}
        chunk_set = set(chunk.bm25_terms)
        cosine = position_cosine.get(position, 0.0)
        bm25_raw = bm25_scores[position]
        bm25_norm = bm25_raw / max_bm25 if max_bm25 > 0 else 0.0
        alpha_used = ALPHA if alpha is None else alpha
        k_used = RRF_K if rrf_k is None else rrf_k
        if fusion == "rrf":
            # RRF：只用名次，不用分数。两路都没召回的不可能进 union，所以两项
            # 至少有一个是有效名次。
            fused = (RRF_ALPHA if alpha is None else alpha_used) / (
                k_used + bm25_rank.get(position, missing_rank)
            ) + (1.0 - (RRF_ALPHA if alpha is None else alpha_used)) / (
                k_used + vector_rank.get(position, missing_rank)
            )
            display = min(1.0, fused * (k_used + 1))
        else:
            fused = alpha_used * bm25_norm + (1.0 - alpha_used) * max(0.0, cosine)
            # 加权分数融合的 display 直接用 fused（本身就是 0~1）
            display = min(1.0, max(0.0, fused))

        weighted, rare_matched, unseen_share = retrieval.weighted_coverage(
            query, chunk_set, index.doc_freq, total_chunks
        )
        # 只看"语料里存在"的词项被本块覆盖了多少：
        # 分子分母都剔掉 df=0 的词，否则「硬度测试的方法」这类中文查英文的
        # 提问会因为"英文块里没有中文词"永远得 0，无法与真正跑题的提问区分。
        seen_cov = (
            round(len([unit for unit in seen_units if unit in chunk_set]) / len(seen_units), 4)
            if seen_units
            else 0.0
        )
        candidates.append(
            retrieval.Candidate(
                chunk_id=chunk.id,
                document_id=chunk.document_id,
                kp_id=chunk.kp_id,
                title=document.get("title") or f"资料 #{chunk.document_id}",
                text=chunk.text,
                score=round(display, 6),
                matched_terms=len(query_set.intersection(chunk_set)),
                significant_matched=len(significant_query.intersection(chunk_set)),
                coverage=round(retrieval.char_coverage(query, chunk_set), 4),
                weighted_coverage=weighted,
                rare_matched=rare_matched,
                required_coverage=required_coverage,
                # 判定用整库未登录率；候选级那个仍保留在诊断字段里
                unseen_share=unseen_for_decision,
                source_type=document.get("source_type", ""),
                license=document.get("license", ""),
                cosine=round(cosine, 4),
                bm25_raw=round(bm25_raw, 4),
                bm25_norm=round(bm25_norm, 4),
                cosine_top1=round(stats.top1, 4),
                cosine_top5=round(stats.top5_avg, 4),
                cosine_mean=round(stats.mean, 4),
                cosine_std=round(stats.std, 4),
                global_unseen=unseen_global,
                cross_lingual=cross,
                seen_coverage=seen_cov,
            )
        )

    candidates.sort(key=lambda row: row.score, reverse=True)
    ordered = reserve_cross_lingual_slot(candidates, query)
    return ordered[: max(top_k, RECALL_K)]


def _is_foreign_text(text: str) -> bool:
    """汉字占比 <5% → 视为外文块（与 :func:`is_cross_lingual` 同阈值）。"""
    if not text:
        return False
    return len(_CJK_SEARCH.findall(text)) / max(1, len(text)) < 0.05


def reserve_cross_lingual_slot(
    candidates: list[retrieval.Candidate],
    query: str,
    slots: int = CROSS_LINGUAL_SLOTS,
    window: int = CROSS_LINGUAL_WINDOW,
) -> list[retrieval.Candidate]:
    """中文查询时给"语义最像的外文块"留窗口内的**最后一个**名额。

    只在同时满足以下条件时生效：
    1. 查询含中文；
    2. ``slots > 0``；
    3. 候选池里存在外文块（汉字占比 <5%）；
    4. 语义最高的那个外文块**没进**前 ``window`` 名。

    插到第 ``window`` 位（不是第 1 位）。这一点必须说清楚：外文块的融合分
    天然偏低（BM25 分恒为 0），它确实不值得排第一——把它顶到 top1 会让
    章节命中率从 90% 掉到 83%（实测）。但要让它**进得了上下文**，
    否则中文每次提问都读不到英文资料。

    被挤掉的是第 ``window`` 名那条（往后挪一位），它仍在完整列表里。
    """
    if slots <= 0 or not _CJK_SEARCH.search(query or ""):
        return candidates
    if len(candidates) <= window:
        return candidates
    head = candidates[:window]
    if any(_is_foreign_text(row.text) for row in head):
        return candidates

    foreign = [row for row in candidates[window:] if _is_foreign_text(row.text)]
    if not foreign:
        return candidates
    chosen = max(foreign, key=lambda row: row.cosine)
    position = candidates.index(chosen)
    # 插到第 window 位（0-based window-1），原 window-1 那条及之后整体后移
    return (
        candidates[: window - 1]
        + [chosen]
        + candidates[window - 1 : position]
        + candidates[position + 1 :]
    )


def bm25_only(
    session: Session,
    course_uuid: str,
    query: str,
    *,
    top_k: int = retrieval.DEFAULT_TOP_K,
    scope_kp_ids: Optional[set[int]] = None,
) -> list[retrieval.Candidate]:
    """纯 BM25 路径（本地向量不可用时的降级），复用 retrieval 的旧实现。"""
    return retrieval.search(
        session,
        course_uuid,
        query,
        top_k=top_k,
        use_vector=False,
        scope_kp_ids=scope_kp_ids,
    )



__all__ = [
    "ALPHA",
    "BETA",
    "CROSS_LINGUAL_SLOTS",
    "CROSS_LINGUAL_WINDOW",
    "RECALL_K",
    "RRF_ALPHA",
    "RRF_K",
    "VectorStats",
    "bm25_only",
    "global_unseen_share",
    "is_cross_lingual",
    "reserve_cross_lingual_slot",
    "search_hybrid",
    "vector_scores",
]

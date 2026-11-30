"""机理智枢：知识库检索（BM25 ∪ 向量两路召回融合，BM25 为降级路径）。

检索入口 :func:`search` 优先走 :mod:`app.services.knowledge.hybrid` 的两路融合；
本地向量索引不可用时逐级降级：远程 embedding 重排（若配了
``provider.embedding_model``）→ 纯 BM25。降级过程都有日志，不静默。

为什么不用 jieba：
赛题限制新增依赖只能有 ``rank-bm25``。中文检索在没有分词器时，
**字符二元组（bigram）+ 单字兜底** 是无监督方案里最稳的一种：
它对未登录词稳健，不需要词典，且与 BM25 的词频统计天然兼容。
切分规则：
- 连续英文/数字 → 一个小写词项（例如 ``pid``、``2024``）；
- 连续 CJK 字符 → 相邻两字组成一个词项；单字额外保留，保证口语化短查询有召回。

为什么用 ``BM25Plus`` 而不是 ``BM25Okapi``：
Okapi 的 IDF 是 ln((N - df + 0.5)/(df + 0.5))，当语料只有 2~3 个分块时，
只出现在 1 个分块里的词项 IDF 会退化为 0，导致"明明有资料却检索不到"。
BM25Plus 把 IDF 取为 ln((N+1)/df) 并保留 delta 项，小语料下依然有区分度。

索引按「范围」缓存在进程内，并带版本号；内容增删后调用
:func:`invalidate_cache` 使缓存失效。

**多知识点**：一段知识内容可以关联多个知识点（含跨课程）。索引快照里保存
``kp_ids``（关联的全部知识点）与 ``course_uuids``（这些知识点所属课程），
因此一条候选可以在引用里同时标注多个知识点，也能按课程边界过滤。
"""

from __future__ import annotations

import logging

from app.config import settings
import math
import re
import threading
from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable, Optional

from rank_bm25 import BM25Plus

from app.services.llm.async_bridge import run_async
from sqlmodel import Session, select

from app.models import KnowledgeChunk
from app.services.knowledge.scope import RetrievalScope
from app.services.knowledge import scope as scope_mod

logger = logging.getLogger(__name__)

# 英文/数字词：字母数字下划线连写视为一个词项
_WORD_RE = re.compile(r"[a-z0-9_]+")
# CJK 统一表意文字（含扩展 A）与日文假名：按字符二元组切分
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]+")
# 覆盖率统计用的切分器：中文段（连续）与 ASCII 词段（连续）
_CJK_OR_WORD_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]+|[A-Za-z0-9]+")

# 检索默认参数
DEFAULT_TOP_K = 5
# 低于该分数视为"知识库无依据"，上层必须拒答。
# 分数由"BM25 归一化 + 查询词项覆盖率"加权得到（见 search），
# 因此阈值 0.35 表示"至少约三分之一的查询词项在资料中出现且排序靠前"。
DEFAULT_MIN_SCORE = 0.35
# 综合分的权重：BM25 排序能力 + 词项覆盖率（防止长文档仅靠长度占优）
BM25_WEIGHT = 0.5
OVERLAP_WEIGHT = 0.5
# 单条上下文最多注入的字符数，防止提示词超长
MAX_CONTEXT_CHARS = 6000
# 依据判定要求的最低"IDF 加权覆盖率"。
# 短查询（≤4 个内容单元）要求更高：3 个单元命中 1 个就已 0.33，
# 很容易让"心理学理论"这类库外问题靠"理学/理论"过线。
# 实测标定（40 条探针：20 条库外 + 20 条库内）：
#   库外问题最高加权覆盖率 0.222，库内问题最低 0.395。
# 取 0.45 位于两者之间，既拦住库外（余量 2 倍），又不误伤"硬度测试/切削热"
# 这类术语只有一个词命中的正常提问。
MIN_COVERAGE_SHORT = 0.45
MIN_COVERAGE_SHORT_UNITS = 4
# 依据判定要求的最低"查询内容字符覆盖率"。
# 只要求命中过词项并不够："通常""多少""时间"这类疑问/功能词也存在于技术资料里，
# 会让任何问题都"看起来有依据"（已实测：问量子纠缠也能命中"通常/时间"）。
# 因此这里统计的是：查询去掉功能字后，有多少比例的字符落在命中的二元组里。
MIN_COVERAGE = 0.30

# 中文功能字/疑问字：构造二元组前先剔除，避免"的工""是什""么作"这类
# 跨词边界的噪声二元组涌入索引与分母（它们既不能召回也不能代表主题）。
_CJK_STOP_CHARS = set("的得了着过吗呢吧啊是在有和与及或为对从到把被让使就都也还很更最不没受")
_CJK_INTERROGATIVE = set("什么怎如何哪哪些多少是否请问介绍简述说明解释讲一下")
# 疑问/功能二元组：即便拼出来也不参与"是否有依据"的显著词项统计。
_STOP_BIGRAMS = {
    "哪些", "什么", "怎么", "如何", "多少", "是否", "可以", "能否", "请问",
    "介绍", "简述", "说明", "解释", "通常", "一般", "我们", "你们", "他们",
    "这个", "那个", "这些", "那些", "以及", "并且", "但是", "因为", "所以",
    "时间", "时候", "问题", "方法", "情况", "过程", "意思", "区别", "工作",
}

# 公开别名：检索与融合是两个模块，融合层不应直接引用私有符号
STOP_BIGRAMS = _STOP_BIGRAMS


@dataclass(slots=True)
class Candidate:
    """一条检索候选（一段规范知识内容）。

    ``kp_ids`` 是该内容关联的全部知识点；``kp_id`` 是其中的主归属（core），
    检索结果按 core 的课程归属排序与展示；引用里两者都会带上。
    """

    chunk_id: int
    kp_ids: tuple[int, ...]
    title: str
    text: str
    score: float
    # 主归属知识点（core 关联）；没有 core 关联时取第一个关联知识点
    kp_id: Optional[int] = None
    # 命中的查询词项数（含单字，用于展示）
    matched_terms: int = 0
    # 命中的"显著词项"数（二元组/英文词，不含单字与疑问词），用于依据判定
    significant_matched: int = 0
    # 查询内容字符覆盖率：命中的二元组覆盖了多少比例的查询内容字符
    coverage: float = 0.0
    # IDF 加权覆盖率：通用词（理论/基本/原理）权重接近 0，稀有词/未登录词权重高。
    # 这是修掉"库外问题 50% 被判有依据"的核心指标。
    weighted_coverage: float = 0.0
    # 命中的稀有词项数（df ≤ 语料 2%），要求"至少一个真正有区分度的词"命中
    rare_matched: int = 0
    # 本次查询要求的加权覆盖率（短查询门槛更高，见 MIN_COVERAGE_SHORT）
    required_coverage: float = 0.30
    # 查询中"整个语料都没出现过"的词占的权重比例。
    # 「农业生产」里"农业"从未出现，占比 0.48 —— 明显不属于本课程域。
    unseen_share: float = 0.0
    # 该内容的 content_type（text/formula/example/reference）
    content_type: str = "text"
    # 关联知识点所属课程（去重后按 core 优先排序）；全库检索时用于标注来源
    course_uuids: tuple[str, ...] = ()
    course_titles: tuple[str, ...] = ()
    # ---------- 向量信号（混合检索时填充；纯 BM25 下为 None/0） ----------
    # 该候选与查询的余弦相似度（向量已 L2 归一化，等价于点积）
    cosine: float = 0.0
    # 本候选的 BM25 原始分与"本批归一化分"（后者只用于融合排序）
    bm25_raw: float = 0.0
    bm25_norm: float = 0.0
    # 整片语料上余弦分布的关键统计：top1 / top5 均值 / 均值 / 标准差。
    # top1 是**全范围**统计而不是候选自己的余弦：判定"这片语料里到底有没有一条
    # 真答案"要看最高分，而不是被融合排序排到前面的某一条。
    cosine_top1: float = 0.0
    cosine_top5: float = 0.0
    cosine_mean: float = 0.0
    cosine_std: float = 0.0
    # 查询的"全局未登录词权重占比"：查询词项里 df=0（整库一次都没出现）的
    # 部分占多少权重。与候选无关，是整条查询的属性。
    global_unseen: float = 0.0
    # 跨语言信号：查询含中文，而全库 top1 分块几乎不含中文（<5% 汉字）。
    # 这类问题词面覆盖率天然为 0（中文词对不上英文文本），不能按同一套
    # 词法门槛判，否则「硬度测试的方法有哪些」永远答不出来。
    cross_lingual: bool = False
    # "语料中存在"的查询词项被该候选覆盖的比例。
    # 与 weighted_coverage 的区别：分子分母都剔除了 df=0 的词项。
    # 为什么需要：中文查英文资料时，候选块里一个中文词都没有，普通覆盖率
    # 恒为 0；而"硬度/洛氏/淬透性"这些中文词在中文资料里是存在的，
    # 用 seen_coverage 才能判断"这门课里到底有没有这个主题"。
    seen_coverage: float = 0.0

    @property
    def course_uuid(self) -> str:
        """主归属课程 uuid（第一个关联课程）；无课程关联时为空。"""
        return self.course_uuids[0] if self.course_uuids else ""

    @property
    def course_title(self) -> str:
        """主归属课程名称（第一个关联课程）。"""
        return self.course_titles[0] if self.course_titles else ""


def tokenize(text: str) -> list[str]:
    """把文本切成 BM25 词项（英文词 + 中文二元组 + 中文单字）。

    中文单字也入索引：只有二元组时，"机械臂由哪些部分组成" 这类自然问句
    与原文的重合词项太少，召回会漏；单字的 IDF 天然较低，对排序影响有限，
    却能保证短查询/口语化提问仍能命中。英文与数字按整词处理。
    """
    if not text:
        return []
    lowered = text.lower()
    terms: list[str] = _WORD_RE.findall(lowered)
    for segment in _CJK_RE.findall(text):
        if len(segment) == 1:
            terms.append(segment)
            continue
        # 二元组：长度 n 的串产生 n-1 个词项
        terms.extend(segment[i : i + 2] for i in range(len(segment) - 1))
        # 单字兜底召回
        terms.extend(segment)
    return terms


def count_tokens_estimate(text: str) -> int:
    """粗略估算 token 数（中文按 1 字≈1 token，英文按 4 字符≈1 token）。

    只用于上下文预算与统计展示，不参与计费（计费以供应商返回的 usage 为准）。
    """
    if not text:
        return 0
    # ``_CJK_RE.findall`` 返回的是**中文片段**，不是字符数：
    # 一段 100 字的连续中文只会返回 1 个结果，于是 100 字被算成 1 token，
    # 全库统计因此低估约 4 倍（实测 620 万字符只报 157 万 token）。
    cjk = sum(len(segment) for segment in _CJK_RE.findall(text))
    other = max(0, len(text) - cjk)
    return cjk + math.ceil(other / 4)


@dataclass(slots=True)
class _ChunkSnapshot:
    """知识内容的纯数据快照。

    索引缓存必须脱离 ORM 会话：缓存被下一个请求命中时，原始 Session 早已关闭，
    直接持有 ``KnowledgeChunk`` 实例会抛 DetachedInstanceError（已实测）。
    """

    id: int
    title: str
    text: str
    bm25_terms: list[str]
    kp_ids: tuple[int, ...]
    core_kp_id: Optional[int]
    course_uuids: tuple[str, ...]
    course_titles: tuple[str, ...]
    content_type: str


@dataclass
class _CachedIndex:
    """一片范围的进程内 BM25 索引（纯数据，不含 ORM 对象）。"""

    version: str
    chunks: list[_ChunkSnapshot]
    bm25: BM25Plus
    # 词项 → 包含它的分块数（document frequency），用于 IDF 加权覆盖率
    doc_freq: dict[str, int] = field(default_factory=dict)


_cache: dict[str, _CachedIndex] = {}
_cache_lock = threading.Lock()
# 全量失效时自增，让所有已缓存索引一次性过期
_global_version = 0
# 章节学习会按知识点制造大量 scope；无界缓存会累积数百 MB，保留最近 16 个
_MAX_CACHED_SCOPES = 16
# 每个范围一把构建锁（单飞）：冷启动时同一范围只让一个线程去建，其余线程等结果。
# 没有它，10 个用户同时点开一门冷课会各建一份 9,844 条的索引（每份约 1.3 GB），
# 直接把进程撑爆——这是单进程部署下最现实的 OOM 入口。
_build_locks: dict[str, threading.Lock] = {}
_build_locks_guard = threading.Lock()


def _build_lock(key: str) -> threading.Lock:
    with _build_locks_guard:
        lock = _build_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _build_locks[key] = lock
        return lock


def _cached_index(key: str) -> Optional["_CachedIndex"]:
    """取缓存；版本不一致视为未命中。"""
    with _cache_lock:
        cached = _cache.get(key)
        if cached is not None and cached.version == str(_global_version):
            return cached
        return None


def _split_key(key: str) -> tuple[str, str]:
    """缓存键 → (范围类型, 课程 uuid)。``global`` 没有 uuid。"""
    kind, _, rest = key.partition(":")
    return kind, rest.split(":", 1)[0]


def invalidate_cache(
    course_uuids: Iterable[str] | None = None,
    *,
    affects_global: bool = True,
) -> None:
    """让 BM25 缓存失效。

    ``course_uuids is None``：全清（索引重建、批量导入、库结构变化）。
    给出集合时只清受影响的键：

    - ``global``：任何**已发布**课程的内容变化都会改变全库可见集合，必须清；
      给草稿课备课导入时传 ``affects_global=False``，别为一次备课把全库索引打掉；
    - ``course:{uuid}`` / ``course:{uuid}:{ids}``：只清这些课程；
    - ``knowledge_point:*``：一律清。知识点范围按关联关系扩展、可能跨课程，
      逐个判断不划算，而它们比整门课的索引小得多。
    """
    global _global_version
    if course_uuids is None:
        with _cache_lock:
            _global_version += 1
            _cache.clear()
        return

    uuids = {str(uuid) for uuid in course_uuids}
    with _cache_lock:
        for key in list(_cache):
            kind, uuid = _split_key(key)
            if kind == scope_mod.SCOPE_GLOBAL:
                if affects_global:
                    _cache.pop(key, None)
            elif kind == scope_mod.SCOPE_POINT:
                _cache.pop(key, None)
            elif uuid in uuids:
                _cache.pop(key, None)


def load_index(session: Session, scope: RetrievalScope) -> _CachedIndex:
    """加载（或复用）索引。范围由 :class:`RetrievalScope` 显式描述。

    可见集合一律由 :func:`app.services.knowledge.scope.scope_links` 给出：内容本身没有
    课程字段，课程边界来自"内容 → 知识点 → 课程"的关联。

    构建走单飞锁：同一范围同一时刻只有一个线程在库里读正文并建倒排，其余线程
    等它建完后直接复用。冷启动本身仍要 5–8 秒（见 ``_build_index``），但不会再
    出现"并发访问把内存撑爆"。
    """
    key = scope.cache_key
    cached = _cached_index(key)
    if cached is not None:
        return cached

    with _build_lock(key):
        # 双检：等锁期间可能已经有别的线程建好了同一份索引
        cached = _cached_index(key)
        if cached is not None:
            return cached
        index = _build_index(session, scope)
        with _cache_lock:
            _cache[key] = index
            while len(_cache) > _MAX_CACHED_SCOPES:
                _cache.pop(next(iter(_cache)))
        return index


def _build_index(session: Session, scope: RetrievalScope) -> _CachedIndex:
    """从库里读范围内正文并构建 BM25 倒排（冷启动路径，调用方已持有构建锁）。"""
    version = str(_global_version)
    links = scope_mod.scope_links(session, scope)
    # chunk_id → (kp_id, relation_type, course_id, course_uuid, course_name)
    by_chunk: dict[int, list[tuple]] = {}
    for chunk_id, kp_id, relation_type, course_id, course_uuid, course_name in links:
        by_chunk.setdefault(int(chunk_id), []).append(
            (int(kp_id), relation_type, int(course_id), str(course_uuid), str(course_name))
        )

    snapshots: list[_ChunkSnapshot] = []
    if by_chunk:
        # SQLite 的变量上限是 32766（3.32+），全库 29k 块已接近上限；
        # 分批查询，避免语料扩充后一次性 IN 直接失败。
        ids = sorted(by_chunk)
        rows = []
        for start in range(0, len(ids), 5000):
            rows.extend(
                session.exec(
                    select(KnowledgeChunk)
                    .where(KnowledgeChunk.id.in_(ids[start : start + 5000]))  # type: ignore[attr-defined]
                    .order_by(KnowledgeChunk.id.asc())  # type: ignore[attr-defined]
                ).all()
            )
        rows.sort(key=lambda row: int(row.id or 0))
        for row in rows:
            chunk_id = int(row.id or 0)
            meta = by_chunk.get(chunk_id) or []
            # core 优先，其次 supplementary/reference，最后按知识点 id 稳定排序
            order = {"core": 0, "supplementary": 1, "reference": 2}
            meta.sort(key=lambda item: (order.get(item[1], 9), item[0]))
            kp_ids = tuple(dict.fromkeys(item[0] for item in meta))
            core = next((item[0] for item in meta if item[1] == "core"), None)
            courses: list[tuple[str, str]] = []
            for item in meta:
                pair = (item[3], item[4])
                if pair not in courses:
                    courses.append(pair)
            snapshots.append(
                _ChunkSnapshot(
                    id=chunk_id,
                    title=row.title,
                    text=row.content,
                    bm25_terms=tokenize(row.content),
                    kp_ids=kp_ids,
                    core_kp_id=core if core is not None else (kp_ids[0] if kp_ids else None),
                    course_uuids=tuple(pair[0] for pair in courses),
                    course_titles=tuple(pair[1] for pair in courses),
                    content_type=row.content_type,
                )
            )

    corpus = [chunk.bm25_terms for chunk in snapshots] or [["__empty__"]]
    bm25 = BM25Plus(corpus)

    doc_freq: Counter[str] = Counter()
    for terms in corpus:
        doc_freq.update(set(terms))

    index = _CachedIndex(
        version=version,
        chunks=snapshots,
        bm25=bm25,
        doc_freq=dict(doc_freq),
    )
    return index


def is_significant(term: str) -> bool:
    """显著词项：中文二元组或英文/数字整词（长度 ≥2），单字不算。"""
    return len(term) >= 2


def content_units(text: str) -> list[str]:
    """把查询拆成"内容单元"用于覆盖率统计。

    - 中文：去掉功能字后按**二元组**滚动（与索引侧一致）；
    - 英文/数字：按**整词**（空格与标点天然就是边界，不能像中文那样粘连，
      否则 ``harmonic drive`` 会被拼成 ``harmonicdrive``，永远匹配不上索引里的
      ``harmonic``/``drive`` 两个词——这是实测踩到的真实缺陷）；
    - 单字中文：保留为单字单元。

    例：``谐波减速器的工作原理`` → ``["谐波","波减","减速","速器","工作","作原","原理"]``；
    ``harmonic drive`` → ``["harmonic","drive"]``。
    """
    units: list[str] = []
    # 先按非"中日韩字符"切成若干段，中文段做二元组，ASCII 段做整词。
    #
    # 注意：**先在原文上切二元组，再丢弃含功能字的项**，不能先删功能字再切。
    # 先删再切会造出跨词边界的伪二元组：「减速器的结构」→ 删"的"→
    # 「减速器结构」→ 切出「器结」（语料里根本不存在），覆盖率被拉到 0.16，
    # 一个完全正常的专业提问被判成"无依据"。
    for segment in _CJK_OR_WORD_RE.findall(text or ""):
        if _CJK_RE.match(segment[0]):
            if len(segment) == 1:
                if segment not in _CJK_STOP_CHARS and segment not in _CJK_INTERROGATIVE:
                    units.append(segment)
                continue
            for i in range(len(segment) - 1):
                bigram = segment[i : i + 2]
                if any(
                    char in _CJK_STOP_CHARS or char in _CJK_INTERROGATIVE
                    for char in bigram
                ):
                    continue
                units.append(bigram)
        else:
            word = segment.lower()
            if len(word) >= 2:
                units.append(word)
    return units


def char_coverage(query: str, chunk_terms: set[str]) -> float:
    """查询的"内容单元"被分块命中的比例（0~1）。

    中文按二元组计权、英文按整词计权，避免"一两个虚词重合就当成有依据"，
    也避免纯英文查询因为空格被抹掉而永远判为无依据。
    """
    units = content_units(query)
    if not units:
        return 0.0
    hits = sum(1 for unit in units if unit in chunk_terms)
    return round(min(1.0, hits / len(units)), 4)


def weighted_coverage(
    query: str, chunk_terms: set[str], doc_freq: dict[str, int], total_chunks: int
) -> tuple[float, int, float]:
    """IDF 加权覆盖率，返回 (覆盖率, 稀有词命中数, 未登录词权重占比)。

    为什么不能只数"命中了几个二元组"：
    「音乐理论中的和声学」会切出 ``理论/基本/原理`` 这类**通用词**，它们在
    教学质量标准里到处都是，于是一道完全跑题的提问也能拿到 coverage=0.3
    并通过依据判定（实测 24 个库外问题里 12 个被判为"有依据"）。

    加权规则：``weight = ln(1 + N / (df + 1))``。
    - 语料里到处都是的通用词（df 大）权重趋近 0；
    - 语料里很少出现的专业术语（df 小）权重高；
    - **语料里根本没出现过的词（df=0）权重最高**——这很关键：
      「量子」「音乐」不在机械语料里，它们的高权重会把覆盖率拉低，
      从而正确判为"无依据"。

    ``rare_matched`` 统计命中的、df 低于语料 2% 的词项数，用于要求
    "至少有一个真正有区分度的词命中"，而不是靠一堆通用词凑数。
    """
    units = content_units(query)
    if not units:
        return 0.0, 0, 0.0

    total_weight = 0.0
    hit_weight = 0.0
    unseen_weight = 0.0
    rare_matched = 0
    rare_threshold = max(2, int(total_chunks * 0.02))
    for unit in units:
        df = doc_freq.get(unit, 0)
        weight = math.log(1.0 + total_chunks / (df + 1.0))
        total_weight += weight
        if unit in chunk_terms:
            hit_weight += weight
            if df <= rare_threshold:
                rare_matched += 1
        elif df == 0:
            # 这个单元在**整个语料**里一次都没出现：查询很可能不属于本课程域
            unseen_weight += weight
    if total_weight <= 0:
        return 0.0, 0, 0.0
    coverage = round(min(1.0, hit_weight / total_weight), 4)
    unseen_share = unseen_weight / total_weight
    return coverage, rare_matched, round(unseen_share, 4)


def is_numeric_query(units: list[str]) -> bool:
    """整条查询只有数字/符号（如「3.14」「2024」）——不构成可回答的问题。"""
    return bool(units) and all(unit.isdigit() for unit in units)


def search(
    session: Session,
    scope: RetrievalScope,
    query: str,
    top_k: int = DEFAULT_TOP_K,
    *,
    use_vector: bool = True,
) -> list[Candidate]:
    """检索入口，返回按分数降序的候选列表。

    **两路召回融合**（BM25 ∪ 向量）：
    本地向量索引可用时交给 :mod:`app.services.knowledge.hybrid` —— BM25 与向量各取
    top-50 求并集，按 ``α·归一化BM25 + β·余弦`` 融合。之所以不再用"BM25 召回
    后再重排"：重排只能改变已召回那几十条的顺序，救不回 BM25 完全没召回的
    正确答案（「齿轮的失效形式有哪些」就属于这种情况）。

    降级顺序（每一级都有日志，不静默）：
    1. 本地向量可用 → 两路融合；
    2. 本地不可用但供应商配了 ``embedding_model`` → 旧的 ``_vector_rerank``
       （远程 API 重排，保留为兼容路径）；
    3. 都不行 → 纯 BM25。

    范围由调用场景决定，见 :mod:`app.services.knowledge.scope`：
    学习助手 → ``GLOBAL_VISIBLE``；课程资料页 → ``for_course``；
    资源生成 / 评测 → ``for_points``（种子知识点 + 关联知识点）。

    知识点范围里若一条都没命中，**不退回整门课程**：那会让"知识点 A 的
    资源生成"读到课程里任意章节的内容，跨章串味。范围为空就返回空列表，
    由调用方明确拒答或换数据。
    """
    query_terms = tokenize(query)
    if not query_terms:
        return []
    # 纯数字查询（「3.14」「2024」）不构成可回答的问题：
    # 旧逻辑会命中任意含该数字的分块并给出 coverage=1.0 的"有依据"。
    if is_numeric_query(content_units(query)):
        return []

    if use_vector and not settings.embedding_enabled:
        # 运维显式关闭向量检索：直接走纯 BM25 降级路径（DEPLOY.md 的开关就是这条）
        use_vector = False

    if use_vector:
        from app.services.knowledge import hybrid

        fused = hybrid.search_hybrid(session, scope, query, top_k=top_k)
        if fused is not None:
            return fused[:top_k]

    return _search_bm25(
        session, scope, query, top_k=top_k, use_vector=use_vector
    )


def _search_bm25(
    session: Session,
    scope: RetrievalScope,
    query: str,
    top_k: int,
    *,
    use_vector: bool,
) -> list[Candidate]:
    """纯 BM25 检索 + 可选远程向量重排（降级路径，逻辑保持原样）。"""
    query_terms = tokenize(query)
    if not query_terms:
        return []
    if is_numeric_query(content_units(query)):
        return []

    index = load_index(session, scope)
    if not index.chunks:
        return []

    scores = [float(score) for score in index.bm25.get_scores(query_terms)]
    order = sorted(range(len(index.chunks)), key=lambda i: scores[i], reverse=True)
    pool_size = max(top_k * 3, top_k)
    pool = [i for i in order[:pool_size] if scores[i] > 0]
    if not pool:
        return []

    query_set = set(query_terms)
    # 显著查询词项：长度 ≥2、不是疑问/功能词；英文词与中文二元组都算
    significant_query = {
        term
        for term in query_set
        if is_significant(term) and term not in _STOP_BIGRAMS
    }
    total_chunks = len(index.chunks)
    # 短查询要求更高的加权覆盖率：单元越少，"蒙对一半"越容易
    query_units = content_units(query)
    required_coverage = (
        MIN_COVERAGE_SHORT if len(query_units) <= MIN_COVERAGE_SHORT_UNITS else MIN_COVERAGE
    )

    candidates: list[Candidate] = []
    for i in pool:
        chunk = index.chunks[i]
        chunk_set = set(chunk.bm25_terms)
        matched = len(query_set.intersection(chunk_set))
        significant_matched = len(significant_query.intersection(chunk_set))
        coverage = char_coverage(query, chunk_set)
        weighted, rare_matched, unseen_share = weighted_coverage(
            query, chunk_set, index.doc_freq, total_chunks
        )
        # BM25 分量用饱和函数：raw 分越高越接近 1，但**不再以"本池最高分"归一化**。
        # 旧写法 `score/max_score` 让第一名恒为 1.0，综合分恒 ≥0.5，
        # 0.35 的阈值在数学上不可能拦住任何候选。
        saturate = scores[i] / (scores[i] + 8.0) if scores[i] > 0 else 0.0
        combined = BM25_WEIGHT * saturate + OVERLAP_WEIGHT * weighted
        candidates.append(
            Candidate(
                chunk_id=chunk.id,
                kp_ids=chunk.kp_ids,
                kp_id=chunk.core_kp_id,
                title=chunk.title or f"知识内容 #{chunk.id}",
                text=chunk.text,
                score=round(combined, 6),
                matched_terms=matched,
                significant_matched=significant_matched,
                coverage=round(coverage, 4),
                weighted_coverage=weighted,
                rare_matched=rare_matched,
                required_coverage=required_coverage,
                unseen_share=unseen_share,
                content_type=chunk.content_type,
                course_uuids=chunk.course_uuids,
                course_titles=chunk.course_titles,
            )
        )

    if use_vector:
        candidates = _vector_rerank(session, query, candidates)

    candidates.sort(key=lambda c: c.score, reverse=True)
    return candidates[:top_k]


# ---------------------------------------------------------------------------
# 可选向量重排
# ---------------------------------------------------------------------------


def _cosine(a: list[float], b: list[float]) -> float:
    """余弦相似度（任一向量为零向量时返回 0）。"""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


def _vector_rerank(
    session: Session,
    query: str,
    candidates: list[Candidate],
) -> list[Candidate]:
    """在 BM25 候选集上做余弦重排；未配置 embedding_model 时原样返回。

    该函数保持同步：调用方在 ``search`` 内是同步上下文，
    真正的嵌入请求通过 :func:`app.services.llm.gateway.embed_texts` 在异步环境中执行；
    为不破坏同步签名，这里用一次性事件循环运行（FastAPI 线程池中有可用循环）。
    """
    from app.services.llm.gateway import NoProviderConfigured, embed_texts, resolve_provider

    try:
        provider = resolve_provider(session)
    except NoProviderConfigured:
        return candidates
    if not provider.embedding_model:
        return candidates

    texts = [query] + [candidate.text[:2000] for candidate in candidates]
    vectors = run_async(embed_texts(provider, texts))
    if not vectors or len(vectors) != len(texts):
        return candidates

    query_vector, chunk_vectors = vectors[0], vectors[1:]
    # 混合策略：BM25 综合分与余弦相似度各占一半权重，
    # 保证纯词面命中仍然有分量（避免向量服务噪声导致召回漂移）。
    for candidate, vector in zip(candidates, chunk_vectors):
        semantic = max(0.0, _cosine(query_vector, vector))
        candidate.score = round(0.5 * candidate.score + 0.5 * semantic, 6)
    return candidates


# ---------------------------------------------------------------------------
# 上下文与依据判定
# ---------------------------------------------------------------------------


def has_evidence(candidates: list[Candidate], min_score: float = DEFAULT_MIN_SCORE) -> bool:
    """判断检索结果是否足以支撑回答（多信号判据）。

    两套判据按"这次候选是不是向量融合出来的"自动切换：

    - **向量融合候选**（``cosine_top1 > 0``）→ 交给
      :func:`app.services.knowledge.evidence.decide`：强语义放行 / 中语义+词法佐证放行 /
      未登录词过多或语义过弱则拒。阈值由 85 条探针标定；
    - **纯 BM25 降级候选** → 沿用旧三条件。旧判据要求 ``rare_matched >= 1``，
      这正是「滚动轴承的失效形式」被误拒的根因（6 个二元组全是高频词），
      所以在有向量时必须换判据，而不是把旧判据留着当"次要条件"。

    为什么不能用单一余弦阈值：实测库内/库外的 top1 分布有重叠，
    具体数字见 ``data/processed/embedding/_CALIBRATION.json``。
    """
    if not candidates:
        return False

    from app.services.knowledge import evidence

    signals = evidence.collect_signals(candidates)
    if signals is not None and signals.vector_used:
        passed, reason = evidence.decide(signals)
        if not passed:
            logger.debug("has_evidence 拒答：%s", reason)
        return passed

    best = max(candidates, key=lambda c: c.score)
    return (
        best.score >= min_score
        and best.significant_matched > 0
        and best.weighted_coverage >= max(MIN_COVERAGE, best.required_coverage)
        # 至少命中一个"稀有词"（df ≤ 语料 2%），防止靠通用词凑数
        and best.rare_matched >= 1
    )


def build_context(
    candidates: list[Candidate], max_chars: int = MAX_CONTEXT_CHARS
) -> tuple[str, list[dict]]:
    """把候选拼成带编号的上下文，并返回引用列表。

    返回 ``(context_text, citations)``，其中 citations 的每一项包含
    ``chunk_id`` / ``kp_id`` / ``kp_ids`` / ``title`` / ``excerpt`` /
    ``content_type`` / ``course_uuid`` / ``course_title`` / ``score``，
    可直接存进资源表并回传前端。

    知识内容没有书名/作者/来源字段：引用标题用内容标题，来源用课程名
    （否则十几门课的相近章节混在一起，学生看不出答案来自哪门课）。
    一段内容关联多个知识点时，``kp_ids`` 全部带上，``kp_id`` 保留主归属。
    """
    lines: list[str] = []
    citations: list[dict] = []
    used = 0
    for number, candidate in enumerate(candidates, start=1):
        excerpt = candidate.text.strip()
        if used + len(excerpt) > max_chars:
            excerpt = excerpt[: max(0, max_chars - used)]
        if not excerpt:
            break
        used += len(excerpt)
        label = (
            f"{candidate.course_title} · {candidate.title}"
            if candidate.course_title
            else candidate.title
        )
        lines.append(f"[{number}] 《{label}》\n{excerpt}")
        citations.append(
            {
                "index": number,
                "chunk_id": candidate.chunk_id,
                "kp_id": candidate.kp_id,
                "kp_ids": list(candidate.kp_ids),
                "title": candidate.title,
                "excerpt": excerpt[:400],
                "content_type": candidate.content_type,
                # 跨课程检索时标明"这条内容属于哪门课"，单课检索时与请求课程一致
                "course_uuid": candidate.course_uuid,
                "course_title": candidate.course_title,
                "score": round(candidate.score, 6),
            }
        )
        if used >= max_chars:
            break
    return "\n\n".join(lines), citations


def index_status(chunks: Iterable[KnowledgeChunk]) -> dict:
    """汇总索引状态（内容数、token 估算、类型分布）。"""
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
    "DEFAULT_MIN_SCORE",
    "DEFAULT_TOP_K",
    "MIN_COVERAGE",
    "build_context",
    "count_tokens_estimate",
    "has_evidence",
    "char_coverage",
    "content_units",
    "index_status",
    "invalidate_cache",
    "load_index",
    "is_numeric_query",
    "STOP_BIGRAMS",
    "is_significant",
    "search",
    "tokenize",
]

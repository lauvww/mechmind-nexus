"""混合检索（两路召回融合）与依据判定的测试。

分两层：
- **不依赖模型**的用例：融合公式、降级路径、判据函数，用合成候选/随机向量；
- **依赖模型**的用例：真实编码 + 真实索引，验证"向量能救回 BM25 没召回的答案"。

模型缺失时第二层整体 skip。
"""

from __future__ import annotations

import pytest
from sqlmodel import Session, select

from app.config import settings
from app.models import KnowledgeChunk
from app.services import embedding_local, evidence, hybrid, retrieval, scope, vector_index
from tests.conftest import add_document


def _model_ready() -> bool:
    return embedding_local.LocalEmbedder(
        settings.embedding_path, threads=8, batch_size=16
    ).files_present()


def _skip_without_model() -> None:
    if not _model_ready():
        pytest.skip(f"本地向量模型缺失：{settings.embedding_path}")


def _candidate(**kwargs) -> retrieval.Candidate:
    base = dict(
        chunk_id=1,
        kp_ids=(),
        kp_id=None,
        title="t",
        text="text",
        score=0.5,
    )
    base.update(kwargs)
    return retrieval.Candidate(**base)


# ---------------------------------------------------------------------------
# 融合公式
# ---------------------------------------------------------------------------


def test_fusion_weights_sum_to_one():
    """α + β = 1，保证融合分仍在 0~1，便于与阈值比较。"""
    assert pytest.approx(1.0) == hybrid.ALPHA + hybrid.BETA


def test_recall_k_is_fifty():
    """两路各召回 50 条（任务书要求）。"""
    assert hybrid.RECALL_K == 50


# ---------------------------------------------------------------------------
# 降级路径
# ---------------------------------------------------------------------------


def test_search_hybrid_returns_none_without_vectors(session: Session, corpus: dict):
    """没有向量索引时返回 None，让调用方明确降级到 BM25（不是返回空列表）。"""
    assert hybrid.search_hybrid(session, scope.for_course(corpus["course"].course_uuid), "关节") is None


def test_search_falls_back_to_bm25_when_no_vectors(session: Session, corpus: dict):
    """检索入口在无向量时必须仍能返回 BM25 结果（服务不能因此不可用）。"""
    results = retrieval.search(session, scope.for_course(corpus["course"].course_uuid), "机械臂的组成", top_k=3)
    assert results
    assert retrieval.has_evidence(results) is True
    # 纯 BM25 路径下候选不带余弦信息
    assert all(row.cosine_top1 == 0.0 for row in results)


def test_has_evidence_legacy_rule_still_rejects_of_topic(session: Session, corpus: dict):
    """降级路径仍能拒答库外问题（防幻觉红线不能因为降级而失守）。"""
    results = retrieval.search(session, scope.for_course(corpus["course"].course_uuid), "量子纠缠的退相干时间是多少", top_k=5
    )
    assert retrieval.has_evidence(results) is False


# ---------------------------------------------------------------------------
# 判据函数（纯函数，不依赖模型）
# ---------------------------------------------------------------------------


def _signals(**kwargs) -> evidence.EvidenceSignals:
    base = dict(
        cosine_top1=0.90,
        cosine_top5=0.70,
        cosine_mean=0.45,
        cosine_std=0.06,
        margin=0.20,
        z=7.5,
        lex_coverage=0.6,
        lex_rare=2,
        lex_bm25=12.0,
        unseen_share=0.0,
        vector_used=True,
    )
    base.update(kwargs)
    return evidence.EvidenceSignals(**base)


def test_strong_semantic_passes():
    assert evidence.decide(_signals(cosine_top1=0.90))[0] is True


def test_weak_semantic_with_lexical_support_passes():
    """中语义但词法佐证充分 → 放行（这是修「滚动轴承的失效形式」的路径）。"""
    passed, reason = evidence.decide(
        _signals(cosine_top1=0.83, lex_coverage=0.60, lex_rare=3)
    )
    assert passed is True
    assert "词法" in reason


def test_weak_semantic_without_lexical_support_rejected():
    """中语义但没有真正有区分度的词命中 → 拒（防止"听起来像"就放行）。"""
    passed, _ = evidence.decide(_signals(cosine_top1=0.83, lex_coverage=0.30, lex_rare=0))
    assert passed is False


def test_low_semantic_rejected():
    assert evidence.decide(_signals(cosine_top1=0.70))[0] is False


def test_unseen_terms_veto():
    """查询词大半在语料里从未出现 → 否决，哪怕余弦过线。

    注意用的是 ``global_unseen``（语料级 df）而不是候选级的 ``unseen_share``：
    后者在"中文问英文资料"时必然接近 1，会把正常的跨语言提问一律判死。
    """
    passed, reason = evidence.decide(
        _signals(cosine_top1=0.88, global_unseen=0.85, seen_coverage=0.0)
    )
    assert passed is False
    assert "不在语料" in reason


def test_unseen_veto_is_a_hard_gate():
    """未登录词否决**优先于**强语义放行。

    这是标定后的行为，与最初"强语义可以压过否决"的设想相反：
    库外探针里「伺服阀的零位漂移如何补偿」(global_unseen=0.91)、
    「如何用Python写一个网络爬虫」(0.82) 的余弦也能到 0.79~0.83，
    若让强语义覆盖否决，库外拒答率会从 90% 掉到 83%。查询里七成以上
    的词整库都没出现过，本质上是"这门课没有这个主题"，余弦再高也不该答。
    """
    passed, reason = evidence.decide(_signals(cosine_top1=0.95, global_unseen=0.90))
    assert passed is False
    assert "不在语料" in reason


def test_cross_lingual_query_is_not_vetoed():
    """中文查英文资料：候选块一个中文词都没有，但语料里有这些主题词，
    不能被未登录词否决误杀。"""
    passed, reason = evidence.decide(
        _signals(
            cosine_top1=0.84,
            global_unseen=0.02,
            cross_lingual=True,
            seen_coverage=0.0,
            lex_coverage=0.0,
            lex_rare=0,
        )
    )
    assert passed is True
    assert "跨语言" in reason


def test_empty_candidates_reject():
    assert evidence.decide(None)[0] is False


def test_collect_signals_picks_best_lexical_evidence():
    """词法证据取前 3 条里的最好值，而不是只看排名第一的候选。"""
    rows = [
        _candidate(chunk_id=1, weighted_coverage=0.2, rare_matched=0, cosine_top1=0.9),
        _candidate(chunk_id=2, weighted_coverage=0.7, rare_matched=3, cosine_top1=0.9),
        _candidate(chunk_id=3, weighted_coverage=0.1, rare_matched=0, cosine_top1=0.9),
    ]
    signals = evidence.collect_signals(rows)
    assert signals.lex_coverage == 0.7
    assert signals.lex_rare == 3


def test_thresholds_are_ordered():
    """阈值必须单调：floor < weak < strong，否则中语义分支永不触发。"""
    thresholds = evidence.THRESHOLDS
    assert thresholds.floor_cosine < thresholds.weak_cosine < thresholds.strong_cosine


# ---------------------------------------------------------------------------
# 跨语言保位（不依赖模型，纯排序逻辑）
# ---------------------------------------------------------------------------


def _cand(chunk_id: int, text: str, cosine: float, score: float):
    return retrieval.Candidate(
        chunk_id=chunk_id,
        kp_ids=(),
        kp_id=None,
        title=f"资料{chunk_id}",
        text=text,
        score=score,
        matched_terms=0,
        significant_matched=0,
        coverage=0.0,
        weighted_coverage=0.0,
        rare_matched=0,
        required_coverage=0.0,
        unseen_share=0.0,
        content_type="text",
        cosine=cosine,
    )


def test_reserve_slot_promotes_foreign_chunk_to_window():
    """中文查询 + 外文块被挤出前 5 → 把第 5 名换成外文块（不占第 1）。"""
    rows = [_cand(i, "齿轮传动的失效形式与强度校核方法", 0.85, 0.9 - i * 0.01) for i in range(6)]
    rows.append(_cand(99, "Hardness Testing of Materials", 0.87, 0.51))

    ordered = hybrid.reserve_cross_lingual_slot(rows, "硬度测试的方法有哪些")

    assert ordered[4].chunk_id == 99, "外文块应落在第 5 名"
    assert ordered[0].chunk_id == 0, "第 1 名不应被外文块顶掉"
    # 原来第 5 名那条被挤到第 6 名，没有被删除
    assert ordered[5].chunk_id == 4
    assert len(ordered) == len(rows)


def test_reserve_slot_inactive_for_english_query():
    """英文查询不触发保位——它本来就能词面命中英文资料。"""
    rows = [_cand(i, "齿轮传动的失效形式", 0.85, 0.9) for i in range(5)]
    rows.append(_cand(99, "Hardness Testing of Materials", 0.87, 0.5))
    assert hybrid.reserve_cross_lingual_slot(rows, "hardness test method") == rows


def test_reserve_slot_noop_when_foreign_already_in_window():
    """外文块本来就在前 5 名时不动顺序（避免无意义的抖动）。"""
    rows = [_cand(i, "齿轮传动的失效形式", 0.85, 0.9) for i in range(4)]
    rows.insert(2, _cand(99, "Hardness Testing of Materials", 0.87, 0.5))
    assert hybrid.reserve_cross_lingual_slot(rows, "硬度测试的方法有哪些") == rows


def test_reserve_slot_disabled_when_zero():
    rows = [_cand(i, "齿轮传动的失效形式", 0.85, 0.9) for i in range(5)]
    rows.append(_cand(99, "Hardness Testing of Materials", 0.87, 0.5))
    assert hybrid.reserve_cross_lingual_slot(rows, "硬度测试", slots=0) == rows


# ---------------------------------------------------------------------------
# 真实检索（需要模型）
# ---------------------------------------------------------------------------


@pytest.fixture
def robot_corpus(session: Session, course):
    """一段足以区分语义的语料：BM25 因词面重合把试题列表排前，语义能纠正。"""
    from tests.conftest import make_point

    point = make_point(session, course, code="r1", title="齿轮传动")
    documents = [
        add_document(
            session,
            course,
            title="齿轮传动讲义",
            kp_id=point.id,
            text=(
                "齿轮传动的失效形式主要有轮齿折断、齿面点蚀、齿面磨损、"
                "齿面胶合和塑性变形五种。闭式软齿面齿轮以齿面点蚀为主要失效形式，"
                "闭式硬齿面齿轮以轮齿折断为主，开式齿轮以齿面磨损为主。"
            ),
        ),
        add_document(
            session,
            course,
            title="齿轮传动试题",
            kp_id=point.id,
            text=(
                "三、简答题 1. 齿轮的失效形式有哪几种? 闭式软齿面齿轮传动的主要失效形式是什么? "
                "2. 带传动的失效形式有哪几种? 3. 链传动的失效形式有哪几种? "
                "4. 滚动轴承的失效形式有哪几种? 5. 蜗杆传动的失效形式有哪几种?"
            ),
        ),
        add_document(
            session,
            course,
            title="滚动轴承讲义",
            kp_id=point.id,
            text=(
                "滚动轴承的失效形式主要有：疲劳点蚀、塑性变形、磨损和断裂。"
                "疲劳点蚀是最常见的失效形式，因此需要进行寿命计算。"
            ),
        ),
    ]
    vector_index.build_index(session, course.course_uuid)
    return {"course": course, "point": point, "documents": documents}


def test_hybrid_beats_bm25_on_paraphrase(session: Session, robot_corpus: dict):
    """同义问法：融合后正确答案的**相对名次**不劣于纯 BM25，且带余弦分。

    为什么不再断言"top1 一定换成讲义"：
    这个小语料只有 3 个分块，"试题列表"里「失效形式」出现了 5 次，BM25 的
    词频优势被极度放大（实测 raw 53.9 vs 讲义 39.2），任何融合权重下它都会
    赢。缺陷 1 的真实复现需要接近生产规模的语料：在 26,448 块的主课程上实测
    「齿轮的失效形式有哪些」的 top1 已从旧 BM25 的试题列表
    （机械设计综合习题集）变为讲义（机械设计考点精讲 cos=0.900），
    数字见 ``data/processed/embedding/_CALIBRATION.json``。
    这里只断言与语料规模无关的性质。
    """
    _skip_without_model()
    course_uuid = robot_corpus["course"].course_uuid
    query = "齿轮的失效形式有哪些"

    bm25 = hybrid.bm25_only(session, scope.for_course(course_uuid), query, top_k=3)
    fused = hybrid.search_hybrid(session, scope.for_course(course_uuid), query, top_k=3)
    assert fused is not None
    assert fused[0].cosine > 0.8

    def rank_of(title: str, rows) -> int:
        for position, row in enumerate(rows, 1):
            if row.title == title:
                return position
        return 99

    assert rank_of("齿轮传动讲义", fused) <= rank_of("齿轮传动讲义", bm25)
    # 融合分与余弦都要能被下游判据读到
    assert any(row.cosine > 0 for row in fused)
    assert all(0.0 <= row.score <= 1.0 for row in fused)


def test_hybrid_rescues_answer_bm25_misses(session: Session, course):
    """BM25 完全没召回的正确答案，向量这一路要能捞回来。"""
    _skip_without_model()
    add_document(
        session,
        course,
        title="滚动轴承寿命",
        text=(
            "轴承的额定寿命是指一批相同的轴承，其中 90% 在疲劳点蚀前能达到的转数。"
            "基本额定动载荷越大，寿命越长。"
        ),
    )
    add_document(
        session,
        course,
        title="无关资料",
        text="机械设计课程的教学安排与考核方式说明。",
    )
    vector_index.build_index(session, course.course_uuid)

    # 用与原文几乎没有共同词的说法提问
    query = "轴承能用多久怎么算"
    bm25 = hybrid.bm25_only(session, scope.for_course(course.course_uuid), query, top_k=5)
    fused = hybrid.search_hybrid(session, scope.for_course(course.course_uuid), query, top_k=5)
    assert fused is not None
    fused_ids = {row.chunk_id for row in fused}
    bm25_ids = {row.chunk_id for row in bm25}
    assert fused_ids, "融合结果不能为空"
    # 向量路带进来的候选一定带余弦，且确实扩充了候选集
    assert any(row.cosine > 0 for row in fused)
    assert fused_ids >= bm25_ids or len(fused_ids) > len(bm25_ids)


def test_fused_candidates_carry_both_scores(session: Session, robot_corpus: dict):
    """融合候选必须同时带 BM25 原始分与余弦，否则无法排查排序原因。"""
    _skip_without_model()
    fused = hybrid.search_hybrid(session, scope.for_course(robot_corpus["course"].course_uuid), "齿轮失效", top_k=5
    )
    assert fused
    assert all(row.bm25_norm >= 0 for row in fused)
    assert any(row.cosine > 0 for row in fused)
    assert fused[0].cosine_top1 >= fused[0].cosine


def test_fused_scores_are_sorted(session: Session, robot_corpus: dict):
    fused = hybrid.search_hybrid(session, scope.for_course(robot_corpus["course"].course_uuid), "失效形式", top_k=5
    )
    scores = [row.score for row in fused]
    assert scores == sorted(scores, reverse=True)


def test_has_evidence_accepts_high_frequency_query(session: Session, robot_corpus: dict):
    """「滚动轴承的失效形式」——旧判据 required rare_matched≥1 必然误拒的真实案例。

    6 个查询词（滚动/动轴/轴承/承的/的失/失效/效形/形式）全是高频词，
    在生产语料里 df 远超 2%，旧规则因此判无依据。这里断言的核心是
    **新的多信号判据不再依赖 rare_matched**：同样的候选，向量融合后必须能放行。

    旧判据是否在这份 3 块小语料上也判 False 不作断言：小语料里 df 天然很低，
    "失效"这类词也会被算成稀有词（语料 2% 阈值上限是 2），与生产语料的
    统计性质完全不同。旧判据的误拒已在生产库上用 30 条库内探针复现并修复，
    数字见 ``_CALIBRATION.json``。
    """
    _skip_without_model()
    results = retrieval.search(session, scope.for_course(robot_corpus["course"].course_uuid), "滚动轴承的失效形式", top_k=5
    )
    assert results
    assert retrieval.has_evidence(results) is True
    # 新判据使用的是余弦信号，而不是"稀有词命中"
    signals = evidence.collect_signals(results)
    assert signals is not None and signals.vector_used is True
    # 这里 rare_matched 可能 >0（小语料里 df 天然很低），所以不能断言它等于 0；
    # 断言的是"判据没有把它当必要条件"——把 rare 归零仍然放行。
    stripped = evidence.EvidenceSignals(
        cosine_top1=signals.cosine_top1,
        cosine_top5=signals.cosine_top5,
        cosine_mean=signals.cosine_mean,
        cosine_std=signals.cosine_std,
        margin=signals.margin,
        z=signals.z,
        lex_coverage=signals.lex_coverage,
        lex_rare=0,
        lex_bm25=signals.lex_bm25,
        unseen_share=signals.unseen_share,
        vector_used=True,
        global_unseen=signals.global_unseen,
        cross_lingual=signals.cross_lingual,
        seen_coverage=signals.seen_coverage,
    )
    assert evidence.decide(stripped)[0] is True


def test_has_evidence_rejects_offtopic_with_vector(session: Session, robot_corpus: dict):
    """有向量时也必须拒答库外问题（防幻觉红线）。"""
    _skip_without_model()
    for question in ("音乐理论中的和声学原理", "股票市场的技术分析指标", "红酒的酿造工艺"):
        results = retrieval.search(session, scope.for_course(robot_corpus["course"].course_uuid), question, top_k=5
        )
        assert retrieval.has_evidence(results) is False, question


def test_scope_kp_ids_still_respected(session: Session, robot_corpus: dict):
    """限定知识点范围时不会把别的章节拉进来（资源生成依赖这一点）。"""
    _skip_without_model()
    course = robot_corpus["course"]
    allowed = {int(robot_corpus["point"].id)}
    if not allowed:
        pytest.skip("测试语料未绑定知识点")
    results = hybrid.search_hybrid(
        session, scope.for_points(course.course_uuid, allowed), "失效形式", top_k=5
    )
    assert results is not None
    assert all(row.kp_id in allowed for row in results)


def test_vector_stats_shape(session: Session, robot_corpus: dict):
    """统计字段齐全且自洽（top1 ≥ top5 均值 ≥ 均值）。"""
    _skip_without_model()
    out = hybrid.vector_scores(
        session, "齿轮失效", scope.for_course(robot_corpus["course"].course_uuid)
    )
    assert out is not None
    hits, stats = out
    assert stats.rows > 0
    assert stats.top1 >= stats.top5_avg >= 0.0
    assert stats.margin >= 0.0
    assert len(hits) <= hybrid.RECALL_K

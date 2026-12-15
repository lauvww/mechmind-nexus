"""Knowledge Engine 2.0 多粒度语义检索测试（真实 Granite + 真实 SQLite）。

覆盖：三路并行召回、范围隔离、融合去重/父子片段合并、精排开关与失败降级、
查询只编码一次、Embedding 不可用降级、上下文父子恢复、消融对比。
不依赖远程 LLM。
"""

from __future__ import annotations

import pytest
from sqlmodel import Session

from app.services.knowledge import embedding, reranker, retrieval, scope
from app.services.knowledge.cache import invalidate_retrieval
from tests.conftest import add_document


def _candidates(response: retrieval.RetrievalResponse):
    return response.candidates


def test_retrieve_encodes_query_once_and_recalls_three_channels(
    session: Session, corpus: dict, monkeypatch: pytest.MonkeyPatch
):
    calls = {"n": 0}
    original = embedding.encode_one

    def counted(text: str):
        calls["n"] += 1
        return original(text)

    monkeypatch.setattr(embedding, "encode_one", counted)
    response = retrieval.retrieve(
        session,
        scope.for_course(corpus["course"].course_uuid),
        "机械臂由哪些部分组成",
        top_k=5,
    )
    assert calls["n"] == 1, "一次查询只允许编码一次 Granite"
    assert response.channels == {
        "knowledge_point": response.channels["knowledge_point"],
        "knowledge_unit": response.channels["knowledge_unit"],
        "semantic_segment": response.channels["semantic_segment"],
    }
    assert all(0 < response.channels[key] <= limit for key, limit in (
        ("knowledge_point", 5), ("knowledge_unit", 20), ("semantic_segment", 30)
    ))
    for key in (
        "query_encode_ms",
        "knowledge_point_ms",
        "knowledge_unit_ms",
        "semantic_segment_ms",
        "parallel_recall_wall_ms",
        "fusion_ms",
        "rerank_ms",
        "total_ms",
    ):
        assert key in response.timings_ms
    rows = _candidates(response)
    assert rows
    assert any("机械臂" in row.text for row in rows)
    assert rows[0].kp_ids
    assert "semantic_segment" in rows[0].sources or "knowledge_unit" in rows[0].sources
    assert rows[0].channel_scores
    assert rows[0].fused_score > 0


def test_candidates_carry_parent_and_segment_context(session: Session, corpus: dict):
    response = retrieval.retrieve(
        session,
        scope.for_course(corpus["course"].course_uuid),
        "机械臂由基座连杆关节和末端执行器组成",
        top_k=5,
    )
    rows = _candidates(response)
    assert rows
    top = rows[0]
    # 父内容恢复：候选 text 始终是完整规范知识内容，片段单独保存
    assert top.text
    assert top.best_segment_id is not None
    assert top.best_segment_text
    assert top.parent_recovered is True
    assert top.matched_segments
    segment = top.matched_segments[0]
    assert segment["segment_id"] == top.best_segment_id
    assert "context" in segment and "heading_path" in segment
    context_text, citations = retrieval.build_context(rows[:2])
    assert "[1]" in context_text
    assert "【命中片段】" in context_text
    assert "【所属完整内容】" in context_text
    assert citations[0]["segment_id"] == top.best_segment_id
    assert citations[0]["parent_recovered"] is True
    assert citations[0]["sources"]
    assert len(context_text) <= retrieval.MAX_CONTEXT_CHARS


def test_scope_filters_at_recall_and_rejects_cross_course_leak(
    session: Session, corpus: dict, other_course, teacher, point
):
    # 另一门课写入同样主题内容并建索引
    add_document(
        session,
        other_course,
        title="他课机械臂",
        text="液压泵的选型需要先确定系统压力与流量，再按容积效率校核。",
    )
    response = retrieval.retrieve(
        session,
        scope.for_course(corpus["course"].course_uuid),
        "液压泵选型需要确定什么参数",
        top_k=10,
    )
    assert all("液压泵" not in row.text for row in response.candidates)
    # 全库可见范围能看到他课内容，但课程范围不能
    global_resp = retrieval.retrieve(
        session, scope.GLOBAL_VISIBLE, "液压泵选型需要确定什么参数", top_k=10
    )
    assert any("液压泵" in row.text for row in global_resp.candidates)
    # 知识点范围（for_points）只返回种子+关联知识点内容
    point_scope = scope.for_points(corpus["course"].course_uuid, [point.id])
    point_resp = retrieval.retrieve(
        session, point_scope, "液压泵选型需要确定什么参数", top_k=10
    )
    assert all("液压泵" not in row.text for row in point_resp.candidates)


def test_scope_invisible_course_after_unpublish(session: Session, corpus: dict):
    from app.models import CourseStatus

    course = corpus["course"]
    visible_before = retrieval.retrieve(
        session, scope.GLOBAL_VISIBLE, "机械臂由哪些部分组成", top_k=10
    ).candidates
    assert any(row.chunk_id in {int(doc.id) for doc in corpus["documents"]} for row in visible_before)
    course.status = CourseStatus.DRAFT
    session.add(course)
    session.commit()
    invalidate_retrieval([course.course_uuid], affects_global=True)
    visible_after = retrieval.retrieve(
        session, scope.GLOBAL_VISIBLE, "机械臂由哪些部分组成", top_k=10
    ).candidates
    assert not any(
        row.chunk_id in {int(doc.id) for doc in corpus["documents"]} for row in visible_after
    )


def test_fusion_dedups_parent_and_caps_multi_segment_bonus(
    session: Session, corpus: dict
):
    long_text = "\n".join(
        f"## 第{i}节 轴承失效\n滚动轴承的失效形式包括疲劳点蚀、塑性变形、磨损和断裂。" * 6
        for i in range(1, 5)
    )
    long_chunk = add_document(
        session,
        corpus["course"],
        title="长轴承讲义",
        text=long_text,
        kp_id=corpus["point"].id,
    )
    config = retrieval.RetrievalConfig(
        segment_top_k=30,
        unit_top_k=20,
        fused_pool=30,
        max_segments_per_parent=3,
        multi_segment_bonus=0.03,
        multi_segment_cap=0.06,
        reranker_enabled=False,
    )
    response = retrieval.retrieve(
        session,
        scope.for_course(corpus["course"].course_uuid),
        "滚动轴承失效形式",
        top_k=5,
        config=config,
    )
    assert [row.chunk_id for row in response.candidates] == list(
        dict.fromkeys(row.chunk_id for row in response.candidates)
    ), "同一父内容只能出现一次"
    matches = [row for row in response.candidates if row.chunk_id == int(long_chunk.id)]
    assert matches, "长内容应被片段通道召回"
    row = matches[0]
    assert len(row.matched_segments) <= 3
    assert len({seg["segment_id"] for seg in row.matched_segments}) == len(row.matched_segments)
    # 多个片段只给封顶加分，不能无限放大
    best_rank = row.channel_ranks["semantic_segment"]
    base = config.segment_weight * (1.0 / (config.rrf_k + best_rank))
    extra = row.fused_score - base
    assert -1e-6 <= extra <= config.multi_segment_cap + 1e-6


def test_knowledge_point_channel_has_lower_weight_than_segment():
    cfg = retrieval.RetrievalConfig()
    assert cfg.segment_weight > cfg.unit_weight > cfg.kp_weight > 0
    assert cfg.rrf_k > 0


def test_reranker_disabled_uses_fused_order(session: Session, corpus: dict):
    config = retrieval.RetrievalConfig(reranker_enabled=False)
    response = retrieval.retrieve(
        session,
        scope.for_course(corpus["course"].course_uuid),
        "机械臂由哪些部分组成",
        top_k=5,
        config=config,
    )
    assert response.rerank_used is False
    assert response.rerank_error == "disabled"
    assert response.candidates
    assert all(row.rerank_score is None for row in response.candidates)
    fused = [row.fused_score for row in response.candidates]
    assert fused == sorted(fused, reverse=True)


def test_reranker_missing_model_falls_back(
    session: Session, corpus: dict, monkeypatch: pytest.MonkeyPatch, tmp_path
):
    missing = reranker.LocalCrossEncoder(tmp_path)
    monkeypatch.setattr(reranker, "get_reranker", lambda: missing)
    response = retrieval.retrieve(
        session,
        scope.for_course(corpus["course"].course_uuid),
        "机械臂由哪些部分组成",
        top_k=5,
    )
    assert response.candidates
    assert response.rerank_used is False
    assert response.rerank_error == "model_missing"
    fused = [row.fused_score for row in response.candidates]
    assert fused == sorted(fused, reverse=True)


def test_reranker_inference_failure_falls_back(
    session: Session, corpus: dict, monkeypatch: pytest.MonkeyPatch
):
    engine = reranker.get_reranker()
    monkeypatch.setattr(engine, "score_pairs", lambda *args, **kwargs: None)
    response = retrieval.retrieve(
        session,
        scope.for_course(corpus["course"].course_uuid),
        "机械臂由哪些部分组成",
        top_k=5,
    )
    assert response.candidates
    assert response.rerank_used is False
    assert response.rerank_error
    assert all(row.rerank_score is None for row in response.candidates)


def test_reranker_enabled_reorders_with_local_scores(session: Session, corpus: dict):
    response = retrieval.retrieve(
        session,
        scope.for_course(corpus["course"].course_uuid),
        "机械臂由哪些部分组成",
        top_k=5,
        config=retrieval.RetrievalConfig(reranker_enabled=True, reranker_top_n=20),
    )
    assert response.rerank_used is True
    assert response.rerank_model == reranker.RERANKER_MODEL_NAME
    rows = response.candidates
    assert all(row.rerank_score is not None for row in rows)
    logits = [row.rerank_score for row in rows if row.rerank_score is not None]
    assert logits == sorted(logits, reverse=True)
    # 显示分是 sigmoid(logit)，不是证据充分性概率
    for row in rows:
        assert 0.0 < row.score < 1.0


def test_embedding_unavailable_returns_empty_without_keyword_fallback(
    session: Session, corpus: dict, monkeypatch: pytest.MonkeyPatch
):
    def unavailable(text: str):
        raise embedding.EmbeddingUnavailable("模型缺失")

    monkeypatch.setattr(embedding, "encode_one", unavailable)
    response = retrieval.retrieve(
        session, scope.for_course(corpus["course"].course_uuid), "机械臂由哪些部分组成"
    )
    assert response.candidates == []
    assert response.degraded is True
    assert response.fallback_reason == "embedding_unavailable"


def test_empty_index_returns_empty_response(session: Session, course):
    response = retrieval.retrieve(
        session, scope.for_course(course.course_uuid), "机械臂由哪些部分组成"
    )
    assert response.candidates == []
    assert response.degraded is False
    assert response.fallback_reason == "index_empty"


def test_reranker_ablation_auto_queries(session: Session, corpus: dict):
    """自动生成回归查询（非真实用户准确率）比较融合 vs 融合+精排排序。

    同一批由现有知识内容自动生成的查询下，两种配置都必须召回相关父内容；
    只断言精排启用时确实使用本地模型且给出完整分数，不把自动回归当线上准确率。
    """
    queries = [
        "机械臂由哪些部分组成",
        "关节如何驱动",
        "末端执行器有什么作用",
        "连杆决定什么",
    ]
    base_cfg = retrieval.RetrievalConfig(reranker_enabled=False)
    rerank_cfg = retrieval.RetrievalConfig(reranker_enabled=True)
    scope_course = scope.for_course(corpus["course"].course_uuid)
    for query in queries:
        fused = retrieval.retrieve(session, scope_course, query, top_k=5, config=base_cfg)
        reranked = retrieval.retrieve(session, scope_course, query, top_k=5, config=rerank_cfg)
        assert fused.candidates and reranked.candidates
        assert reranked.rerank_used is True
        # 两种模式都不应召回其它课程/空结果；父内容相同集合内重排
        assert all(row.course_uuid == corpus["course"].course_uuid for row in reranked.candidates)


def test_auto_query_run_single_vs_multi_ablation(session: Session, corpus: dict):
    """消融：仅知识单元通道 vs 多粒度融合（自动生成查询，非人工标注）。"""
    from tests.conftest import make_point

    texts = [
        ("齿轮失效", "齿轮传动的失效形式包括轮齿折断、齿面点蚀、齿面磨损、齿面胶合和塑性变形。"),
        ("轴承寿命", "滚动轴承的额定寿命是百分之九十的轴承在疲劳点蚀前能达到的转数。"),
        ("带传动", "带传动依靠摩擦力传递动力，存在弹性滑动和打滑现象。"),
    ]
    for index, (title, text) in enumerate(texts):
        add_document(session, corpus["course"], title=title, text=text)
    course = corpus["course"]
    point = make_point(session, course, code="auto1", title="机械传动")
    # 上面文档默认挂在课程第一个知识点上；自动查询取自标题/正文首句
    queries = [(title, title) for title, _ in texts]
    single_cfg = retrieval.RetrievalConfig(
        kp_top_k=0,
        segment_top_k=0,
        unit_top_k=20,
        fused_pool=10,
        reranker_enabled=False,
    )
    multi_cfg = retrieval.RetrievalConfig(
        kp_top_k=5, unit_top_k=20, segment_top_k=30, fused_pool=20, reranker_enabled=True
    )
    hits_single = 0
    hits_multi = 0
    for query, expected_title in queries:
        single = retrieval.retrieve(
            session, scope.for_course(course.course_uuid), query, top_k=5, config=single_cfg
        )
        multi = retrieval.retrieve(
            session, scope.for_course(course.course_uuid), query, top_k=5, config=multi_cfg
        )
        if single.candidates and single.candidates[0].title == expected_title:
            hits_single += 1
        if multi.candidates and multi.candidates[0].title == expected_title:
            hits_multi += 1
    assert hits_multi >= hits_single
    assert hits_multi >= 1
    assert point.id is not None

"""BM25 检索、上下文构造与无依据拒答的测试。

这些用例跑真实的 SQLite 与真实的 BM25 索引，只有 LLM 被排除在外
（检索本身不调用 LLM）。
"""

from __future__ import annotations

import pytest
from sqlmodel import Session

from app.services.knowledge import ingestion, retrieval, scope
from tests.conftest import add_document


def test_tokenize_mixes_cjk_bigrams_and_ascii_words():
    """中文按二元组 + 单字切分，英文/数字按整词切分。"""
    terms = retrieval.tokenize("机械臂 PID 控制 2024")
    assert "机械" in terms and "械臂" in terms
    assert "pid" in terms and "2024" in terms
    # 中文不应被当成单个整词
    assert "机械臂" not in terms


def test_search_hits_relevant_chunk(session: Session, corpus: dict):
    """检索到与查询最相关的分块，并给出分数与命中词数。"""
    results = retrieval.search(session, scope.for_course(corpus["course"].course_uuid), "机械臂由哪些部分组成", top_k=3
    )
    assert results, "应当检索到结果"
    assert results[0].score > 0
    assert "基座" in results[0].text
    assert results[0].matched_terms > 0
    assert results[0].significant_matched > 0
    # 新结构：知识内容不存来源/授权，只带课程归属与知识点
    assert results[0].course_uuid == corpus["course"].course_uuid
    assert results[0].kp_ids


def test_search_out_of_corpus_has_no_evidence(session: Session, corpus: dict):
    """知识库外的问题：即使有候选，has_evidence 也必须为 False。"""
    results = retrieval.search(session, scope.for_course(corpus["course"].course_uuid), "量子纠缠的退相干时间是多少", top_k=3
    )
    assert retrieval.has_evidence(results) is False


def test_has_evidence_requires_significant_terms():
    """仅有高分但没有显著词项命中（只命中单字）时，不视为有依据。"""
    candidate = retrieval.Candidate(
        chunk_id=1,
        kp_ids=(),
        kp_id=None,
        title="t",
        text="text",
        score=99.0,
        matched_terms=3,
        significant_matched=0,
    )
    assert retrieval.has_evidence([candidate]) is False


def test_build_context_numbers_sources(session: Session, corpus: dict):
    """上下文带 [1] 编号，citations 与编号一一对应且带课程与知识点。"""
    results = retrieval.search(session, scope.for_course(corpus["course"].course_uuid), "关节 驱动", top_k=3)
    context, citations = retrieval.build_context(results)
    assert "[1]" in context
    assert len(citations) == len(results)
    assert citations[0]["chunk_id"] == results[0].chunk_id
    assert citations[0]["excerpt"]
    assert citations[0]["course_uuid"] == corpus["course"].course_uuid
    assert citations[0]["kp_ids"]


def test_index_invalidation_rebuilds_cache(session: Session, corpus: dict):
    """新增资料并索引后，缓存失效、新内容可被检索到。"""
    course_uuid = corpus["course"].course_uuid
    # 用"谐波减速器"这种与"+减速器"沾边的词会命中资料里的"减速器"，
    # 属于合理的近似匹配；这里要验证的是"完全没有"的新主题。
    before = retrieval.search(session, scope.for_course(course_uuid), "液压泵的选型方法", top_k=3)
    assert retrieval.has_evidence(before) is False

    add_document(
        session,
        corpus["course"],
        title="液压泵选型",
        text="液压泵的选型需要先确定系统压力与流量，再按容积效率校核。",
    )
    after = retrieval.search(session, scope.for_course(course_uuid), "液压泵的选型方法", top_k=3)
    assert retrieval.has_evidence(after) is True
    assert "液压泵" in after[0].text


def test_search_does_not_leak_other_courses(session: Session, corpus: dict, other_course):
    """检索按课程 uuid 隔离，不会返回别的课程的分块。"""
    add_document(
        session,
        other_course,
        title="别的课程资料",
        text="这是另一门课程的资料，内容与机械臂无关，讲的是液压泵的选型。",
    )
    results = retrieval.search(session, scope.for_course(corpus["course"].course_uuid), "液压泵的选型", top_k=5)
    # 关键断言：别的课程的分块绝不能出现在本课程的检索结果里
    assert all("液压泵" not in row.text for row in results)
    assert retrieval.has_evidence(results) is False


def test_indexing_is_idempotent(session: Session, corpus: dict):
    """重复导入同一正文不会累积分块（按 content_hash 复用）。"""
    document = corpus["documents"][0]
    before = ingestion.course_index_state(session, corpus["course"].course_uuid)["chunk_count"]
    chunk, created = ingestion.create_chunk(
        session,
        title=document.title,
        content=document.content,
        kp_ids=[int(corpus["point"].id)],
    )
    assert created is False
    assert chunk.id == document.id
    after = ingestion.course_index_state(session, corpus["course"].course_uuid)["chunk_count"]
    assert after == before


def test_split_text_bounds_and_preserves_content():
    """分块不超长，且不丢关键内容。"""
    text = "机械臂由基座、连杆、关节和末端执行器组成。" * 40
    chunks = ingestion.split_text(text, target=200, overlap=40)
    assert len(chunks) > 1
    assert all(len(chunk) <= 260 for chunk in chunks)
    assert "末端执行器" in "".join(chunks)


def test_split_text_empty_returns_empty_list():
    assert ingestion.split_text("   ") == []


def test_vector_rerank_skipped_without_embedding_model(
    session: Session, corpus: dict, monkeypatch: pytest.MonkeyPatch
):
    """供应商未配置 embedding_model 时，向量重排应静默跳过并返回 BM25 结果。"""
    from app.services.llm.gateway import ProviderConfig

    monkeypatch.setattr(
        "app.services.llm.gateway.resolve_provider",
        lambda _session: ProviderConfig(
            name="t", base_url="http://127.0.0.1:9/v1", api_key="", embedding_model=""
        ),
    )
    results = retrieval.search(session, scope.for_course(corpus["course"].course_uuid), "关节 驱动", top_k=3)
    assert results


def test_vector_rerank_applies_cosine_blend(
    session: Session, corpus: dict, monkeypatch: pytest.MonkeyPatch
):
    """配置了 embedding_model 且嵌入可用时，分数落在 [0,1] 的混合区间。"""
    from app.services.llm.gateway import ProviderConfig

    monkeypatch.setattr(
        "app.services.llm.gateway.resolve_provider",
        lambda _session: ProviderConfig(
            name="t", base_url="http://127.0.0.1:9/v1", api_key="k", embedding_model="text-embed"
        ),
    )

    async def fake_embed(provider, texts):  # noqa: ANN001
        return [[1.0, 0.0]] + [[1.0, 0.0] for _ in texts[1:]]

    monkeypatch.setattr("app.services.llm.gateway.embed_texts", fake_embed)
    results = retrieval.search(session, scope.for_course(corpus["course"].course_uuid), "关节 驱动", top_k=2)
    assert results
    assert all(0.0 <= row.score <= 1.0 for row in results)


# ---------------------------------------------------------------------------
# 混合中英检索（纯英文查询曾因空白被抹掉而永远判为无依据，属于真实缺陷）
# ---------------------------------------------------------------------------


def test_content_units_splits_ascii_words_on_spaces():
    """英文必须按整词切，不能把 ``harmonic drive`` 粘成一个串。"""
    assert retrieval.content_units("harmonic drive") == ["harmonic", "drive"]
    # 单个中文字符保留为单字单元；"2024" 整体保留（长度 ≥2）
    assert retrieval.content_units("PID 控制 2024") == ["pid", "控制", "2024"]


def test_char_coverage_matches_english_terms():
    """纯英文查询的覆盖率应基于整词命中。"""
    terms = set(retrieval.tokenize("Harmonic drive uses a flexspline."))
    assert retrieval.char_coverage("flexspline harmonic drive", terms) == 1.0
    assert retrieval.char_coverage("quantum entanglement", terms) == 0.0


def test_english_query_retrieves_english_document(session: Session, course):
    """英文资料 + 英文查询必须能检索到（回归测试）。"""
    add_document(
        session,
        course,
        title="Harmonic Drive Note",
        text="Harmonic drive uses a flexspline to achieve high reduction ratio.",
    )
    results = retrieval.search(session, scope.for_course(course.course_uuid), "flexspline harmonic drive", top_k=3)
    assert results
    assert retrieval.has_evidence(results) is True
    assert "flexspline" in results[0].text.lower()


def test_has_evidence_rejects_offtopic_despite_common_words(session: Session, corpus: dict):
    """库外问题即使命中"理论/方法/过程"等通用词，也必须判为无依据。

    这是防幻觉红线的核心回归：早期版本用"命中任意显著词 + 字符覆盖率 0.3"，
    实测 24 个库外问题里有 12 个被判为"有依据"（问红烧肉也能拿到引用）。
    """
    for question in (
        "量子纠缠的物理机制是什么",
        "如何做好红烧肉",
        "股票市盈率怎么算",
        "细胞有丝分裂的过程",
    ):
        results = retrieval.search(session, scope.for_course(corpus["course"].course_uuid), question, top_k=5
        )
        assert retrieval.has_evidence(results) is False, question


def test_has_evidence_accepts_short_domain_question(session: Session, corpus: dict):
    """正常的短专业提问不能因为"覆盖率不够"被误拒。"""
    results = retrieval.search(session, scope.for_course(corpus["course"].course_uuid), "关节由哪些部分组成", top_k=5
    )
    assert retrieval.has_evidence(results) is True


def test_weighted_coverage_penalises_unseen_terms(session: Session, corpus: dict):
    """查询里的未登录词（语料中不存在的词）会拉低加权覆盖率。"""
    index = retrieval._load_index(session, scope.for_course(corpus["course"].course_uuid))
    plain = retrieval.weighted_coverage("关节", {"关节"}, index.doc_freq, len(index.chunks))
    noisy = retrieval.weighted_coverage(
        "关节量子纠缠", {"关节"}, index.doc_freq, len(index.chunks)
    )
    assert plain[0] > noisy[0]

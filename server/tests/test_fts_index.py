"""FTS5 召回 + BM25Plus 精确重排的离线一致性测试。

核心断言：同一语料、同一 scope、同一 query 下，FTS5 候选 + BM25Plus 重排
与 ``rank_bm25==0.2.2`` 的 ``BM25Plus.get_scores`` 分数一致、排序一致。
``rank_bm25`` 只用于离线一致性基准，生产代码不导入。
"""

from __future__ import annotations

import pytest
from sqlmodel import Session

from app.services.knowledge import fts_index, retrieval, scope
from tests.conftest import add_document, make_point

def _visible_ids(session: Session, target) -> list[int]:
    return sorted(int(cid) for cid in (scope.visible_chunk_ids(session, target) or set()))


def _baseline_scores(session: Session, target, query: str) -> dict[int, float]:
    bm25_module = pytest.importorskip("rank_bm25")
    ids = _visible_ids(session, target)
    contents = {
        int(row[0]): row[1]
        for row in session.connection().exec_driver_sql(
            "SELECT id, content FROM mm_knowledge_chunk WHERE id IN (%s) ORDER BY id"
            % ",".join("?" * len(ids)),
            tuple(ids),
        ).fetchall()
    }
    corpus = [retrieval.tokenize(contents[cid]) for cid in ids]
    model = bm25_module.BM25Plus(corpus)
    scores = model.get_scores(retrieval.tokenize(query))
    return {cid: float(score) for cid, score in zip(ids, scores)}


def _new_scores(session: Session, target, query: str) -> dict[int, float]:
    from app.services.knowledge import retrieval

    terms = retrieval.tokenize(query)
    ids = _visible_ids(session, target)
    stats = fts_index.scope_stats(session, target, terms)
    return fts_index.score_documents(
        terms, stats, fts_index.scoring_rows(session, ids)
    )


@pytest.fixture
def scored_corpus(session: Session, course, point):
    """不同长度、不同词频、跨知识点/课程的语料。"""
    second = make_point(session, course, code="2.9", title="齿轮传动")
    add_document(
        session,
        course,
        title="机械臂结构",
        text="机械臂由基座、连杆、关节和末端执行器组成。基座提供支撑，连杆连接关节。",
        kp_id=point.id,
    )
    add_document(
        session,
        course,
        title="齿轮失效",
        text=(
            "齿轮传动的失效形式主要有轮齿折断、齿面点蚀、齿面磨损、齿面胶合和塑性变形。"
            "闭式软齿面齿轮以齿面点蚀为主要失效形式。"
        ),
        kp_id=second.id,
    )
    add_document(
        session,
        course,
        title="轴承寿命",
        text="滚动轴承的额定寿命是指一批相同轴承中 90% 在疲劳点蚀前能达到的转数。",
        kp_id=second.id,
    )
    add_document(
        session,
        course,
        title="速度分量符号",
        text="公式中的 v_1 与 v_2 表示速度分量，pid_controller 是控制器，v 是速度。",
        kp_id=second.id,
    )
    return {"course": course, "point": point, "second": second}


@pytest.mark.parametrize(
    "query",
    [
        "齿轮的失效形式有哪些",
        "齿轮 齿轮 失效",  # 重复词项必须重复累加
        "滚动轴承 寿命",
        "量子纠缠 齿轮",  # 缺失词项 idf=0
        "2024 齿轮",  # 数字词项仍参与精确打分
        "机械臂由哪些部分组成",
        "v_1 速度",  # 下划线 token：FTS unicode61 会拆词，df 必须回退精确统计
        "v 速度",  # 单字母 token：FTS 的 v 会命中 v_1，df 必须回退
        "pid_controller 控制",
        "controller 速度",  # 下划线 token 的后半段：旧 df 为 0，不能拿 FTS 词表
        "pid 速度",
    ],
)
def test_scorer_matches_rank_bm25(session: Session, scored_corpus: dict, query: str):
    target = scope.for_course(scored_corpus["course"].course_uuid)
    baseline = _baseline_scores(session, target, query)
    new = _new_scores(session, target, query)
    assert set(baseline) == set(new)
    for chunk_id in baseline:
        assert new[chunk_id] == pytest.approx(baseline[chunk_id], abs=1e-9), (
            chunk_id,
            baseline[chunk_id],
            new[chunk_id],
        )
    baseline_order = sorted(baseline, key=lambda cid: (-baseline[cid], cid))
    new_order = sorted(new, key=lambda cid: (-new[cid], cid))
    assert new_order == baseline_order


def test_scorer_preserves_scope_local_statistics(session: Session, scored_corpus: dict, other_course):
    """课程 scope 的 N/df/avgdl 必须是课程内统计，不能退化成全局统计。"""
    add_document(
        session,
        other_course,
        title="别的课程齿轮",
        text="齿轮 齿轮 齿轮 齿轮 齿轮 齿轮 齿轮 齿轮 齿轮 齿轮 齿轮 齿轮",
    )
    target = scope.for_course(scored_corpus["course"].course_uuid)
    query = "齿轮的失效形式"
    baseline = _baseline_scores(session, target, query)
    new = _new_scores(session, target, query)
    for chunk_id in baseline:
        assert new[chunk_id] == pytest.approx(baseline[chunk_id], abs=1e-9)
    # 如果误用全局统计，df/avgdl 会变化，分数不可能全部一致
    global_stats = fts_index.scope_stats(session, scope.GLOBAL_VISIBLE, ["齿轮"])
    local_stats = fts_index.scope_stats(session, target, ["齿轮"])
    assert local_stats.df["齿轮"] < global_stats.df["齿轮"]


def test_point_scope_matches_rank_bm25(session: Session, scored_corpus: dict):
    target = scope.for_points(
        scored_corpus["course"].course_uuid, [int(scored_corpus["second"].id)]
    )
    baseline = _baseline_scores(session, target, "齿轮失效")
    new = _new_scores(session, target, "齿轮失效")
    for chunk_id in baseline:
        assert new[chunk_id] == pytest.approx(baseline[chunk_id], abs=1e-9)


def test_candidate_recall_contains_baseline_top_k(session: Session, scored_corpus: dict):
    """FTS5 候选必须覆盖离线基线的 top-K（K 远小于候选上限时）。"""
    target = scope.for_course(scored_corpus["course"].course_uuid)
    query = "齿轮的失效形式"
    baseline = _baseline_scores(session, target, query)
    baseline_top = sorted(baseline, key=lambda cid: (-baseline[cid], cid))[:5]
    terms = ["齿轮", "失效", "形式"]
    stats = fts_index.scope_stats(session, target, terms)
    candidates = fts_index.fill_to(
        session,
        target,
        fts_index.candidate_ids(session, target, terms),
        5,
        terms,
        stats,
    )
    assert set(baseline_top) <= set(candidates)


SPECIAL_TERMS = ["C++", "M6×1", "45钢", "HRC", "Ra0.8", "α", "Δσ", "GB/T 3481-1997"]


def test_tokenize_fts_roundtrip_special_terms(session: Session, course, point):
    """C++ / M6×1 / 45钢 / HRC / Ra0.8 / 希腊字母 / 连字符术语不能丢 token。"""
    text = (
        "样本：C++、M6×1、45钢、HRC、Ra0.8、α、Δσ 与 GB/T 3481-1997 "
        "都出现在这段用于 FTS5 往返验证的文字里。"
    )
    chunk = add_document(session, course, title="特殊术语", text=text, kp_id=point.id)
    chunk_id = int(chunk.id)
    target = scope.for_course(course.course_uuid)
    content = chunk.content
    terms = retrieval.tokenize(content)
    row = session.connection().exec_driver_sql(
        "SELECT search_text, doc_len FROM mm_chunk_search WHERE chunk_id=?",
        (chunk_id,),
    ).fetchone()
    assert row is not None
    assert row[0] == " ".join(terms)
    assert int(row[1]) == len(terms)

    # 每个样本自身的 tokenize 必须非空，并且每个 token 都能在 FTS 里召回本块。
    for sample in SPECIAL_TERMS:
        sample_terms = retrieval.tokenize(sample)
        assert sample_terms, sample
        for term in sample_terms:
            hit = session.connection().exec_driver_sql(
                "SELECT COUNT(*) FROM mm_chunk_fts "
                "WHERE mm_chunk_fts MATCH ? AND rowid=?",
                ('"' + term.replace('"', '""') + '"', chunk_id),
            ).one()[0]
            assert int(hit) == 1, (sample, term)
            # df 必须与 tokenize 的文档频率一致（不是 FTS 拆词后的词表值）
            expected = 0
            for other in scope.visible_chunk_ids(session, target) or set():
                other_content = session.connection().exec_driver_sql(
                    "SELECT content FROM mm_knowledge_chunk WHERE id=?", (int(other),)
                ).one()[0]
                if term in retrieval.tokenize(other_content or ""):
                    expected += 1
            stats = fts_index.scope_stats(session, target, [term])
            assert stats.df[term] == expected, (sample, term, stats.df[term], expected)
        # 非纯数字样本必须能通过 match_query 召回
        query = fts_index.match_query(sample_terms)
        if query:
            hits = fts_index.candidate_ids(session, target, sample_terms)
            assert chunk_id in hits, (sample, query)


def test_reconcile_detects_fts_rowid_mismatch_and_rebuild_cleans(
    session: Session, scored_corpus: dict
):
    """FTS 孤儿 rowid / 缺失 rowid 必须被对账发现，rebuild 必须整表清干净。"""
    assert fts_index.reconcile(session)["consistent"] is True
    conn = session.connection()
    conn.exec_driver_sql(
        "INSERT INTO mm_chunk_fts(rowid, search_text) VALUES(?,?)",
        (999999, "孤儿 孤"),
    )
    session.commit()
    orphan = fts_index.reconcile(session)
    assert orphan["fts_orphan"] == 1
    assert orphan["consistent"] is False

    fts_index.rebuild(session)
    session.commit()
    assert fts_index.reconcile(session)["consistent"] is True

    conn = session.connection()
    row = conn.exec_driver_sql(
        "SELECT chunk_id, search_text FROM mm_chunk_search LIMIT 1"
    ).fetchone()
    conn.exec_driver_sql(
        "INSERT INTO mm_chunk_fts(mm_chunk_fts, rowid, search_text) "
        "VALUES('delete', ?, ?)",
        (int(row[0]), row[1]),
    )
    session.commit()
    missing = fts_index.reconcile(session)
    assert missing["fts_missing"] == 1
    assert missing["consistent"] is False

    fts_index.rebuild(session)
    session.commit()
    assert fts_index.reconcile(session)["consistent"] is True


def test_query_stat_caches_are_bounded(session: Session, scored_corpus: dict, monkeypatch):
    """查询词统计缓存必须有上限，不能随唯一查询词无限增长。"""
    fts_index.invalidate_cache()
    monkeypatch.setattr(fts_index, "_DF_CACHE_MAX", 2)
    terms = ["齿轮", "失效", "轴承"]
    for term in terms:
        fts_index._vocab_doc(session, term)
    assert len(fts_index._vocab_cache) <= 2
    for term in terms:
        fts_index._instr_count(session, term)
    assert len(fts_index._instr_cache) <= 2
    for term in ("v", "pid", "hrc"):
        fts_index._has_underscore_variant(session, term)
    assert len(fts_index._underscore_cache) <= 2
    target = scope.for_course(scored_corpus["course"].course_uuid)
    for term in terms:
        fts_index._scope_df(session, target, term)
    assert len(fts_index._df_cache) <= 2


def test_match_query_quotes_and_filters_numeric():
    query = fts_index.match_query(['a"b', "OR", "*", "2024", "a\"b", "", "齿轮"])
    assert query == '"a""b" OR "OR" OR "*" OR "齿轮"'
    assert fts_index.match_query(["2024", "314"]) == ""


def test_reconcile_detects_stale(session: Session, scored_corpus: dict):
    """人为破坏一行 search_text，对账必须报 stale，不能静默通过。"""
    report = fts_index.reconcile(session)
    assert report["consistent"] is True
    session.connection().exec_driver_sql(
        "UPDATE mm_chunk_search SET search_text='坏数据' WHERE chunk_id="
        "(SELECT MIN(chunk_id) FROM mm_chunk_search)"
    )
    session.commit()
    broken = fts_index.reconcile(session)
    assert broken["stale"] == 1
    assert broken["consistent"] is False
    ok, reason = fts_index.integrity_check(session)
    session.rollback()
    assert ok is True, reason


def test_rebuild_restores_full_index(session: Session, scored_corpus: dict):
    """全量 rebuild 后条数/内容与主表一致。"""
    report = fts_index.rebuild(session)
    session.commit()
    assert report["chunks"] == len(scope.visible_chunk_ids(session, scope.GLOBAL_VISIBLE) or set())
    assert fts_index.reconcile(session)["consistent"] is True


def test_api_delete_clears_global_vector_matrix(
    client, teacher_headers, course, point, session: Session
):
    """DELETE 正文会删向量行，必须清全库矩阵，避免 chunk id 复用后读到旧向量。"""
    from app.models import ChunkVector
    from app.services.knowledge import embedding, vector_index

    created = client.post(
        "/api/v1/mechmind/knowledge/chunks",
        json={
            "course_uuid": course.course_uuid,
            "kp_ids": [point.id],
            "title": "删除向量测试",
            "text": "这段内容用于验证删除正文时全库向量矩阵被清掉。",
        },
        headers=teacher_headers,
    )
    assert created.status_code == 200, created.text
    chunk_id = created.json()["items"][0]["id"]
    session.add(
        ChunkVector(
            chunk_id=int(chunk_id),
            model_name=embedding.MODEL_NAME,
            model_version=vector_index.MODEL_VERSION,
            dimension=embedding.EMBEDDING_DIM,
            vector_data=b"\x00" * (embedding.EMBEDDING_DIM * 4),
            content_hash="delete-test",
        )
    )
    session.commit()
    vector_index.load_matrix(session, scope.GLOBAL_VISIBLE)
    assert vector_index._global_cache is not None

    response = client.delete(
        f"/api/v1/mechmind/knowledge/chunks/{chunk_id}", headers=teacher_headers
    )
    assert response.status_code == 200, response.text
    assert vector_index._global_cache is None


def test_index_brief_counts_fts_not_just_search(session: Session, corpus: dict):
    """FTS 为空时不能把 search 行数当成已建条数。"""
    from app.api.knowledge import _index_brief

    brief = _index_brief(session, "bm25")
    state = fts_index.status(session)
    assert brief["built_count"] == min(state["search_count"], state["fts_count"])
    assert brief["failed_count"] == state["chunk_count"] - brief["built_count"]

    session.connection().exec_driver_sql(
        "INSERT INTO mm_chunk_fts(mm_chunk_fts) VALUES('delete-all')"
    )
    session.commit()
    empty = _index_brief(session, "bm25")
    assert empty["built_count"] == 0
    assert empty["failed_count"] == empty["total_count"]


def test_init_db_warns_when_fts_empty(session: Session, corpus: dict, caplog):
    """search 有行但 FTS 为空时，启动检查必须告警。"""
    import logging

    from app.db import init_db

    session.connection().exec_driver_sql(
        "INSERT INTO mm_chunk_fts(mm_chunk_fts) VALUES('delete-all')"
    )
    session.commit()
    caplog.set_level(logging.WARNING)
    init_db(seed_admin=False)
    assert "FTS5 检索索引不完整" in caplog.text


def test_api_update_resyncs_index(client, teacher_headers, course, point):
    """PATCH 正文后 FTS 必须用新正文召回，旧词不能残留。"""
    created = client.post(
        "/api/v1/mechmind/knowledge/chunks",
        json={
            "course_uuid": course.course_uuid,
            "kp_ids": [point.id],
            "title": "更新测试",
            "text": "机械臂的旧检索词是谐波减速器。",
        },
        headers=teacher_headers,
    )
    assert created.status_code == 200, created.text
    chunk_id = created.json()["items"][0]["id"]

    patched = client.patch(
        f"/api/v1/mechmind/knowledge/chunks/{chunk_id}",
        json={"content": "液压泵的新检索词是柱塞泵与配流盘。"},
        headers=teacher_headers,
    )
    assert patched.status_code == 200, patched.text

    new_hit = client.get(
        f"/api/v1/mechmind/knowledge/search?course_uuid={course.course_uuid}&q=柱塞泵配流盘",
        headers=teacher_headers,
    ).json()
    assert chunk_id in {row["chunk_id"] for row in new_hit["citations"]}

    before_hit = client.get(
        f"/api/v1/mechmind/knowledge/search?course_uuid={course.course_uuid}&q=谐波减速器",
        headers=teacher_headers,
    ).json()
    assert chunk_id not in {row["chunk_id"] for row in before_hit["citations"]}


def test_api_delete_removes_index(client, teacher_headers, course, point):
    """DELETE 正文后索引行与倒排一起消失。"""
    created = client.post(
        "/api/v1/mechmind/knowledge/chunks",
        json={
            "course_uuid": course.course_uuid,
            "kp_ids": [point.id],
            "title": "删除测试",
            "text": "这段内容只用于验证删除后的倒排清理。",
        },
        headers=teacher_headers,
    )
    chunk_id = created.json()["items"][0]["id"]
    response = client.delete(
        f"/api/v1/mechmind/knowledge/chunks/{chunk_id}", headers=teacher_headers
    )
    assert response.status_code == 200, response.text
    from app.db import engine

    with Session(engine) as check:
        row = check.connection().exec_driver_sql(
            "SELECT search_text FROM mm_chunk_search WHERE chunk_id=?", (chunk_id,)
        ).fetchone()
        assert row is None
        assert fts_index.reconcile(check)["orphan"] == 0

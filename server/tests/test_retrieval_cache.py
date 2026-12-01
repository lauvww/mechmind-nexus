"""FTS5 索引同步、scope 过滤与统计缓存失效的约定。

旧实现把整片范围的 BM25 倒排常驻进程，并为此维护 16 份 scope 缓存；
现在倒排在 SQLite FTS5 里，进程内只缓存可见 chunk id 与查询词统计。
这里的用例钉住三件事：

1. 内容写入/删除与 ``mm_chunk_search`` / FTS5 同事务同步；
2. ``scope_exists_sql`` 与 ``scope.visible_chunk_ids`` 的可见集合完全一致；
3. 缓存失效只清受影响的 scope，不把其它课程的可见集合打掉。
"""

from __future__ import annotations

import threading

import pytest
from sqlmodel import Session

from app.services.knowledge import fts_index, retrieval, scope, vector_index
from app.services.knowledge.cache import invalidate_retrieval
from tests.conftest import add_document


@pytest.fixture(autouse=True)
def _clean_caches():
    """每个用例都从空缓存开始（缓存是模块级全局，会跨用例残留）。"""
    fts_index.invalidate_cache()
    vector_index.invalidate_cache()
    yield
    fts_index.invalidate_cache()
    vector_index.invalidate_cache()


def _cached(target) -> bool:
    return any(key[1] == target.cache_key for key in fts_index._visible_cache)


def _search_row(session: Session, chunk_id: int):
    return session.connection().exec_driver_sql(
        "SELECT search_text, doc_len FROM mm_chunk_search WHERE chunk_id=?",
        (int(chunk_id),),
    ).fetchone()


def test_chunk_write_syncs_search_and_fts(session: Session, corpus: dict):
    """create_chunk 写入后，search_text/doc_len 与 tokenize 完全一致，FTS 可召回。"""
    chunk = corpus["documents"][0]
    row = _search_row(session, int(chunk.id))
    assert row is not None
    expected = " ".join(retrieval.tokenize(chunk.content))
    assert row[0] == expected
    assert int(row[1]) == len(retrieval.tokenize(chunk.content))

    hits = fts_index.candidate_ids(
        session,
        scope.for_course(corpus["course"].course_uuid),
        retrieval.tokenize("机械臂"),
    )
    assert int(chunk.id) in hits


def test_chunk_delete_removes_search_and_fts(session: Session, corpus: dict):
    """删除正文后，索引行与倒排一起消失（外键 CASCADE + DELETE 触发器）。"""
    chunk = corpus["documents"][0]
    chunk_id = int(chunk.id)
    session.delete(chunk)
    session.commit()
    assert _search_row(session, chunk_id) is None
    count = session.connection().exec_driver_sql(
        "SELECT COUNT(*) FROM mm_chunk_fts WHERE mm_chunk_fts MATCH ?",
        ('"机械臂"',),
    ).one()[0]
    assert int(count) == 0


def test_scope_exists_sql_matches_visible_chunk_ids(session: Session, corpus: dict, other_course):
    """FTS5 的 EXISTS 过滤必须与 scope.visible_chunk_ids 完全同源。"""
    add_document(
        session, other_course, title="别的课程", text="液压泵的选型需要确定压力与流量。"
    )
    targets = [
        scope.GLOBAL_VISIBLE,
        scope.for_course(corpus["course"].course_uuid),
        scope.for_course(other_course.course_uuid),
        scope.for_points(corpus["course"].course_uuid, [int(corpus["point"].id)]),
    ]
    for target in targets:
        expected = scope.visible_chunk_ids(session, target) or set()
        sql, params = scope.scope_exists_sql(session, target, "s.chunk_id")
        rows = session.connection().exec_driver_sql(
            f"SELECT s.chunk_id FROM mm_chunk_search s WHERE {sql}", tuple(params)
        ).fetchall()
        assert {int(row[0]) for row in rows} == expected, target.cache_key


def test_selective_invalidation_keeps_other_courses(
    session: Session, corpus: dict, other_course
):
    """失效一门课，不能动另一门课已缓存的可见集合。"""
    mine = scope.for_course(corpus["course"].course_uuid)
    other = scope.for_course(other_course.course_uuid)
    fts_index.visible_chunk_ids(session, mine)
    fts_index.visible_chunk_ids(session, other)
    vector_index.load_matrix(session, other)
    assert _cached(mine) and _cached(other)
    assert f"course:{other.course_uuid}" in vector_index._scope_cache

    invalidate_retrieval([corpus["course"].course_uuid])

    assert not _cached(mine)
    assert _cached(other), "别的课程的可见集合不应被清"
    assert f"course:{other.course_uuid}" in vector_index._scope_cache, (
        "别的课程的向量 scope 视图不应被清"
    )


def test_global_visibility_survives_draft_course_import(session: Session, corpus: dict):
    """草稿课导入资料不影响全库可见集合，不该把全库可见缓存打掉。"""
    fts_index.visible_chunk_ids(session, scope.GLOBAL_VISIBLE)
    assert _cached(scope.GLOBAL_VISIBLE)

    invalidate_retrieval([corpus["course"].course_uuid], affects_global=False)
    assert _cached(scope.GLOBAL_VISIBLE)

    # 已发布课程的内容变化必须清全库可见集合（引用里的课程名、可见集合都会变）
    invalidate_retrieval([corpus["course"].course_uuid])
    assert not _cached(scope.GLOBAL_VISIBLE)


def test_published_course_edit_drops_global_visibility(session: Session, corpus: dict):
    """已发布课程新增内容后，全库可见集合缓存必须失效。"""
    fts_index.visible_chunk_ids(session, scope.GLOBAL_VISIBLE)
    add_document(
        session,
        corpus["course"],
        title="已发布课的新资料",
        text="已发布课程新增的内容，必须立即进入全库可见范围。",
    )
    assert not _cached(scope.GLOBAL_VISIBLE)


def test_concurrent_scope_stats_are_consistent(session: Session, corpus: dict):
    """多线程同时取同一 scope 的统计，结果一致且不抛错。"""
    target = scope.for_course(corpus["course"].course_uuid)
    results: list[tuple[int, tuple[tuple[str, int], ...]]] = []
    guard = threading.Lock()

    def worker() -> None:
        from app.db import engine

        with Session(engine) as thread_session:
            stats = fts_index.scope_stats(thread_session, target, ["机械臂", "关节", "量子"])
        with guard:
            results.append((stats.n_docs, tuple(sorted(stats.df.items()))))

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(results) == 5
    assert len({row for row in results}) == 1


def test_vectors_changed_clears_global_matrix(session: Session, corpus: dict):
    """删除/重建向量必须清全库矩阵；只改可见性时矩阵保留。"""
    from app.models import ChunkVector
    from app.services.knowledge import embedding, vector_index

    chunk_id = int(corpus["documents"][0].id)
    session.add(
        ChunkVector(
            chunk_id=chunk_id,
            model_name=embedding.MODEL_NAME,
            model_version=vector_index.MODEL_VERSION,
            dimension=embedding.EMBEDDING_DIM,
            vector_data=b"\x00" * (embedding.EMBEDDING_DIM * 4),
            content_hash=corpus["documents"][0].content_hash,
        )
    )
    session.commit()
    vector_index.load_matrix(session, scope.GLOBAL_VISIBLE)
    assert vector_index._global_cache is not None

    # 只改可见性：scope 视图可以失效，但全库矩阵保留。
    invalidate_retrieval([corpus["course"].course_uuid])
    assert vector_index._global_cache is not None

    # 向量行被删除/重建：全库矩阵必须清掉。
    invalidate_retrieval([corpus["course"].course_uuid], vectors_changed=True)
    assert vector_index._global_cache is None


def test_course_uuids_of_points_reports_published(session: Session, corpus: dict):
    """知识点 → 课程 uuid + 是否含已发布课程。"""
    uuids, published = scope.course_uuids_of_points(session, [corpus["point"].id])
    assert uuids == {corpus["course"].course_uuid}
    assert published is True

    empty_uuids, empty_published = scope.course_uuids_of_points(session, [])
    assert empty_uuids == set()
    assert empty_published is False

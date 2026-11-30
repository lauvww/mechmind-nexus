"""检索缓存的两条约定：单飞构建、按课程失效。

背景（实测）：一片课程范围的 BM25 索引在内存里约 80 KB/条，机械设计 9,844 条
≈ 1.3 GB。旧实现有两个问题：

1. ``load_index`` 先查缓存、释放锁、再建索引——冷启动时并发访问会各建一份；
2. 任何写入都 ``_cache.clear()`` 全清，改一门课的资料会让所有课程的下一次
   检索都重新冷启动。

这里的用例把这两条钉住：同一范围并发只建一次；失效只影响受影响的课程。
"""

from __future__ import annotations

import threading
import time

import pytest
from sqlmodel import Session

from app.config import Settings
from app.services.knowledge import retrieval, scope, vector_index
from app.services.knowledge.cache import invalidate_retrieval
from tests.conftest import add_document


@pytest.fixture(autouse=True)
def _clean_caches():
    """每个用例都从空缓存开始（缓存是模块级全局，会跨用例残留）。"""
    retrieval.invalidate_cache()
    vector_index.invalidate_cache()
    yield
    retrieval.invalidate_cache()
    vector_index.invalidate_cache()


def test_concurrent_cold_load_builds_once(monkeypatch):
    """5 个线程同时首次访问同一范围，只应触发一次构建，且拿到同一个对象。"""
    calls: list[str] = []
    guard = threading.Lock()

    def fake_build(_session, target):  # noqa: ANN001 - 替身，不碰数据库
        with guard:
            calls.append(target.cache_key)
        time.sleep(0.2)  # 放大竞争窗口
        return retrieval._CachedIndex(
            version=str(retrieval._global_version), chunks=[], bm25=None, doc_freq={}
        )

    monkeypatch.setattr(retrieval, "_build_index", fake_build)

    target = scope.for_course("course_concurrent")
    results: list[object] = []
    threads = [
        threading.Thread(target=lambda: results.append(retrieval.load_index(None, target)))
        for _ in range(5)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert calls == [target.cache_key], "同一范围只应构建一次"
    assert len(results) == 5
    assert len({id(item) for item in results}) == 1, "所有线程应拿到同一份索引"


def test_selective_invalidation_keeps_other_courses(
    session: Session, corpus: dict, other_course
):
    """失效一门课，不能动另一门课已建好的索引。"""
    mine = corpus["course"].course_uuid
    other = other_course.course_uuid
    retrieval.load_index(session, scope.for_course(mine))
    retrieval.load_index(session, scope.for_course(other))
    vector_index.load_matrix(session, scope.for_course(other))
    assert f"course:{mine}" in retrieval._cache
    assert f"course:{other}" in retrieval._cache
    assert f"course:{other}" in vector_index._cache

    invalidate_retrieval([mine])

    assert f"course:{mine}" not in retrieval._cache
    assert f"course:{other}" in retrieval._cache, "别的课程的 BM25 索引不应被清"
    assert f"course:{other}" in vector_index._cache, "别的课程的向量矩阵不应被清"


def test_global_index_survives_draft_course_import(session: Session, corpus: dict):
    """草稿课导入资料不影响全库可见集合，不该把全库索引打掉。"""
    retrieval.load_index(session, scope.GLOBAL_VISIBLE)
    assert "global" in retrieval._cache

    invalidate_retrieval([corpus["course"].course_uuid], affects_global=False)
    assert "global" in retrieval._cache

    # 已发布课程的内容变化必须清全库索引（引用里的课程名、可见集合都会变）
    invalidate_retrieval([corpus["course"].course_uuid])
    assert "global" not in retrieval._cache


def test_relation_change_only_drops_point_scopes(session: Session, corpus: dict):
    """知识点关系只影响知识点范围（scope_links 不用关系表）。"""
    course_uuid = corpus["course"].course_uuid
    kp_id = int(corpus["point"].id or 0)
    retrieval.load_index(session, scope.for_course(course_uuid))
    retrieval.load_index(session, scope.for_points(course_uuid, [kp_id]))

    invalidate_retrieval([], affects_global=False)

    assert f"course:{course_uuid}" in retrieval._cache
    assert not any(key.startswith("knowledge_point:") for key in retrieval._cache)


def test_import_into_draft_course_keeps_global_index(session: Session, corpus: dict):
    """真实写路径：给草稿课导入资料，不重建全库索引。"""
    from app.models import Course, CourseStatus

    course = session.get(Course, corpus["course"].id)
    course.status = CourseStatus.DRAFT
    session.add(course)
    session.commit()

    retrieval.load_index(session, scope.GLOBAL_VISIBLE)
    add_document(
        session,
        corpus["course"],
        title="草稿课的新资料",
        text="这是备课阶段的资料，尚未发布，不应进入全库检索范围。",
    )
    assert "global" in retrieval._cache, "草稿课导入不应清全库索引"


def test_published_course_edit_drops_global_index(session: Session, corpus: dict):
    """已发布课程的内容变化必须清全库索引，否则全库检索会漏掉新内容。"""
    retrieval.load_index(session, scope.GLOBAL_VISIBLE)
    add_document(
        session,
        corpus["course"],
        title="已发布课的新资料",
        text="已发布课程新增的内容，必须立即进入全库可见范围。",
    )
    assert "global" not in retrieval._cache


def test_course_uuids_of_points_reports_published(session: Session, corpus: dict):
    """知识点 → 课程 uuid + 是否含已发布课程。"""
    uuids, published = scope.course_uuids_of_points(session, [corpus["point"].id])
    assert uuids == {corpus["course"].course_uuid}
    assert published is True

    empty_uuids, empty_published = scope.course_uuids_of_points(session, [])
    assert empty_uuids == set()
    assert empty_published is False


def test_query_encoding_uses_single_thread():
    """服务进程默认 1 个 ONNX 线程：8 线程空闲时白烧 0.24 核，单条查询还更慢。"""
    assert Settings.model_fields["embedding_threads"].default == 1

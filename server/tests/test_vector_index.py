"""向量索引测试（真实模型 + 真实 SQLite）。

模型文件缺失时编码相关用例整体 skip；存储/矩阵/缓存相关用例用
随机单位向量，不依赖模型。
"""

from __future__ import annotations

import numpy as np
import pytest
from sqlmodel import Session, select

from app.config import settings
from app.models import ChunkVector, EmbeddingMeta, KnowledgeChunk, content_hash
from app.services.knowledge import embedding, ingestion, scope, vector_index
from tests.conftest import add_document


@pytest.fixture(scope="module")
def model_ready() -> bool:
    return embedding.LocalEmbedder(
        settings.embedding_path, threads=8, batch_size=16
    ).files_present()


def _needs_model() -> None:
    if not embedding.LocalEmbedder(
        settings.embedding_path, threads=8, batch_size=16
    ).files_present():
        pytest.skip(f"本地向量模型缺失：{settings.embedding_path}")


def _seed(session: Session, course, count: int = 3) -> list[int]:
    """写入并索引若干段互不相同的文本，返回文档 id。"""
    texts = [
        "滚动轴承的失效形式主要是疲劳点蚀和磨损。",
        "齿轮传动的失效形式包括轮齿折断、齿面点蚀和磨损。",
        "带传动依靠摩擦力传递动力，存在弹性滑动。",
    ][:count]
    ids = []
    for index, text in enumerate(texts):
        document = add_document(session, course, title=f"资料{index}", text=text)
        ids.append(int(document.id))
    return ids


def test_build_index_creates_one_vector_per_chunk(session: Session, course):
    """每个分块一行向量，维度 384、BLOB 长度 1536 字节。"""
    _needs_model()
    _seed(session, course)
    report = vector_index.build_index(session, course.course_uuid)
    assert report.encoded > 0
    assert report.failed == []

    rows = session.exec(select(ChunkVector)).all()
    assert len(rows) == report.encoded
    for row in rows:
        assert row.dimension == 384
        assert len(row.vector_data) == 384 * 4
        assert row.model_name == embedding.MODEL_NAME
        assert row.model_version == vector_index.MODEL_VERSION
        assert row.content_hash


def test_build_index_is_idempotent(session: Session, course):
    """重复建索引不会重复插入，第二次全部跳过。"""
    _needs_model()
    _seed(session, course)
    first = vector_index.build_index(session, course.course_uuid)
    second = vector_index.build_index(session, course.course_uuid)
    assert second.encoded == 0
    assert second.skipped == first.total
    assert len(session.exec(select(ChunkVector)).all()) == first.encoded


def test_rebuild_discards_and_recomputes(session: Session, course):
    """--rebuild 语义：先删后建，行数不变。"""
    _needs_model()
    _seed(session, course)
    first = vector_index.build_index(session, course.course_uuid)
    again = vector_index.build_index(session, course.course_uuid, force=True)
    assert again.removed == first.encoded
    assert again.encoded == first.total
    assert len(session.exec(select(ChunkVector)).all()) == first.total


def test_text_change_makes_vector_stale(session: Session, course):
    """分块正文被改写（chunk_id 不变）时，text_sha 不匹配会触发重算。"""
    _needs_model()
    _seed(session, course)
    vector_index.build_index(session, course.course_uuid)
    chunk = session.exec(select(KnowledgeChunk)).first()
    chunk.content = chunk.content + "（修订版）"
    from app.models import content_hash as compute_hash

    chunk.content_hash = compute_hash(chunk.content)
    session.add(chunk)
    session.commit()

    report = vector_index.build_index(session, course.course_uuid)
    assert report.encoded == 1
    assert report.skipped >= 1


def test_search_vectors_returns_semantic_neighbour(session: Session, course):
    """向量检索能按语义命中：问轴承 → 轴承那段排在齿轮前面。"""
    _needs_model()
    _seed(session, course)
    vector_index.build_index(session, course.course_uuid)
    hits = vector_index.search_text(
        session, "轴承用久了会坏吗", scope=scope.for_course(course.course_uuid), top_k=3
    )
    assert hits
    top_id, top_score = hits[0]
    top_chunk = session.get(KnowledgeChunk, top_id)
    assert "轴承" in top_chunk.content
    assert 0.0 < top_score <= 1.0
    # 分数降序
    assert all(hits[i][1] >= hits[i + 1][1] for i in range(len(hits) - 1))


def test_search_vectors_respects_candidate_filter(session: Session, course):
    """candidate_ids 限定后只返回集合内的分块。"""
    _needs_model()
    _seed(session, course)
    vector_index.build_index(session, course.course_uuid)
    all_hits = vector_index.search_text(session, "失效形式", scope=scope.for_course(course.course_uuid), top_k=3)
    allowed = [all_hits[0][0]]
    filtered = vector_index.search_vectors(
        session,
        embedding.encode_one("失效形式"),
        scope=scope.for_course(course.course_uuid),
        candidate_ids=allowed,
        top_k=3,
    )
    assert [chunk_id for chunk_id, _ in filtered] == allowed


def test_search_vectors_empty_index_returns_empty(session: Session, course):
    """没有向量时返回空列表，不是异常。"""
    _seed(session, course)
    assert vector_index.search_text(session, "轴承", scope=scope.for_course(course.course_uuid)) == []


def test_dimension_mismatch_raises(session: Session, course):
    """查询向量维度与索引不一致时明确报错，而不是算出乱七八糟的分数。"""
    _needs_model()
    _seed(session, course)
    vector_index.build_index(session, course.course_uuid)
    with pytest.raises(ValueError):
        vector_index.search_vectors(session, np.ones(8, dtype=np.float32), scope=scope.for_course(course.course_uuid))


def test_index_state_reports_missing(session: Session, course):
    """状态接口能报出缺多少块。"""
    _seed(session, course)
    state = vector_index.index_state(session)
    assert state["chunk_count"] >= 3
    assert state["vector_count"] == 0
    assert state["missing"] == state["chunk_count"]


def test_matrix_cache_is_invalidated(session: Session, course):
    """写向量后缓存失效，新数据立即可查（不用重启进程）。"""
    _needs_model()
    _seed(session, course)
    vector_index.build_index(session, course.course_uuid)
    before = vector_index.matrix_stats(session, scope.for_course(course.course_uuid))["rows"]
    vector_index.invalidate_cache()
    after = vector_index.matrix_stats(session, scope.for_course(course.course_uuid))["rows"]
    assert before == after > 0


def test_foreign_model_rows_are_ignored(session: Session, course):
    """别的模型写的向量不能被混进同一个余弦空间（否则等于随机排序）。"""
    _needs_model()
    _seed(session, course)
    vector_index.build_index(session, course.course_uuid)
    # 必须把**全部**行改成别的模型名：只改一行时，剩下的行仍然属于当前模型，
    # 矩阵里当然还应该有它们（旧版本只改第一行却断言 rows==0，是测试自身的错）。
    for row in session.exec(select(ChunkVector)).all():
        row.model_name = "other/model"
        session.add(row)
    session.commit()
    vector_index.invalidate_cache()
    assert vector_index.matrix_stats(session, scope.for_course(course.course_uuid))["rows"] == 0


def test_meta_signature_detects_corpus_change(session: Session, course):
    """资料重建分块后指纹变化，is_fresh 变 False。"""
    _needs_model()
    _seed(session, course)
    vector_index.build_index(session, course.course_uuid)
    assert vector_index.is_fresh(session, scope.for_course(course.course_uuid)) is True
    add_document(session, course, title="新资料", text="这是一段全新的资料，用于改变语料指纹。")
    assert vector_index.is_fresh(session, scope.for_course(course.course_uuid)) is False


def test_meta_rows_written(session: Session, course):
    """建索引后写入 signature/model/dim/built_at 元数据。"""
    _needs_model()
    _seed(session, course)
    vector_index.build_index(session, course.course_uuid)
    keys = {row.key for row in session.exec(select(EmbeddingMeta)).all()}
    # 单课构建只写课程签名，不覆盖全库 signature（P2-1）
    assert {"model", "dim", "built_at"} <= keys
    assert f"signature:course:{course.course_uuid}" in keys
    assert "signature" not in keys
    built_at = session.get(EmbeddingMeta, "built_at")
    assert built_at is not None and built_at.value.endswith("Z")


def test_meta_signature_detects_same_length_edit(session: Session, course):
    """正文长度不变但内容改了，指纹也必须变化（旧实现只看 sum(length)）。"""
    _needs_model()
    ids = _seed(session, course)
    vector_index.build_index(session, course.course_uuid)
    chunk = session.get(KnowledgeChunk, ids[0])
    assert chunk is not None
    edited = chunk.content[:-1] + ("磨" if chunk.content[-1] != "磨" else "损")
    assert len(edited) == len(chunk.content)
    chunk.content = edited
    chunk.content_hash = content_hash(edited)
    session.add(chunk)
    session.commit()
    assert vector_index.is_fresh(session, scope.for_course(course.course_uuid)) is False


def test_chunk_text_normalisation_drops_table_rules():
    """编码前的整形只删无意义的表格分隔线，不动公式符号。"""
    raw = "### 强度准则\n$$\\sigma \\leq \\frac{\\sigma_{lim}}{S}$$\n|---|---|\n| 字母 | 含义 |"
    cleaned = vector_index._chunk_text_for_embedding(raw)
    assert "---" not in cleaned
    assert "\\sigma" in cleaned
    assert "强度准则" in cleaned


def test_delete_vectors_removes_rows(session: Session, course):
    """删除分块时能连带删除向量。"""
    _needs_model()
    _seed(session, course)
    report = vector_index.build_index(session, course.course_uuid)
    ids = [row.chunk_id for row in session.exec(select(ChunkVector)).all()]
    assert ids
    assert vector_index.delete_vectors(session, ids) == len(ids)
    assert vector_index.index_state(session)["vector_count"] == 0
    assert report.encoded >= len(ids)

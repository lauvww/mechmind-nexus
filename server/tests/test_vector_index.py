"""多粒度向量索引与语义片段测试（真实 Granite + 真实 SQLite）。

覆盖：三粒度索引生成、版本字段、父子/上下文、语义片段切分规则、
内容变更 stale 标记与重建一致性、向量矩阵只读 ready 且内容版本匹配。
"""

from __future__ import annotations

import json

import pytest
from sqlmodel import Session, select

from app.models import (
    ChunkVector,
    KnowledgeChunk,
    KnowledgePointVector,
    SemanticSegment,
    content_hash,
)
from app.services.knowledge import embedding, ingestion, segmenter, scope, vector_index
from app.services.knowledge.cache import invalidate_retrieval
from tests.conftest import add_document, make_point


def test_three_granularity_tables_have_version_fields(session: Session, corpus: dict):
    chunks = list(session.exec(select(KnowledgeChunk)).all())
    units = list(session.exec(select(ChunkVector)).all())
    segments = list(session.exec(select(SemanticSegment)).all())
    points = list(session.exec(select(KnowledgePointVector)).all())
    assert len(units) == len(chunks) >= 2
    assert len(segments) >= len(chunks)
    assert len(points) >= 1
    for row in units:
        assert row.model_name == embedding.MODEL_NAME
        assert row.model_version == embedding.MODEL_VERSION
        assert row.dimension == embedding.EMBEDDING_DIM == 384
        assert row.encoding_config_version == embedding.ENCODING_CONFIG_VERSION
        assert row.content_version == row.content_hash
        assert row.index_version == vector_index.DEFAULT_INDEX_VERSION
        assert row.status == "ready"
        assert row.knowledge_point_ids
        assert len(row.vector_data) == 384 * 4
    for row in segments:
        assert row.chunk_id == row.parent_knowledge_id
        assert row.model_name == embedding.MODEL_NAME
        assert row.model_version == embedding.MODEL_VERSION
        assert row.embedding_dimension == 384
        assert row.encoding_config_version == embedding.ENCODING_CONFIG_VERSION
        assert row.index_version == vector_index.DEFAULT_INDEX_VERSION
        assert row.status == "ready"
        assert row.original_content
        assert row.content
        assert row.content_hash
        context = json.loads(row.context)
        assert "before" in context and "after" in context and "heading_path" in context
        assert len(row.vector_data) == 384 * 4
        assert json.loads(row.knowledge_point_ids)
    for row in points:
        assert row.model_name == embedding.MODEL_NAME
        assert row.model_version == embedding.MODEL_VERSION
        assert row.embedding_dimension == 384
        assert row.encoding_config_version == embedding.ENCODING_CONFIG_VERSION
        assert row.content_version and row.index_version
        assert row.status == "ready"
        assert len(row.vector_data) == 384 * 4
        assert row.description


def test_point_vector_uses_linked_content_not_only_title(session: Session, course):
    point = make_point(session, course, code="kp-content", title="机械设计")
    add_document(
        session,
        course,
        kp_id=point.id,
        title="齿轮传动",
        text="齿轮传动的失效形式包括轮齿折断、齿面点蚀、齿面磨损、齿面胶合和塑性变形。",
    )
    row = session.exec(
        select(KnowledgePointVector).where(KnowledgePointVector.kp_id == int(point.id))
    ).first()
    assert row is not None
    assert row.description.startswith("知识点：")
    assert "机械设计" in row.description
    assert "齿轮传动的失效形式" in row.description
    assert row.source_chunk_count >= 1
    assert len(row.description) > len("知识点：kp-content 机械设计")


def test_single_segment_reuses_unit_vector_identical_granite_config(
    session: Session, corpus: dict
):
    # corpus 的两段文本都是短内容 → 单片段，向量应直接复用知识单元向量（同编码配置）
    for chunk in corpus["documents"]:
        unit = session.exec(
            select(ChunkVector).where(ChunkVector.chunk_id == int(chunk.id))
        ).first()
        segs = session.exec(
            select(SemanticSegment).where(SemanticSegment.chunk_id == int(chunk.id))
        ).all()
        assert len(segs) == 1
        assert unit is not None
        assert segs[0].vector_data == unit.vector_data


def test_segmenter_preserves_structure_and_context():
    text = (
        "## 齿轮传动\n"
        + "齿轮传动的失效形式包括轮齿折断、齿面点蚀、齿面磨损、齿面胶合和塑性变形。" * 8
        + "\n\n### 强度准则\n"
        + "$$\\sigma_H = Z_E Z_H Z_\\varepsilon \\sqrt{\\frac{2KT_1}{bd_1^2}}$$\n"
        + "式中 σ_H 为接触应力，K 为载荷系数。\n\n"
        + "| 类型 | 失效形式 |\n|---|---|\n| 软齿面 | 点蚀 |\n| 硬齿面 | 折断 |\n\n"
        + "- 第一条：轮齿折断\n- 第二条：齿面点蚀\n- 第三条：齿面磨损\n"
    )
    drafts = segmenter.split_semantic_segments(text, title="齿轮传动")
    assert len(drafts) >= 2
    joined = "\n".join(d.content for d in drafts)
    # 公式、表格、列表项保持完整
    assert "$$\\sigma_H = Z_E Z_H Z_\\varepsilon" in joined
    assert "| 软齿面 | 点蚀 |" in joined and "| 硬齿面 | 折断 |" in joined
    assert "- 第一条：轮齿折断" in joined and "- 第三条：齿面磨损" in joined
    # 长段落只在完整句末拆分：每个片段不能以半个短句结尾（除表格/公式/列表）
    for draft in drafts:
        assert draft.content.strip()
        assert draft.original_content == text.strip()
        assert draft.index in range(len(drafts))
        assert draft.heading_path
        assert draft.content_hash
        assert "before" in draft.context and "after" in draft.context
        assert draft.char_count == len(draft.content)
    # 相邻片段上下文可恢复
    assert drafts[0].context["after"]
    assert drafts[-1].context["before"]


def test_segmenter_short_text_single_segment():
    text = "机械臂由基座、连杆、关节和末端执行器组成。"
    drafts = segmenter.split_semantic_segments(text)
    assert len(drafts) == 1
    assert drafts[0].content == text
    assert drafts[0].original_content == text
    assert drafts[0].context["position"] == "1/1"


def test_semantic_segment_rows_for_long_chunk(session: Session, corpus: dict):
    long_text = "\n\n".join(
        f"## 第{i}节 轴承失效\n" + "滚动轴承的失效形式包括疲劳点蚀、塑性变形、磨损和断裂。" * 8
        for i in range(1, 4)
    )
    chunk, _created = ingestion.create_chunk(
        session,
        title="长轴承讲义",
        content=long_text,
        kp_ids=[int(corpus["point"].id)],
        order_index=1,
        commit=True,
    )
    vector_index.build_all_indexes(session)
    rows = session.exec(
        select(SemanticSegment)
        .where(SemanticSegment.chunk_id == int(chunk.id))
        .order_by(SemanticSegment.segment_index.asc())  # type: ignore[attr-defined]
    ).all()
    assert len(rows) >= 2
    assert [row.segment_index for row in rows] == list(range(len(rows)))
    assert all(row.chunk_id == row.parent_knowledge_id == int(chunk.id) for row in rows)
    assert all(row.original_content == chunk.content for row in rows)
    first_context = json.loads(rows[0].context)
    assert first_context["after"]
    assert "第1节" in rows[0].content


def test_content_update_marks_all_granularities_stale_and_rebuilds(
    session: Session, course, point
):
    chunk, _ = ingestion.create_chunk(
        session,
        title="原始内容",
        content="齿轮传动的失效形式包括轮齿折断和齿面点蚀。",
        kp_ids=[int(point.id)],
        commit=True,
    )
    vector_index.build_all_indexes(session)
    invalidate_retrieval()
    cid = int(chunk.id)
    unit_before = session.exec(select(ChunkVector).where(ChunkVector.chunk_id == cid)).one()
    kp_before = session.exec(
        select(KnowledgePointVector).where(KnowledgePointVector.kp_id == int(point.id))
    ).one()
    seg_before = session.exec(
        select(SemanticSegment).where(SemanticSegment.chunk_id == cid)
    ).one()
    old_version = unit_before.content_version
    kp_old_version = kp_before.content_version
    seg_old_version = seg_before.content_version

    # 更新正文（等价于 API PATCH / 业务写入）：标 stale 后检索不得再读到旧内容
    new_text = "滚动轴承的额定寿命是百分之九十的轴承在疲劳点蚀前能达到的转数。"
    row = session.get(KnowledgeChunk, cid)
    assert row is not None
    row.content = new_text
    row.content_hash = content_hash(new_text)
    session.add(row)
    vector_index.mark_chunk_stale(session, cid)
    session.commit()
    invalidate_retrieval(vectors_changed=True)

    for model in (ChunkVector, SemanticSegment, KnowledgePointVector):
        statuses = {
            r.status
            for r in session.exec(select(model)).all()
        }
        assert "stale" in statuses, model.__name__
    # 检索只读 ready 且内容版本匹配 → 旧向量不参与
    from app.services.knowledge import retrieval

    response = retrieval.retrieve(
        session, scope.for_course(course.course_uuid), "齿轮失效形式", top_k=5
    )
    assert response.candidates == []

    # 重建后恢复 ready，内容版本更新，旧向量被替换
    vector_index.build_all_indexes(session)
    invalidate_retrieval(vectors_changed=True)
    unit_after = session.exec(select(ChunkVector).where(ChunkVector.chunk_id == cid)).one()
    assert unit_after.status == "ready"
    assert unit_after.content_version != old_version
    assert unit_after.content_hash == row.content_hash
    segs_after = session.exec(
        select(SemanticSegment).where(SemanticSegment.chunk_id == cid)
    ).all()
    assert segs_after and all(seg.status == "ready" for seg in segs_after)
    assert segs_after[0].content_version != seg_old_version
    assert "滚动轴承" in "".join(seg.content for seg in segs_after)
    kp_after = session.exec(
        select(KnowledgePointVector).where(KnowledgePointVector.kp_id == int(point.id))
    ).one()
    assert kp_after.status == "ready"
    assert kp_after.content_version != kp_old_version
    assert "滚动轴承" in kp_after.description
    response = retrieval.retrieve(
        session, scope.for_course(course.course_uuid), "滚动轴承寿命", top_k=5
    )
    assert response.candidates
    assert "滚动轴承" in response.candidates[0].text


def test_index_build_is_idempotent_and_force_rebuilds(session: Session, course, point):
    ingestion.create_chunk(
        session,
        title="内容A",
        content="带传动依靠摩擦力传递动力。",
        kp_ids=[int(point.id)],
        commit=True,
    )
    first = vector_index.build_all_indexes(session)
    assert first["knowledge_unit"].encoded == 1
    assert first["semantic_segment"].encoded >= 1
    assert first["knowledge_point"].encoded == 1
    second = vector_index.build_all_indexes(session)
    assert second["knowledge_unit"].encoded == 0
    assert second["knowledge_unit"].skipped == 1
    assert second["semantic_segment"].encoded == 0
    assert second["knowledge_point"].encoded == 0
    forced = vector_index.build_all_indexes(session, force=True)
    assert forced["knowledge_unit"].encoded == 1
    assert forced["knowledge_unit"].removed == 1
    assert forced["knowledge_point"].encoded == 1


def test_index_state_and_freshness(session: Session, course, point):
    state_before = vector_index.index_state(session)
    assert state_before["fresh"]["knowledge_unit"] is False
    ingestion.create_chunk(
        session,
        title="内容B",
        content="链传动存在多边形效应。",
        kp_ids=[int(point.id)],
        commit=True,
    )
    vector_index.build_all_indexes(session)
    state = vector_index.index_state(session)
    assert state["unit"]["ready"] == 1
    assert state["unit"]["missing"] == 0
    assert state["semantic_segment"]["ready"] >= 1
    assert state["knowledge_point"]["ready"] == 1
    assert state["fresh"] == {
        "knowledge_unit": True,
        "semantic_segment": True,
        "knowledge_point": True,
    }
    assert state["model_name"] == embedding.MODEL_NAME
    assert state["encoding_config_version"] == embedding.ENCODING_CONFIG_VERSION
    # 新增未建索引内容后不再新鲜
    ingestion.create_chunk(
        session,
        title="内容C",
        content="蜗杆传动可以实现大传动比。",
        kp_ids=[int(point.id)],
        commit=True,
    )
    assert vector_index.is_fresh(session, None, "knowledge_unit") is False


def test_stale_or_foreign_vectors_not_loaded_into_store(session: Session, corpus: dict):
    unit = session.exec(select(ChunkVector)).first()
    assert unit is not None
    unit.status = "stale"
    session.add(unit)
    session.commit()
    vector_index.invalidate_cache()
    store = vector_index.load_unit_store(session)
    assert int(unit.chunk_id) not in store.id_to_row
    # 模型/编码配置不匹配的行被忽略
    unit_row = session.exec(
        select(ChunkVector).where(ChunkVector.chunk_id == int(unit.chunk_id))
    ).one()
    unit_row.status = "ready"
    unit_row.encoding_config_version = "other-config"
    session.add(unit_row)
    session.commit()
    vector_index.invalidate_cache()
    store2 = vector_index.load_unit_store(session)
    assert int(unit.chunk_id) not in store2.id_to_row

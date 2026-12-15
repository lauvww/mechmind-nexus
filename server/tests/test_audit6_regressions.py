"""审计 6 回归测试：并发、PATCH null、孤儿内容、路径绑定、时间与媒体。

覆盖范围：
- P1-6 掌握度并发（原子 upsert，首次插入与已有记录都不能丢 attempts）；
- P1-7 路径并发（唯一索引冲突重试，最终只有一条 active）；
- P2-1 asset / LLM 供应商显式 null 返回 422，可空列仍可清空；
- P2-2 审核资源不再全局绑定其他用户的路径步骤；
- P2-3 孤儿 chunk 权限、kp_ids=[] 422、更新后响应 kp_ids 最新；
- P2-4 删课程复用 ORM 行并清理孤儿题目；
- P2-5 接口时间带 Z、trace/built_at 用 UTC；
- P2-6 lifespan 启动回收 stale running；
- P2-7 媒体写盘不跨线程，重复内容共享路径；
- 其余 J 项：for_points 空集合报错、retryable 结构化、RRF 分支移除、抽取式引用编号。
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.db import engine
from app.main import app
from app.models import (
    AgentRun,
    Asset3D,
    ChunkKnowledgePoint,
    Course,
    CourseStatus,
    KnowledgeChunk,
    KnowledgePoint,
    LearningPath,
    LearningPathStep,
    LearningResource,
    MasteryRecord,
    MediaFile,
    QuizAttempt,
    QuizItem,
    content_hash,
)
from app.services.agents import assess as assess_agent
from app.services.agents import path as path_agent
from app.services.agents import tutor as tutor_agent
from app.services.knowledge import retrieval, scope
from app.services.llm import gateway
from app.services.llm.gateway import LLMCallError


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _create_quiz(session: Session, course: Course, point: KnowledgePoint, teacher) -> tuple[LearningResource, QuizItem]:
    """直接落一份测验资源与一道单选题（不依赖 LLM）。"""
    resource = LearningResource(
        course_uuid=course.course_uuid,
        kp_id=point.id,
        owner_user_id=int(teacher.id),
        resource_type="quiz",
        title="并发批改测验",
        content={"questions": []},
        citations=[{"index": 1, "chunk_id": 1, "kp_id": point.id, "title": "t", "excerpt": "x"}],
        status="approved",
    )
    session.add(resource)
    session.commit()
    session.refresh(resource)
    item = QuizItem(
        resource_id=resource.id,
        kp_id=point.id,
        question_type="single_choice",
        stem="机械臂由哪些部分组成？",
        options=["基座、连杆、关节", "只有电机"],
        answer="A",
        explanation="基座、连杆、关节与末端执行器。",
    )
    session.add(item)
    session.commit()
    session.refresh(item)
    return resource, item


def _mastery_row(session: Session, user_id: int, kp_id: int) -> MasteryRecord | None:
    return session.exec(
        select(MasteryRecord).where(
            MasteryRecord.user_id == user_id, MasteryRecord.kp_id == kp_id
        )
    ).first()


# ---------------------------------------------------------------------------
# P1-6 掌握度并发
# ---------------------------------------------------------------------------


def test_concurrent_first_mastery_insert_is_atomic(
    session: Session, course, point, student, monkeypatch: pytest.MonkeyPatch
):
    """首次并发插入：不能撞唯一约束 500，attempts 必须是 2。"""
    barrier = threading.Barrier(2)
    original = assess_agent.apply_mastery_score
    user_id = int(student.id)
    kp_id = int(point.id)

    def synchronized(*args, **kwargs):
        barrier.wait(timeout=10)
        return original(*args, **kwargs)

    monkeypatch.setattr(assess_agent, "apply_mastery_score", synchronized)

    def worker() -> None:
        with Session(engine) as own:
            assess_agent.apply_mastery_score(
                own, user_id=user_id, kp_id=kp_id, score=0.5
            )
            own.commit()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(worker) for _ in range(2)]
        for future in futures:
            future.result(timeout=30)

    row = _mastery_row(session, int(student.id), int(point.id))
    assert row is not None
    assert row.attempts == 2
    assert row.mastery == pytest.approx(0.5, abs=1e-6)


def test_apply_mastery_score_returns_correct_before_after(
    session: Session, course, point, student
):
    """顺序更新：before/after/attempts/last_score 与 EMA 语义一致。"""
    user_id = int(student.id)
    kp_id = int(point.id)
    session.add(
        MasteryRecord(
            user_id=user_id,
            kp_id=kp_id,
            mastery=0.5,
            attempts=1,
            last_score=0.5,
        )
    )
    session.commit()

    change = assess_agent.apply_mastery_score(
        session, user_id=user_id, kp_id=kp_id, score=1.0
    )
    session.commit()
    assert change["before"] == 0.5
    assert change["after"] == pytest.approx(0.7, abs=1e-6)
    assert change["attempts"] == 2
    assert change["last_score"] == 1.0


def test_concurrent_assessment_mastery_keeps_both_attempts(
    session: Session, course, point, teacher, student
):
    """两个独立 Session 同时批改同一 user+kp：attempts=2，EMA 算两次。"""
    resource, item = _create_quiz(session, course, point, teacher)
    user_id = int(student.id)
    course_uuid = course.course_uuid
    resource_id = int(resource.id)
    item_id = int(item.id)
    session.add(
        MasteryRecord(
            user_id=user_id,
            kp_id=int(point.id),
            mastery=0.2,
            attempts=0,
            last_score=0.2,
        )
    )
    session.commit()

    start = threading.Barrier(2)

    def submit() -> dict:
        start.wait(timeout=15)
        with Session(engine) as own:
            return assess_agent.run_assessment(
                own,
                user_id=user_id,
                course_uuid=course_uuid,
                resource_id=resource_id,
                answers=[{"quiz_item_id": item_id, "answer": "B"}],
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(submit) for _ in range(2)]
        results = [future.result(timeout=60) for future in futures]

    assert all("error" not in result for result in results)
    row = _mastery_row(session, int(student.id), int(point.id))
    assert row is not None
    assert row.attempts == 2
    # 0.2 →(0 分) 0.12 →(0 分) 0.072；两次 EMA 都不能丢。
    assert row.mastery == pytest.approx(0.072, abs=1e-6)
    attempts = session.exec(
        select(QuizAttempt).where(QuizAttempt.user_id == int(student.id))
    ).all()
    assert len(attempts) == 2


# ---------------------------------------------------------------------------
# P1-7 路径并发
# ---------------------------------------------------------------------------


def test_concurrent_path_generation_keeps_single_active(
    session: Session, course, point, second_point, student, monkeypatch: pytest.MonkeyPatch
):
    """两个请求同时生成同一 user+course：无 500，最终一条 active、步骤完整。"""
    barrier = threading.Barrier(2)
    original = path_agent._persist_path
    user_id = int(student.id)
    course_uuid = course.course_uuid

    def synchronized(*args, **kwargs):
        barrier.wait(timeout=20)
        return original(*args, **kwargs)

    monkeypatch.setattr(path_agent, "_persist_path", synchronized)

    def generate() -> dict:
        with Session(engine) as own:
            return path_agent.run_path_generation(
                own, user_id=user_id, course_uuid=course_uuid
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(generate) for _ in range(2)]
        results = [future.result(timeout=90) for future in futures]

    assert all(result.get("path_id") for result in results)
    paths = list(
        session.exec(
            select(LearningPath).where(
                LearningPath.user_id == int(student.id),
                LearningPath.course_uuid == course.course_uuid,
            )
        ).all()
    )
    active = [row for row in paths if row.status == "active"]
    assert len(active) == 1
    steps = list(
        session.exec(
            select(LearningPathStep).where(LearningPathStep.path_id == active[0].id)
        ).all()
    )
    assert len(steps) == len(results[0]["steps"]) or len(steps) == len(results[1]["steps"])
    assert len(steps) >= 2


def test_path_generation_conflict_maps_to_409(
    client: TestClient, student_headers, course, monkeypatch: pytest.MonkeyPatch
):
    """重试后仍冲突：服务抛领域异常，API 返回 409 而不是 500。"""
    def always_conflict(*args, **kwargs):  # noqa: ANN002, ANN003
        raise path_agent.PathGenerationConflict("conflict")

    monkeypatch.setattr(path_agent, "run_path_generation", always_conflict)
    response = client.post(
        "/api/v1/mechmind/paths/generate",
        json={"course_uuid": course.course_uuid},
        headers=student_headers,
    )
    assert response.status_code == 409
    assert "稍后重试" in response.json()["detail"]


# ---------------------------------------------------------------------------
# P2-1 asset / provider 显式 null
# ---------------------------------------------------------------------------


def test_asset_patch_rejects_null_for_not_null_columns(
    client: TestClient, session: Session, course, teacher, teacher_headers
):
    asset = Asset3D(
        course_uuid=course.course_uuid,
        owner_id=int(teacher.id),
        name="测试模型",
        glb_path="",
        manifest={},
        hotspots=[],
        status="draft",
    )
    session.add(asset)
    session.commit()
    session.refresh(asset)
    url = f"/api/v1/mechmind/assets3d/{asset.id}"

    assert client.patch(url, json={"name": None}, headers=teacher_headers).status_code == 422
    assert client.patch(url, json={"glb_path": None}, headers=teacher_headers).status_code == 422
    assert client.patch(url, json={"manifest": None}, headers=teacher_headers).status_code == 422
    assert client.patch(url, json={"status": None}, headers=teacher_headers).status_code == 422

    # 可空列允许显式 null 清空；旧 kp_id 兼容字段已移除，不再是资产输出字段
    cleared = client.patch(url, json={"category_id": None}, headers=teacher_headers)
    assert cleared.status_code == 200
    assert cleared.json()["category_id"] is None
    assert "kp_id" not in cleared.json()


def test_provider_patch_rejects_null_for_required_columns(
    client: TestClient, admin_headers
):
    created = client.post(
        "/api/v1/mechmind/admin/llm/providers",
        json={"name": "审计供应商", "base_url": "https://api.openai.com/v1"},
        headers=admin_headers,
    )
    assert created.status_code == 200, created.text
    provider_id = created.json()["id"]
    url = f"/api/v1/mechmind/admin/llm/providers/{provider_id}"

    assert client.patch(url, json={"name": None}, headers=admin_headers).status_code == 422
    assert client.patch(url, json={"base_url": None}, headers=admin_headers).status_code == 422
    assert client.patch(url, json={"model_fast": None}, headers=admin_headers).status_code == 422
    assert client.patch(url, json={"is_enabled": None}, headers=admin_headers).status_code == 422

    # 空字符串是合法的"清空模型名"，不是 null
    cleared = client.patch(url, json={"model_fast": ""}, headers=admin_headers)
    assert cleared.status_code == 200
    assert cleared.json()["model_fast"] == ""


# ---------------------------------------------------------------------------
# P2-2 审核不跨用户绑定路径步骤
# ---------------------------------------------------------------------------


def test_review_does_not_bind_other_users_path_steps(
    client: TestClient,
    session: Session,
    course,
    point,
    teacher,
    student,
    teacher_headers,
):
    resource = LearningResource(
        course_uuid=course.course_uuid,
        kp_id=point.id,
        owner_user_id=int(teacher.id),
        resource_type="doc",
        title="待审资源",
        content={"sections": []},
        citations=[{"index": 1, "chunk_id": 1, "kp_id": point.id, "title": "t", "excerpt": "x"}],
        status="draft",
    )
    path = LearningPath(
        user_id=int(student.id),
        course_uuid=course.course_uuid,
        goal="学生自己的路径",
        rationale="",
        status="active",
    )
    session.add(resource)
    session.add(path)
    session.commit()
    session.refresh(resource)
    session.refresh(path)
    step = LearningPathStep(
        path_id=int(path.id),
        order_index=1,
        kp_id=int(point.id),
        action="learn",
        est_minutes=30,
    )
    session.add(step)
    session.commit()
    session.refresh(step)

    response = client.post(
        f"/api/v1/mechmind/resources/{resource.id}/review",
        json={"decision": "approve", "note": "通过"},
        headers=teacher_headers,
    )
    assert response.status_code == 200, response.text
    session.expire_all()
    assert session.get(LearningPathStep, step.id).resource_id is None


# ---------------------------------------------------------------------------
# P2-3 孤儿 chunk / kp_ids
# ---------------------------------------------------------------------------


def _orphan_chunk(session: Session) -> KnowledgeChunk:
    chunk = KnowledgeChunk(
        title="无归属内容",
        content="这段内容没有任何知识点关联。",
        content_hash=content_hash("这段内容没有任何知识点关联。"),
        status="published",
        quality_status="approved",
    )
    session.add(chunk)
    session.commit()
    session.refresh(chunk)
    return chunk


def test_orphan_chunk_only_admin_can_read(
    client: TestClient,
    session: Session,
    student_headers,
    admin_headers,
):
    chunk = _orphan_chunk(session)
    url = f"/api/v1/mechmind/knowledge/chunks/{chunk.id}"
    assert client.get(url, headers=student_headers).status_code == 404
    admin = client.get(url, headers=admin_headers)
    assert admin.status_code == 200
    assert admin.json()["content"] == chunk.content
    assert admin.json()["kp_ids"] == []


def test_chunk_readable_when_any_linked_course_is_visible(
    client: TestClient,
    session: Session,
    corpus: dict,
    student_headers,
):
    """多关联时只要有一门可见课程即可读；只有草稿关联的则 404。"""
    draft = Course(
        name="他人草稿课程",
        category="机械基础与设计",
        description="",
        status=CourseStatus.DRAFT,
        owner_id=1,
    )
    session.add(draft)
    session.commit()
    session.refresh(draft)
    draft_point = KnowledgePoint(
        course_id=int(draft.id),
        code="9.9",
        title="草稿知识点",
        chapter_no=9,
        sort_order=9,
    )
    session.add(draft_point)
    session.commit()
    session.refresh(draft_point)

    shared = corpus["documents"][0]
    session.add(
        ChunkKnowledgePoint(
            chunk_id=int(shared.id),
            kp_id=int(draft_point.id),
            relation_type="supplementary",
            review_status="approved",
        )
    )
    draft_only = KnowledgeChunk(
        title="只在草稿课里的内容",
        content="只关联他人草稿课程的知识点。",
        content_hash=content_hash("只关联他人草稿课程的知识点。"),
        status="published",
        quality_status="approved",
    )
    session.add(draft_only)
    session.commit()
    session.refresh(draft_only)
    session.add(
        ChunkKnowledgePoint(
            chunk_id=int(draft_only.id),
            kp_id=int(draft_point.id),
            relation_type="core",
            review_status="approved",
        )
    )
    session.commit()

    assert (
        client.get(
            f"/api/v1/mechmind/knowledge/chunks/{shared.id}", headers=student_headers
        ).status_code
        == 200
    )
    assert (
        client.get(
            f"/api/v1/mechmind/knowledge/chunks/{draft_only.id}", headers=student_headers
        ).status_code
        == 404
    )


def test_chunk_patch_rejects_empty_kp_ids(client: TestClient, corpus: dict, teacher_headers):
    chunk = corpus["documents"][0]
    response = client.patch(
        f"/api/v1/mechmind/knowledge/chunks/{chunk.id}",
        json={"kp_ids": []},
        headers=teacher_headers,
    )
    assert response.status_code == 422


def test_chunk_patch_returns_fresh_kp_ids(
    client: TestClient, corpus: dict, second_point, teacher_headers
):
    chunk = corpus["documents"][0]
    response = client.patch(
        f"/api/v1/mechmind/knowledge/chunks/{chunk.id}",
        json={"kp_ids": [int(second_point.id)]},
        headers=teacher_headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["kp_ids"] == [int(second_point.id)]


# ---------------------------------------------------------------------------
# P2-4 删除课程
# ---------------------------------------------------------------------------


def test_delete_course_removes_orphan_quiz_items(
    client: TestClient, session: Session, teacher, teacher_headers
):
    course = Course(
        name="待删课程",
        category="机械基础与设计",
        description="",
        status=CourseStatus.DRAFT,
        owner_id=int(teacher.id),
    )
    session.add(course)
    session.commit()
    session.refresh(course)
    point = KnowledgePoint(
        course_id=int(course.id),
        code="1.1",
        title="可删知识点",
        chapter_no=1,
        sort_order=1,
    )
    session.add(point)
    session.commit()
    session.refresh(point)
    orphan_item = QuizItem(
        resource_id=None,
        kp_id=int(point.id),
        question_type="single_choice",
        stem="孤儿题目",
        options=["A", "B"],
        answer="A",
    )
    session.add(orphan_item)
    session.commit()
    session.refresh(orphan_item)

    course_id = int(course.id)
    orphan_item_id = int(orphan_item.id)
    response = client.delete(f"/api/v1/mechmind/courses/{course.course_uuid}", headers=teacher_headers)
    assert response.status_code == 200, response.text
    session.expire_all()
    assert session.get(Course, course_id) is None
    assert session.get(QuizItem, orphan_item_id) is None


# ---------------------------------------------------------------------------
# P2-5 时间统一带 Z
# ---------------------------------------------------------------------------



def test_iso_utc_converts_aware_to_utc_z():
    """带时区的 datetime 必须换算成 UTC 再补 Z，不能直接截掉 +08:00。"""
    from datetime import datetime, timedelta, timezone

    from app.core.time import iso_utc

    aware = datetime(2026, 11, 30, 20, 0, tzinfo=timezone(timedelta(hours=8)))
    assert iso_utc(aware) == "2026-11-30T12:00:00Z"
    naive = datetime(2026, 11, 30, 12, 0)
    assert iso_utc(naive) == "2026-11-30T12:00:00Z"
    assert iso_utc(None) is None


def test_api_datetimes_end_with_z(client: TestClient, student_headers, course, point):
    response = client.get(f"/api/v1/mechmind/courses/{course.course_uuid}", headers=student_headers)
    assert response.status_code == 200
    course_payload = response.json()["course"]
    assert course_payload["created_at"].endswith("Z")
    assert course_payload["updated_at"].endswith("Z")


def test_trace_timestamp_is_utc_z():
    from app.services.agents.runtime import TraceRecorder

    event = TraceRecorder("assess").emit_sync("agent_start", "开始")
    assert event["at"].endswith("Z")
    parsed = datetime.fromisoformat(event["at"].replace("Z", "+00:00"))
    now = datetime.now(timezone.utc)
    assert abs((now - parsed).total_seconds()) < 10


# ---------------------------------------------------------------------------
# P2-6 lifespan
# ---------------------------------------------------------------------------


def test_lifespan_recovers_stale_running(session: Session):
    stale = AgentRun(user_id=1, agent_type="tutor", status="running")
    session.add(stale)
    session.commit()
    session.refresh(stale)

    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200

    session.expire_all()
    recovered = session.get(AgentRun, stale.id)
    assert recovered is not None
    assert recovered.status == "failed"
    assert recovered.finished_at is not None


# ---------------------------------------------------------------------------
# P2-7 媒体
# ---------------------------------------------------------------------------


def test_media_upload_dedupes_same_content(
    client: TestClient, session: Session, student_headers
):
    payload = b"same content for content-addressed storage"
    first = client.post(
        "/api/media",
        files={"file": ("a.txt", payload, "text/plain")},
        headers=student_headers,
    )
    second = client.post(
        "/api/media",
        files={"file": ("b.txt", payload, "text/plain")},
        headers=student_headers,
    )
    assert first.status_code == second.status_code == 200
    download = client.get(first.json()["url"], headers=student_headers)
    assert download.status_code == 200
    assert download.content == payload

    rows = list(
        session.exec(
            select(MediaFile).where(
                MediaFile.media_uuid.in_(
                    [first.json()["media_uuid"], second.json()["media_uuid"]]
                )
            )
        ).all()
    )
    assert len(rows) == 2
    assert len({row.stored_path for row in rows}) == 1


# ---------------------------------------------------------------------------
# 其余 P2（J）
# ---------------------------------------------------------------------------


def test_for_points_rejects_empty_kp_ids(course):
    with pytest.raises(ValueError):
        scope.for_points(course.course_uuid, [])


def test_retryable_is_structured_not_text_matched():
    assert gateway._is_non_retryable(LLMCallError("bad json", retryable=False)) is True
    assert gateway._is_non_retryable(LLMCallError("boom", status_code=401)) is True
    assert gateway._is_non_retryable(LLMCallError("boom", status_code=500)) is False
    # 文案里恰好出现旧关键词不再影响判定
    assert gateway._is_non_retryable(ValueError("LLM 返回非 JSON 响应")) is False


def test_retrieval_fusion_is_configured_and_old_hybrid_removed():
    """旧 hybrid/BM25 模块已删除；融合参数收口到 RetrievalConfig。"""
    import importlib
    import inspect

    for legacy in ("app.services.knowledge.hybrid", "app.services.knowledge.fts_index"):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(legacy)
    parameters = inspect.signature(retrieval.retrieve).parameters
    assert "scope" in parameters and "config" in parameters
    config = retrieval.RetrievalConfig()
    assert config.rrf_k > 0
    assert config.segment_weight >= config.unit_weight >= config.kp_weight


def test_extractive_answer_numbers_only_emitted_citations():
    candidates = [
        SimpleNamespace(text="   ", course_title="空块", title="空块"),
        SimpleNamespace(text="第一段有效原文", course_title="课程甲", title="资料甲"),
        SimpleNamespace(text="第二段有效原文", course_title="课程乙", title="资料乙"),
    ]
    answer = tutor_agent.extractive_answer(candidates)
    assert "[1] 《课程甲》" in answer
    assert "[2] 《课程乙》" in answer
    assert "[3]" not in answer
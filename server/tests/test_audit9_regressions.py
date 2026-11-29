"""审计 9 回归：路径状态机、章节正文分页/顺序、owner 转移、focus 降级、去重复用。

覆盖本轮 P0/P1 修复的可观察行为，不依赖生产库。
"""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlmodel import Session, select

from app.models import (
    ChunkKnowledgePoint,
    Course,
    KnowledgeChunk,
    KnowledgePointProgress,
    LearningPath,
    LearningPathStep,
    User,
    UserRole,
)
from app.models.course import PointStatus
from app.services.agents import tutor as tutor_agent
from app.services.knowledge import scope
from tests.conftest import add_document, make_point, make_user


def _generate_path(client: TestClient, headers: dict, course_uuid: str) -> dict:
    response = client.post(
        "/api/v1/mechmind/paths/generate",
        json={"course_uuid": course_uuid},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_archived_path_cannot_be_completed(
    client: TestClient, student_headers, course, point, second_point, session: Session
):
    """归档/已完成路径是历史记录：完成步骤必须 409，不能复活路径或写章节进度。"""
    generated = _generate_path(client, student_headers, course.course_uuid)
    step = generated["steps"][0]

    path = session.get(LearningPath, generated["path_id"])
    assert path is not None
    path.status = "archived"
    session.add(path)
    session.commit()

    response = client.post(
        f"/api/v1/mechmind/paths/steps/{step['id']}/complete",
        headers=student_headers,
    )
    assert response.status_code == 409, response.text

    session.expire_all()
    path = session.get(LearningPath, generated["path_id"])
    assert path.status == "archived"
    step_row = session.get(LearningPathStep, step["id"])
    assert step_row.status != "completed"


def test_complete_step_is_idempotent_for_completed_at(
    client: TestClient, student_headers, course, point, second_point, session: Session
):
    generated = _generate_path(client, student_headers, course.course_uuid)
    step = generated["steps"][0]
    first = client.post(
        f"/api/v1/mechmind/paths/steps/{step['id']}/complete", headers=student_headers
    )
    assert first.status_code == 200, first.text
    stamp = first.json()["completed_at"]

    second = client.post(
        f"/api/v1/mechmind/paths/steps/{step['id']}/complete", headers=student_headers
    )
    assert second.status_code == 200, second.text
    assert second.json()["completed_at"] == stamp


def test_complete_progress_is_atomic_under_concurrency(
    client: TestClient, student_headers, course, point, session: Session
):
    """同一用户并发首次进入章节不能抛唯一约束异常（ON CONFLICT 原子 upsert）。"""
    import threading

    from sqlmodel import Session as OrmSession

    from app.db import engine
    from app.services.agents import progress as progress_service

    student = session.exec(
        select(User).where(User.email == "student@test.edu.cn")
    ).first()
    assert student is not None
    # 线程启动前取好 id：commit 会让 ORM 属性过期，子线程里再读会去用主会话
    # 的连接（"session is provisioning a new connection" 正是这么来的）。
    user_id = int(student.id)
    point_id = int(point.id)

    # 清掉可能存在的旧记录，确保本轮真的是"并发首次创建"
    session.exec(
        delete(KnowledgePointProgress).where(
            KnowledgePointProgress.user_id == user_id,
            KnowledgePointProgress.knowledge_point_id == point_id,
        )
    )
    session.commit()

    errors: list[str] = []
    barrier = threading.Barrier(6)

    def worker() -> None:
        with OrmSession(engine) as worker_session:
            barrier.wait()
            try:
                # 模拟双击/双标签页：多个请求同一时刻首触同一章节
                progress_service.touch_progress(
                    worker_session, user_id=user_id, point_id=point_id
                )
            except Exception as exc:  # noqa: BLE001 - 测试要收集所有异常
                errors.append(f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors, errors
    session.expire_all()
    rows = session.exec(
        select(KnowledgePointProgress).where(
            KnowledgePointProgress.user_id == user_id,
            KnowledgePointProgress.knowledge_point_id == point_id,
        )
    ).all()
    assert len(rows) == 1
    assert rows[0].status == "in_progress"
    assert rows[0].completed_at is None


def test_chapter_sections_pagination_and_order_index(
    client: TestClient, student_headers, course, point, session: Session
):
    """正文分页返回按 order_index 的真实顺序，且不按标题重排。"""
    rows = [
        ("zzz 第一节", "第一节正文"),
        ("aaa 第二节", "第二节正文"),
        ("mmm 第三节", "第三节正文"),
    ]
    for index, (title, text) in enumerate(rows, start=1):
        chunk, _ = __import__(
            "app.services.knowledge.ingestion", fromlist=["create_chunk"]
        ).create_chunk(
            session,
            title=title,
            content=text,
            kp_ids=[int(point.id)],
            order_index=index,
            commit=False,
        )
        assert chunk.id is not None
    session.commit()

    page = client.get(
        f"/api/v1/mechmind/courses/{course.course_uuid}/chapters/{point.id}/sections/core",
        params={"offset": 0, "limit": 2},
        headers=student_headers,
    )
    assert page.status_code == 200, page.text
    body = page.json()
    assert body["total"] == 3
    assert [item["title"] for item in body["items"]] == [rows[0][0], rows[1][0]]
    assert [item["index"] for item in body["items"]] == [0, 1]

    rest = client.get(
        f"/api/v1/mechmind/courses/{course.course_uuid}/chapters/{point.id}/sections/core",
        params={"offset": 2, "limit": 2},
        headers=student_headers,
    )
    assert [item["title"] for item in rest.json()["items"]] == [rows[2][0]]


def test_chapter_detail_returns_summary_not_full_body(
    client: TestClient, student_headers, course, point, session: Session
):
    for index in range(25):
        add_document(
            session,
            course,
            title=f"内容{index:02d}",
            text=f"这是第 {index} 条正文，用于验证首屏只返回摘要。",
            kp_id=point.id,
        )
    response = client.get(
        f"/api/v1/mechmind/courses/{course.course_uuid}/chapters/{point.id}",
        headers=student_headers,
    )
    assert response.status_code == 200, response.text
    sections = response.json()["sections"]
    assert sections["core"]["total"] == 25
    assert len(sections["core"]["items"]) == 20


def test_focus_ids_degrade_to_empty_when_course_missing(
    client: TestClient, student_headers, student: User, session: Session
):
    """上下文课程已删除/不可见时，focus 返回空集合，问答不因 404 失败。"""
    from app.api.assistant import _focus_kp_ids

    assert _focus_kp_ids(session, student, "course_missing", None) == set()


def test_focus_is_score_boost_not_hard_prefix(
    session: Session, corpus: dict, course, second_point
):
    """focus 命中只加分：跨课程/跨章强匹配不会被整段前置后截断。"""
    prepared = tutor_agent.prepare_context(
        session,
        question="机械臂由哪些部分组成？",
        scope=scope.GLOBAL_VISIBLE,
        focus_kp_ids={int(second_point.id)},
    )
    # focus 章节没有这段正文，但检索仍应命中真正的强匹配内容
    assert prepared["grounded"] is True
    assert any("机械臂" in candidate.text for candidate in prepared["candidates"])


def test_admin_can_transfer_course_owner(
    client: TestClient, admin_headers, teacher, session: Session
):
    course = Course(name="待转移课程", description="", status="published", owner_id=None)
    session.add(course)
    session.commit()
    session.refresh(course)

    response = client.patch(
        f"/api/v1/mechmind/courses/{course.course_uuid}/owner",
        json={"owner_id": int(teacher.id)},
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["owner_id"] == int(teacher.id)


def test_teacher_cannot_transfer_course_owner(
    client: TestClient, teacher_headers, course, teacher
):
    response = client.patch(
        f"/api/v1/mechmind/courses/{course.course_uuid}/owner",
        json={"owner_id": int(teacher.id)},
        headers=teacher_headers,
    )
    assert response.status_code == 403


def test_upload_rejects_reuse_of_invisible_chunk(
    client: TestClient, teacher_headers, course, point, session: Session
):
    """同文去重不能静默复用 draft/pending 内容。"""
    from app.services.knowledge import ingestion

    row, _ = ingestion.create_chunk(
        session,
        title="待审内容",
        content="这段正文将保持待审状态，不允许被上传接口静默复用。",
        kp_ids=[int(point.id)],
        quality_status="pending",
        status="draft",
        commit=True,
    )
    assert row.id is not None

    response = client.post(
        "/api/v1/mechmind/knowledge/chunks",
        json={
            "course_uuid": course.course_uuid,
            "kp_ids": [int(point.id)],
            "title": "再次上传",
            "text": "这段正文将保持待审状态，不允许被上传接口静默复用。",
        },
        headers=teacher_headers,
    )
    assert response.status_code == 409, response.text


def test_update_chunk_can_keep_core_relationship(
    client: TestClient, teacher_headers, course, point, second_point, session: Session
):
    """PATCH 改挂时显式 relation_type=core，不能降级成 supplementary。"""
    chunk, _ = __import__(
        "app.services.knowledge.ingestion", fromlist=["create_chunk"]
    ).create_chunk(
        session,
        title="核心内容",
        content="这是一段应该保持核心归属的正文。",
        kp_ids=[int(point.id)],
        relation_type="core",
        commit=True,
    )
    assert chunk.id is not None

    response = client.patch(
        f"/api/v1/mechmind/knowledge/chunks/{chunk.id}",
        json={"kp_ids": [int(second_point.id)], "relation_type": "core"},
        headers=teacher_headers,
    )
    assert response.status_code == 200, response.text
    links = session.exec(
        select(ChunkKnowledgePoint).where(ChunkKnowledgePoint.chunk_id == chunk.id)
    ).all()
    assert len(links) == 1
    assert links[0].kp_id == int(second_point.id)
    assert links[0].relation_type == "core"


def test_engineering_mechanics_group_label_from_migration():
    """迁移 v21 会把理力/材力章节点上分组标签（数据层断言，不依赖生产库）。"""
    # 该测试只验证模型字段存在且默认为空；真实回填在迁移副本中验证。
    point = __import__("app.models", fromlist=["KnowledgePoint"]).KnowledgePoint(
        course_id=1, code="tl01", title="第1章 静力学基础"
    )
    assert point.group_label == ""
    assert PointStatus.PUBLISHED == "published"

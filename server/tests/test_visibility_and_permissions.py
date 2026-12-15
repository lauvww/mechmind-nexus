"""可见性、权限与运行记录终止性的回归测试。

覆盖审计发现的四类问题：
1. 课程下架后 BM25 / 向量缓存必须失效；
2. 知识点范围只能扩展到已发布课程；
3. 多课程共享的知识内容必须能编辑全部关联课程才能改/删；
4. 运行记录不能被后到的 cancelled 覆盖。
"""

from __future__ import annotations

from sqlmodel import Session

from app.models import (
    ChunkKnowledgePoint,
    Course,
    CourseStatus,
    KnowledgePoint,
    KnowledgePointRelation,
    User,
    content_hash,
)
from app.services.agents.runtime import finish_run, start_run
from app.services.knowledge import retrieval
from app.services.knowledge.scope import GLOBAL_VISIBLE, for_points, scope_links


def _draft_course_with_point(
    session: Session, *, name: str, owner_id: int
) -> tuple[Course, KnowledgePoint]:
    course = Course(
        name=name,
        category="机械基础与设计",
        description="草稿课程",
        sort_order=99,
        status=CourseStatus.DRAFT,
        owner_id=owner_id,
    )
    session.add(course)
    session.commit()
    session.refresh(course)
    point = KnowledgePoint(
        course_id=int(course.id),
        code="d1",
        title="草稿章节",
        chapter_no=1,
        sort_order=10,
    )
    session.add(point)
    session.commit()
    session.refresh(point)
    return course, point


def test_course_unpublish_invalidates_retrieval_cache(
    client, session: Session, teacher, teacher_headers, corpus
):
    """课程从已发布改为草稿后，全局检索不能再返回它的内容。"""
    course = corpus["course"]
    chunk_ids = {int(row.id) for row in corpus["documents"]}
    try:
        first = retrieval.retrieve(session, GLOBAL_VISIBLE, "机械臂", top_k=10).candidates
        assert chunk_ids & {row.chunk_id for row in first}

        response = client.patch(
            f"/api/v1/mechmind/courses/{course.course_uuid}",
            json={"status": "draft"},
            headers=teacher_headers,
        )
        assert response.status_code == 200

        second = retrieval.retrieve(session, GLOBAL_VISIBLE, "机械臂", top_k=10).candidates
        assert not (chunk_ids & {row.chunk_id for row in second})
    finally:
        client.patch(
            f"/api/v1/mechmind/courses/{course.course_uuid}",
            json={"status": "published"},
            headers=teacher_headers,
        )


def test_point_scope_does_not_expand_into_draft_course(
    session: Session, teacher, corpus, point
):
    """已发布课程的知识点不能通过 related 关系读到草稿课程的内容。"""
    draft_course, draft_point = _draft_course_with_point(
        session, name="跨课程草稿", owner_id=int(teacher.id)
    )
    from app.models import KnowledgeChunk

    chunk = KnowledgeChunk(
        title="草稿课程专属内容",
        content="这是一段只属于草稿课程的正文。",
        content_hash=content_hash("这是一段只属于草稿课程的正文。"),
        status="published",
        quality_status="approved",
    )
    session.add(chunk)
    session.commit()
    session.refresh(chunk)
    session.add(
        ChunkKnowledgePoint(
            chunk_id=int(chunk.id),
            kp_id=int(draft_point.id),
            relation_type="core",
            review_status="approved",
        )
    )
    session.add(
        KnowledgePointRelation(
            source_kp_id=min(int(point.id), int(draft_point.id)),
            target_kp_id=max(int(point.id), int(draft_point.id)),
            relation_type="related",
            weight=1.0,
        )
    )
    session.commit()

    rows = scope_links(session, for_points(corpus["course"].course_uuid, [point.id]))
    assert int(chunk.id) not in {row[0] for row in rows}
    assert int(draft_point.id) not in {row[1] for row in rows}


def test_shared_chunk_requires_all_linked_courses(
    client, session: Session, teacher, teacher_headers, corpus, other_course
):
    """内容被另一门课复用时，只有本课程权限的教师不能改/删。"""
    chunk = corpus["documents"][0]
    other_point = KnowledgePoint(
        course_id=int(other_course.id),
        code="x1",
        title="他人章节",
        chapter_no=1,
        sort_order=10,
    )
    session.add(other_point)
    session.commit()
    session.refresh(other_point)
    session.add(
        ChunkKnowledgePoint(
            chunk_id=int(chunk.id),
            kp_id=int(other_point.id),
            relation_type="supplementary",
            review_status="approved",
        )
    )
    session.commit()

    patched = client.patch(
        f"/api/v1/mechmind/knowledge/chunks/{chunk.id}",
        json={"title": "被改掉的标题"},
        headers=teacher_headers,
    )
    assert patched.status_code == 403

    deleted = client.delete(
        f"/api/v1/mechmind/knowledge/chunks/{chunk.id}",
        headers=teacher_headers,
    )
    assert deleted.status_code == 403


def test_relation_to_other_teacher_draft_is_forbidden(
    client, session: Session, teacher, teacher_headers, point
):
    """不能把别人的草稿知识点挂到自己的已发布课程。"""
    draft_course, draft_point = _draft_course_with_point(
        session, name="他人草稿课", owner_id=1
    )
    response = client.post(
        f"/api/v1/mechmind/knowledge-points/{point.id}/relations",
        json={
            "target_kp_id": int(draft_point.id),
            "relation_type": "related",
            "weight": 1.0,
        },
        headers=teacher_headers,
    )
    assert response.status_code == 403


def test_admin_can_promote_user_to_admin(
    client, admin_headers, student: User, session: Session
):
    """管理员可以把教师/学生提升为管理员（而不是静默无操作）。"""
    try:
        response = client.patch(
            f"/api/auth/users/{student.id}",
            json={"role": "admin"},
            headers=admin_headers,
        )
        assert response.status_code == 200
        assert response.json()["role"] == "admin"
    finally:
        client.patch(
            f"/api/auth/users/{student.id}",
            json={"role": "student"},
            headers=admin_headers,
        )


def test_cancelled_cannot_overwrite_succeeded_run(session: Session, teacher):
    """客户端断连产生的 cancelled 不能覆盖已经成功的运行记录。"""
    run = start_run(
        session,
        user_id=int(teacher.id),
        agent_type="tutor",
        input_payload={"question": "测试"},
    )
    finish_run(session, run, status="succeeded", output={"answer": "ok"})
    finish_run(session, run, status="cancelled", error="客户端断开连接")
    session.refresh(run)
    assert run.status == "succeeded"
    assert run.output == {"answer": "ok"}
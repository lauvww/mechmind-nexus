"""课程学习中心接口测试：学习概览 / 章节学习 / 章节进度 / 学习建议。

覆盖任务书里的硬性口径：

- 首次进入章节建 ``in_progress``，重复进入只更新 ``last_accessed_at``；
- 只有「完成本章」或学习路径里完成对应步骤才写 ``completed``；
- 进度与掌握度按用户隔离，学生读不到别人的私人记录；
- 没有掌握度记录时不给默认 0，而是空列表；
- 课程进度按真实章节记录计算，不用 chunk 数；
- 前置知识只来自 ``prerequisite`` 关系。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.models import KnowledgePointProgress


def _overview(client: TestClient, headers: dict, course_uuid: str) -> dict:
    response = client.get(
        f"/api/v1/mechmind/courses/{course_uuid}/learning", headers=headers
    )
    assert response.status_code == 200, response.text
    return response.json()


def _touch(client: TestClient, headers: dict, course_uuid: str, kp_id: int) -> dict:
    response = client.post(
        f"/api/v1/mechmind/courses/{course_uuid}/chapters/{kp_id}/progress",
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return response.json()["progress"]


def _complete(client: TestClient, headers: dict, course_uuid: str, kp_id: int) -> dict:
    response = client.post(
        f"/api/v1/mechmind/courses/{course_uuid}/chapters/{kp_id}/complete",
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return response.json()["progress"]


def test_learning_requires_login(client: TestClient, course):
    response = client.get(f"/api/v1/mechmind/courses/{course.course_uuid}/learning")
    assert response.status_code == 401


def test_overview_counts_real_chapter_records(
    client: TestClient, student_headers, course, point, second_point
):
    body = _overview(client, student_headers, course.course_uuid)
    assert body["course"]["course_uuid"] == course.course_uuid
    # 两章、都没有记录：未开始 2，进度 0%
    assert body["summary"]["total_chapters"] == 2
    assert body["summary"]["not_started"] == 2
    assert body["summary"]["in_progress"] == 0
    assert body["summary"]["completed"] == 0
    assert body["summary"]["progress_percent"] == 0
    # 没有掌握度记录：空列表，不默认 0
    assert body["mastery"] == []
    assert body["summary"]["has_mastery_records"] is False
    # 目录按章号排序，状态全是 not_started
    assert [row["chapter_no"] for row in body["chapters"]] == [1, 2]
    assert all(row["status"] == "not_started" for row in body["chapters"])
    assert all(row["mastery"] is None for row in body["chapters"])


def test_touch_creates_in_progress_and_repeat_only_refreshes_access(
    client: TestClient, student_headers, course, point, second_point, session: Session
):
    first = _touch(client, student_headers, course.course_uuid, point.id)
    assert first["status"] == "in_progress"
    assert first["completed_at"] is None

    second = _touch(client, student_headers, course.course_uuid, point.id)
    assert second["status"] == "in_progress"
    assert second["last_accessed_at"] >= first["last_accessed_at"]
    # 重复进入不插入第二条记录
    rows = session.exec(select(KnowledgePointProgress)).all()
    assert len(rows) == 1

    body = _overview(client, student_headers, course.course_uuid)
    assert body["summary"]["in_progress"] == 1
    assert body["summary"]["not_started"] == 1
    assert body["summary"]["completed"] == 0


def test_complete_marks_completed_and_updates_progress(
    client: TestClient, student_headers, course, point, second_point
):
    progress = _complete(client, student_headers, course.course_uuid, point.id)
    assert progress["status"] == "completed"
    assert progress["completed_at"] is not None

    body = _overview(client, student_headers, course.course_uuid)
    assert body["summary"]["completed"] == 1
    assert body["summary"]["progress_percent"] == 50
    assert body["chapters"][0]["status"] == "completed"
    # 完成一章不会凭空产生掌握度记录
    assert body["mastery"] == []


def test_complete_is_idempotent_and_touch_never_downgrades(
    client: TestClient, student_headers, course, point
):
    first = _complete(client, student_headers, course.course_uuid, point.id)
    second = _complete(client, student_headers, course.course_uuid, point.id)
    assert second["completed_at"] == first["completed_at"]

    touched = _touch(client, student_headers, course.course_uuid, point.id)
    assert touched["status"] == "completed"
    assert touched["completed_at"] == first["completed_at"]


def test_progress_is_isolated_per_user(
    client: TestClient, student_headers, teacher_headers, student, course, point, session: Session
):
    from tests.conftest import make_user

    other = make_user(session, "other-student@test.edu.cn", "student")
    _complete(client, student_headers, course.course_uuid, point.id)

    body = _overview(client, teacher_headers, course.course_uuid)
    # 教师看到的是自己的进度（没有记录），不是学生的
    assert body["summary"]["completed"] == 0
    assert all(row["status"] == "not_started" for row in body["chapters"])

    rows = session.exec(
        select(KnowledgePointProgress).where(KnowledgePointProgress.user_id == other.id)
    ).all()
    assert rows == []


def test_chapter_detail_returns_sections_and_neighbors(
    client: TestClient, student_headers, corpus, point, second_point
):
    course = corpus["course"]
    response = client.get(
        f"/api/v1/mechmind/courses/{course.course_uuid}/chapters/{point.id}",
        headers=student_headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["chapter"]["id"] == point.id
    assert body["chapter"]["title"] == point.title
    assert body["chapter"]["status"] == "not_started"
    # 语料挂在第一章上：核心知识分区有正文，且不含数据库堆列字段
    assert body["sections"]["core"]["total"] > 0
    first = body["sections"]["core"]["items"][0]
    assert first["content"]
    assert set(first) == {"title", "content"}
    # 上一章没有，下一章是 2.1
    assert body["neighbors"]["previous"] is None
    assert body["neighbors"]["next"]["id"] == second_point.id
    # 没有掌握度记录时不返回 0
    assert body["mastery"] is None


def test_chapter_detail_rejects_knowledge_point_of_other_course(
    client: TestClient, student_headers, course, other_course
):
    foreign = None
    from app.models import KnowledgePoint
    from app.db import engine
    from tests.conftest import make_point

    with Session(engine) as session:
        foreign = make_point(session, other_course, code="9.9", title="别课章节", chapter_no=9)

    response = client.get(
        f"/api/v1/mechmind/courses/{course.course_uuid}/chapters/{foreign.id}",
        headers=student_headers,
    )
    assert response.status_code == 404


def test_unknown_chapter_returns_404(client: TestClient, student_headers, course):
    response = client.post(
        f"/api/v1/mechmind/courses/{course.course_uuid}/chapters/999999/progress",
        headers=student_headers,
    )
    assert response.status_code == 404


def test_suggestion_resumes_the_recent_chapter(
    client: TestClient, student_headers, course, point, second_point
):
    _touch(client, student_headers, course.course_uuid, second_point.id)
    body = _overview(client, student_headers, course.course_uuid)
    assert body["suggestions"]["continue"]["kp_id"] == second_point.id
    assert body["suggestions"]["continue"]["kind"] == "resume"


def test_suggestion_follows_the_active_path(
    client: TestClient, student_headers, course, point, second_point
):
    generated = client.post(
        "/api/v1/mechmind/paths/generate",
        json={"course_uuid": course.course_uuid},
        headers=student_headers,
    ).json()
    first_step = generated["steps"][0]
    body = _overview(client, student_headers, course.course_uuid)
    assert body["suggestions"]["continue"]["kp_id"] == first_step["kp_id"]
    assert body["suggestions"]["continue"]["kind"] == "path"


def test_prerequisite_reminder_comes_from_relation_table(
    client: TestClient, student_headers, course, point, second_point, session: Session
):
    from tests.conftest import link_points

    # second_point 是 point 的前置
    link_points(session, second_point, point, "prerequisite")
    body = _overview(client, student_headers, course.course_uuid)
    # 没有学习记录时从第一章开始，第一章的前置就是 second_point
    assert body["suggestions"]["continue"]["kp_id"] == point.id
    reminder = body["suggestions"]["prerequisites"]
    assert [row["kp_id"] for row in reminder] == [second_point.id]
    assert reminder[0]["title"] == second_point.title
    assert reminder[0]["status"] == "not_started"

    # 学完第一章后建议跳到第二章，第二章自己没有前置关系 → 提醒为空
    _complete(client, student_headers, course.course_uuid, point.id)
    body = _overview(client, student_headers, course.course_uuid)
    assert body["suggestions"]["continue"]["kp_id"] == second_point.id
    assert body["suggestions"]["prerequisites"] == []


def test_path_step_completion_marks_chapter_completed(
    client: TestClient, student_headers, course, point, second_point
):
    generated = client.post(
        "/api/v1/mechmind/paths/generate",
        json={"course_uuid": course.course_uuid},
        headers=student_headers,
    ).json()
    step = generated["steps"][0]
    completed = client.post(
        f"/api/v1/mechmind/paths/steps/{step['id']}/complete", headers=student_headers
    )
    assert completed.status_code == 200

    body = _overview(client, student_headers, course.course_uuid)
    chapter = next(row for row in body["chapters"] if row["kp_id"] == step["kp_id"])
    assert chapter["status"] == "completed"


def test_completing_chapter_marks_path_step_completed(
    client: TestClient, student_headers, course, point, second_point
):
    """章节页「完成本章」要反向同步当前 active 路径的对应步骤。"""
    generated = client.post(
        "/api/v1/mechmind/paths/generate",
        json={"course_uuid": course.course_uuid},
        headers=student_headers,
    ).json()
    step = generated["steps"][0]

    _complete(client, student_headers, course.course_uuid, point.id)

    current = client.get(
        "/api/v1/mechmind/paths/current",
        params={"course_uuid": course.course_uuid},
        headers=student_headers,
    ).json()
    matched = next(row for row in current["path"]["steps"] if row["id"] == step["id"])
    assert matched["status"] == "completed"


def test_draft_course_is_hidden_from_student(
    client: TestClient, student_headers, session: Session, teacher
):
    from app.models import Course, CourseStatus

    draft = Course(
        name="草稿课程",
        category="机械基础与设计",
        description="",
        status=CourseStatus.DRAFT,
        owner_id=teacher.id,
    )
    session.add(draft)
    session.commit()
    session.refresh(draft)

    response = client.get(
        f"/api/v1/mechmind/courses/{draft.course_uuid}/learning", headers=student_headers
    )
    assert response.status_code == 403


def test_student_cannot_write_progress_for_draft_course(
    client: TestClient, student_headers, session: Session, teacher
):
    """草稿课程对学生不可见：GET 拦不住的地方，POST 也必须拦得住。"""
    from app.models import Course, CourseStatus
    from tests.conftest import make_point

    draft = Course(
        name="草稿课程",
        category="机械基础与设计",
        description="",
        status=CourseStatus.DRAFT,
        owner_id=teacher.id,
    )
    session.add(draft)
    session.commit()
    session.refresh(draft)
    point = make_point(session, draft, code="d1", title="草稿章节", chapter_no=1)

    for suffix in ("progress", "complete"):
        response = client.post(
            f"/api/v1/mechmind/courses/{draft.course_uuid}/chapters/{point.id}/{suffix}",
            headers=student_headers,
        )
        assert response.status_code == 403, response.text

    assert session.exec(select(KnowledgePointProgress)).all() == []


def test_mastery_stays_empty_after_completing_chapters(
    client: TestClient, student_headers, course, point, second_point
):
    _complete(client, student_headers, course.course_uuid, point.id)
    _complete(client, student_headers, course.course_uuid, second_point.id)
    body = _overview(client, student_headers, course.course_uuid)
    assert body["summary"]["completed"] == 2
    assert body["summary"]["progress_percent"] == 100
    assert body["mastery"] == []
    assert body["suggestions"]["review"] == []


@pytest.mark.parametrize("status", ["in_progress", "completed"])
def test_progress_status_values_are_persisted(
    client: TestClient, student_headers, course, point, session: Session, status: str
):
    if status == "in_progress":
        _touch(client, student_headers, course.course_uuid, point.id)
    else:
        _complete(client, student_headers, course.course_uuid, point.id)
    row = session.exec(select(KnowledgePointProgress)).one()
    assert row.status == status
    assert row.user_id is not None


def test_deleting_point_cascades_progress(
    client: TestClient, student_headers, teacher_headers, course, point, session: Session
):
    """删知识点时章节进度必须跟着消失（外键 CASCADE），不留孤儿记录。"""
    _complete(client, student_headers, course.course_uuid, point.id)
    assert session.exec(select(KnowledgePointProgress)).all()

    deleted = client.delete(f"/api/v1/mechmind/knowledge-points/{point.id}", headers=teacher_headers)
    assert deleted.status_code == 200, deleted.text
    assert session.exec(select(KnowledgePointProgress)).all() == []

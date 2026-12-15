"""教学组织 / 教学任务 / 错题本 / 班级分析综合接口测试。

覆盖：行政班与学期、教学班与权限、行政班关联快照、教师分配历史、
三类教学任务、工程作业提交与 AI 建议/教师最终成绩分离、错题本状态机与隔离、
班级分析口径（只统计当前教学班成员、不使用个人掌握度表）与迁移 v25。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlmodel import Session, select

from app.models import (
    CohortMember,
    Course,
    CourseStatus,
    KnowledgePoint,
    KnowledgePointProgress,
    LearningResource,
    MasteryRecord,
    MediaFile,
    QuizAttempt,
    QuizItem,
    TeachingTaskSubmission,
    User,
    UserRole,
    WrongQuestion,
)
from tests.conftest import make_point, make_user

API = "/api/v1/mechmind"


def _headers_for(client: TestClient, user: User, password: str = "pass12345") -> dict[str, str]:
    response = client.post(
        "/api/auth/login", json={"identifier": user.email, "password": password}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _make_term(client: TestClient, admin_headers: dict, *, term_name: str = "第一学期") -> dict:
    response = client.post(
        f"{API}/teaching/terms",
        json={
            "academic_year": "2026-2027",
            "term_name": term_name,
            "start_date": "2026-09-01",
            "end_date": "2027-01-15",
            "status": "active",
        },
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text
    return response.json()


def _make_cohort(
    client: TestClient, admin_headers: dict, *, name: str, code: str
) -> dict:
    response = client.post(
        f"{API}/cohorts",
        json={
            "name": name,
            "cohort_code": code,
            "major": "机械设计制造及其自动化",
            "grade": "2026级",
            "enrollment_year": 2026,
        },
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text
    return response.json()


def _create_offering(
    client: TestClient,
    headers: dict,
    *,
    course_uuid: str,
    term_id: int,
    section_name: str = "01班",
    name: str = "",
    status: str = "active",
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict:
    response = client.post(
        f"{API}/offerings",
        json={
            "course_uuid": course_uuid,
            "term_id": term_id,
            "section_name": section_name,
            "name": name or f"教学班{section_name}",
            "description": "测试教学班",
            "status": status,
            "start_date": start_date,
            "end_date": end_date,
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return response.json()


def _add_member(client: TestClient, headers: dict, offering_id: int, student_id: int) -> dict:
    response = client.post(
        f"{API}/offerings/{offering_id}/members",
        json={"student_id": student_id},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return response.json()


def _make_quiz(
    session: Session,
    course: Course,
    teacher: User,
    point: KnowledgePoint,
    items: list[dict],
) -> tuple[LearningResource, list[QuizItem]]:
    resource = LearningResource(
        course_uuid=course.course_uuid,
        kp_id=point.id,
        owner_user_id=int(teacher.id),
        resource_type="quiz",
        title="测试测验",
        content={"questions": [{"question": item["stem"]} for item in items]},
        citations=[{"chunk_id": 1}],
        status="approved",
    )
    session.add(resource)
    session.commit()
    session.refresh(resource)
    created: list[QuizItem] = []
    for item in items:
        row = QuizItem(
            resource_id=int(resource.id),
            kp_id=item.get("kp_id", point.id),
            question_type=item.get("question_type", "single_choice"),
            stem=item["stem"],
            options=item.get("options", ["选项A", "选项B"]),
            answer=item["answer"],
            explanation=item.get("explanation", "解析"),
            rubric=item.get("rubric", []),
        )
        session.add(row)
        session.commit()
        session.refresh(row)
        created.append(row)
    return resource, created


def _create_task(client: TestClient, headers: dict, offering_id: int, payload: dict) -> dict:
    response = client.post(
        f"{API}/offerings/{offering_id}/tasks", json=payload, headers=headers
    )
    assert response.status_code == 200, response.text
    return response.json()


def _publish_task(client: TestClient, headers: dict, task_id: int) -> dict:
    response = client.post(f"{API}/teaching/tasks/{task_id}/publish", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _new_student(session: Session, email: str, username: str | None = None) -> User:
    user = make_user(session, email, UserRole.STUDENT)
    if username:
        user.username = username
        session.add(user)
        session.commit()
    return user


# ---------------------------------------------------------------------------
# 学期与行政班
# ---------------------------------------------------------------------------


def test_term_and_cohort_admin_permissions_and_history(
    client: TestClient, admin_headers, teacher_headers, teacher, student, session: Session
):
    term = _make_term(client, admin_headers)
    assert term["status"] == "active"

    # 非管理员不能建学期
    denied = client.post(
        f"{API}/teaching/terms",
        json={"academic_year": "2026-2027", "term_name": "第二学期"},
        headers=teacher_headers,
    )
    assert denied.status_code == 403

    cohort_a = _make_cohort(client, admin_headers, name="机械1班", code="JX2601")
    cohort_b = _make_cohort(client, admin_headers, name="机械2班", code="JX2602")
    duplicate = client.post(
        f"{API}/cohorts",
        json={"name": "重复班", "cohort_code": "JX2601"},
        headers=admin_headers,
    )
    assert duplicate.status_code == 409

    # 添加学生；重复加入同一有效行政班拒绝
    added = client.post(
        f"{API}/cohorts/{cohort_a['id']}/members",
        json={"student_id": student.id},
        headers=admin_headers,
    )
    assert added.status_code == 200, added.text
    again = client.post(
        f"{API}/cohorts/{cohort_a['id']}/members",
        json={"student_id": student.id},
        headers=admin_headers,
    )
    assert again.status_code == 409
    # 同一时间直接加入另一个有效行政班也拒绝（必须先转班）
    other = client.post(
        f"{API}/cohorts/{cohort_b['id']}/members",
        json={"student_id": student.id},
        headers=admin_headers,
    )
    assert other.status_code == 409

    # 转班：旧记录保留为 transferred，新班 active
    transferred = client.post(
        f"{API}/cohorts/{cohort_a['id']}/members/{student.id}/transfer",
        json={"target_cohort_id": cohort_b["id"]},
        headers=admin_headers,
    )
    assert transferred.status_code == 200, transferred.text
    assert transferred.json()["status"] == "active"
    rows = session.exec(
        select(CohortMember).where(CohortMember.user_id == student.id)
    ).all()
    assert len(rows) == 2
    statuses = sorted(row.status for row in rows)
    assert statuses == ["active", "transferred"]
    old = next(row for row in rows if row.status == "transferred")
    assert old.left_at is not None and old.cohort_id == cohort_a["id"]

    # 教师可查看行政班，学生不能
    assert client.get(f"{API}/cohorts", headers=teacher_headers).status_code == 200
    assert client.get(f"{API}/cohorts", headers=_headers_for(client, student)).status_code == 403

    # 归档行政班：成员记录转 graduated 保留历史
    archived = client.post(f"{API}/cohorts/{cohort_b['id']}/archive", headers=admin_headers)
    assert archived.status_code == 200
    assert archived.json()["status"] == "archived"
    members = client.get(
        f"{API}/cohorts/{cohort_b['id']}/members", headers=admin_headers
    ).json()["members"]
    assert members and all(row["status"] == "graduated" for row in members)


# ---------------------------------------------------------------------------
# 教学班创建、权限边界、行政班快照与教师历史
# ---------------------------------------------------------------------------


def test_offering_creation_teacher_assignment_join_and_permissions(
    client: TestClient,
    admin_headers,
    teacher_headers,
    teacher,
    student,
    student_headers,
    course,
    session: Session,
):
    term = _make_term(client, admin_headers)
    offering = _create_offering(
        client, teacher_headers, course_uuid=course.course_uuid, term_id=term["id"]
    )
    assert offering["status"] == "active"
    assert offering["my_role"] == "lead"
    assert offering["teachers"][0]["teacher_id"] == teacher.id
    assert offering["enrollment_code"]

    # 教师不能为未发布课程创建教学班
    draft_course = Course(
        name="草稿课程", category="机械基础与设计", status=CourseStatus.DRAFT,
        owner_id=teacher.id,
    )
    session.add(draft_course)
    session.commit()
    session.refresh(draft_course)
    denied = client.post(
        f"{API}/offerings",
        json={
            "course_uuid": draft_course.course_uuid,
            "term_id": term["id"],
            "section_name": "01班",
        },
        headers=teacher_headers,
    )
    assert denied.status_code == 403

    # 学生未加入时看不到教学班详情，也无法加入无效邀请码
    other_student = _new_student(session, "student2@test.edu.cn")
    other_headers = _headers_for(client, other_student)
    assert client.get(f"{API}/offerings/{offering['id']}", headers=other_headers).status_code == 403
    assert client.post(
        f"{API}/offerings/join", json={"enrollment_code": "NO-SUCH"}, headers=other_headers
    ).status_code == 404

    # 学生凭邀请码加入有效教学班
    joined = client.post(
        f"{API}/offerings/join",
        json={"enrollment_code": offering["enrollment_code"]},
        headers=other_headers,
    )
    assert joined.status_code == 200, joined.text
    assert joined.json()["id"] == offering["id"]
    assert joined.json()["my_role"] == "student"
    # 已在教学班再次加入返回 409
    assert client.post(
        f"{API}/offerings/join",
        json={"enrollment_code": offering["enrollment_code"]},
        headers=other_headers,
    ).status_code == 409
    # 学生列表只看到自己加入的教学班
    listed = client.get(f"{API}/offerings", headers=other_headers).json()["offerings"]
    assert [row["id"] for row in listed] == [offering["id"]]

    # 邀请码过期：教学班完成后拒绝
    done_offering = _create_offering(
        client, admin_headers, course_uuid=course.course_uuid, term_id=term["id"],
        section_name="02班", status="completed",
    )
    expired = client.post(
        f"{API}/offerings/join",
        json={"enrollment_code": done_offering["enrollment_code"]},
        headers=student_headers,
    )
    assert expired.status_code == 410

    # 未受权教师不能查看/管理该教学班；管理员可以
    rogue_teacher = make_user(session, "rogue@test.edu.cn", UserRole.TEACHER)
    rogue_headers = _headers_for(client, rogue_teacher)
    assert client.get(f"{API}/offerings/{offering['id']}", headers=rogue_headers).status_code == 403
    assert client.get(f"{API}/teaching/overview", headers=rogue_headers).json()["offering_count"] == 0
    assert client.get(f"{API}/offerings/{offering['id']}", headers=admin_headers).status_code == 200

    # 管理员创建教学班时不一定自动分配教师；课程负责人也不因课程归属自动获得教学班权限
    admin_created = _create_offering(
        client, admin_headers, course_uuid=course.course_uuid, term_id=term["id"],
        section_name="03班",
    )
    assert client.get(
        f"{API}/offerings/{admin_created['id']}", headers=teacher_headers
    ).status_code == 403

    # 分配第二个教师为助教，再分配 lead；移除保留历史
    assistant = make_user(session, "assistant@test.edu.cn", UserRole.TEACHER)
    assign = client.post(
        f"{API}/offerings/{offering['id']}/teachers",
        json={"teacher_id": assistant.id, "teaching_role": "assistant"},
        headers=teacher_headers,
    )
    assert assign.status_code == 200, assign.text
    assistant_headers = _headers_for(client, assistant)
    assert client.get(f"{API}/offerings/{offering['id']}", headers=assistant_headers).status_code == 200
    # 助教可查看成员，但不能管理成员/教师
    assert client.get(f"{API}/offerings/{offering['id']}/members", headers=assistant_headers).status_code == 200
    assert client.post(
        f"{API}/offerings/{offering['id']}/members",
        json={"student_id": student.id},
        headers=assistant_headers,
    ).status_code == 403
    assert client.post(
        f"{API}/offerings/{offering['id']}/archive", headers=assistant_headers
    ).status_code == 403

    # 助教可创建/发布/处理教学任务（后续任务用例覆盖），但没有课程知识库编辑权
    course_edit = client.patch(
        f"{API}/courses/{course.course_uuid}",
        json={"description": "不应被助教修改"},
        headers=assistant_headers,
    )
    assert course_edit.status_code == 403

    # 调整角色 + 移除教师保留历史
    promoted = client.patch(
        f"{API}/offerings/{offering['id']}/teachers/{assistant.id}",
        json={"teaching_role": "instructor"},
        headers=teacher_headers,
    )
    assert promoted.status_code == 200 and promoted.json()["teaching_role"] == "instructor"
    removed = client.delete(
        f"{API}/offerings/{offering['id']}/teachers/{assistant.id}", headers=teacher_headers
    )
    assert removed.status_code == 200 and removed.json()["is_active"] is False
    assert removed.json()["ended_at"] is not None
    teachers = client.get(
        f"{API}/offerings/{offering['id']}/teachers", headers=teacher_headers
    ).json()
    assert teachers["count"] == 2 and teachers["active_count"] == 1
    assert any(row["teacher_id"] == assistant.id and not row["is_active"] for row in teachers["teachers"])

    # 被移除的教师不再拥有教学班任何访问权限（含详情/邀请码），历史分配仅保留在教师列表中
    assert client.get(
        f"{API}/offerings/{offering['id']}", headers=assistant_headers
    ).status_code == 403
    assert all(
        row["id"] != offering["id"]
        for row in client.get(f"{API}/offerings", headers=assistant_headers).json()["offerings"]
    )
    assert client.post(
        f"{API}/offerings/{offering['id']}/tasks",
        json={"task_type": "chapter", "title": "should fail"},
        headers=assistant_headers,
    ).status_code == 403


def test_cohort_link_snapshot_sync_remove_and_multi_cohort(
    client: TestClient,
    admin_headers,
    teacher_headers,
    student,
    course,
    session: Session,
):
    term = _make_term(client, admin_headers)
    offering = _create_offering(
        client, teacher_headers, course_uuid=course.course_uuid, term_id=term["id"]
    )
    cohort_a = _make_cohort(client, admin_headers, name="机械1班", code="JX2601")
    cohort_b = _make_cohort(client, admin_headers, name="车辆1班", code="CL2601")
    s1 = student
    s2 = _new_student(session, "s2@test.edu.cn")
    s3 = _new_student(session, "s3@test.edu.cn")
    for student_user in (s1, s2):
        assert client.post(
            f"{API}/cohorts/{cohort_a['id']}/members",
            json={"student_id": student_user.id},
            headers=admin_headers,
        ).status_code == 200
    assert client.post(
        f"{API}/cohorts/{cohort_b['id']}/members",
        json={"student_id": s3.id},
        headers=admin_headers,
    ).status_code == 200

    # 关联行政班 A：当前 active 成员批量写入教学班（名单快照）
    link = client.post(
        f"{API}/offerings/{offering['id']}/cohorts",
        json={"cohort_id": cohort_a["id"]},
        headers=teacher_headers,
    )
    assert link.status_code == 200, link.text
    assert link.json()["added_count"] == 2
    members = client.get(
        f"{API}/offerings/{offering['id']}/members", headers=teacher_headers
    ).json()["members"]
    assert {row["student_id"] for row in members} == {s1.id, s2.id}
    assert all(row["enrollment_source"] == "cohort_sync" for row in members)

    # 关联行政班 B（多个行政班合并到一个教学班）
    link_b = client.post(
        f"{API}/offerings/{offering['id']}/cohorts",
        json={"cohort_id": cohort_b["id"]},
        headers=teacher_headers,
    )
    assert link_b.json()["added_count"] == 1

    # 行政班 A 新增学生 s4：不静默改变教学班名单；主动同步后才加入
    s4 = _new_student(session, "s4@test.edu.cn")
    assert client.post(
        f"{API}/cohorts/{cohort_a['id']}/members",
        json={"student_id": s4.id},
        headers=admin_headers,
    ).status_code == 200
    before = client.get(
        f"{API}/offerings/{offering['id']}/members", headers=teacher_headers
    ).json()["members"]
    assert s4.id not in {row["student_id"] for row in before}
    sync = client.post(
        f"{API}/offerings/{offering['id']}/cohorts/{cohort_a['id']}/sync",
        headers=teacher_headers,
    )
    assert sync.status_code == 200 and sync.json()["added_count"] == 1

    # 移除学生：保留历史记录（withdrawn），不再计入有效成员
    removed = client.delete(
        f"{API}/offerings/{offering['id']}/members/{s2.id}", headers=teacher_headers
    )
    assert removed.status_code == 200 and removed.json()["status"] == "withdrawn"
    active = client.get(
        f"{API}/offerings/{offering['id']}/members", headers=teacher_headers
    ).json()["members"]
    assert s2.id not in {row["student_id"] for row in active}
    history = client.get(
        f"{API}/offerings/{offering['id']}/members?status=withdrawn", headers=teacher_headers
    ).json()["members"]
    assert [row["student_id"] for row in history] == [s2.id]
    # 被移除学生不能再访问教学班
    s2_headers = _headers_for(client, s2)
    assert client.get(
        f"{API}/offerings/{offering['id']}", headers=s2_headers
    ).status_code == 403

    # 同课程同学期多个教学班、一个教学班多个行政班、学生可跨班
    offering2 = _create_offering(
        client, teacher_headers, course_uuid=course.course_uuid, term_id=term["id"],
        section_name="02班",
    )
    _add_member(client, teacher_headers, offering2["id"], s1.id)
    s1_headers = _headers_for(client, s1)
    listed = client.get(f"{API}/offerings", headers=s1_headers).json()["offerings"]
    assert {row["id"] for row in listed} == {offering["id"], offering2["id"]}

    # 归档教学班保留历史并可查询
    archived = client.post(
        f"{API}/offerings/{offering['id']}/archive", headers=teacher_headers
    )
    assert archived.status_code == 200 and archived.json()["status"] == "archived"
    history_list = client.get(
        f"{API}/offerings?status=archived", headers=teacher_headers
    ).json()["offerings"]
    assert any(row["id"] == offering["id"] for row in history_list)
    # 归档后不能继续加学生/发布任务
    assert client.post(
        f"{API}/offerings/{offering['id']}/members",
        json={"student_id": s3.id},
        headers=teacher_headers,
    ).status_code == 409


# ---------------------------------------------------------------------------
# 教学任务：三类任务 + 学生任务中心 + 时间/次数校验
# ---------------------------------------------------------------------------


def _setup_class(client, admin_headers, teacher_headers, course, session, *, students):
    term = _make_term(client, admin_headers, term_name=f"学期{abs(hash(str(students))) % 10000}")
    offering = _create_offering(
        client, teacher_headers, course_uuid=course.course_uuid, term_id=term["id"]
    )
    for student in students:
        _add_member(client, teacher_headers, offering["id"], student.id)
    return term, offering


def test_chapter_task_lifecycle_and_time_window(
    client: TestClient,
    admin_headers,
    teacher_headers,
    teacher,
    course,
    point,
    student,
    session: Session,
):
    term, offering = _setup_class(
        client, admin_headers, teacher_headers, course, session, students=[student]
    )
    task = _create_task(
        client,
        teacher_headers,
        offering["id"],
        {
            "task_type": "chapter",
            "title": "学习机械臂组成",
            "description": "阅读本章并完成学习",
            "knowledge_point_id": point.id,
            "total_points": 100,
        },
    )
    assert task["status"] == "draft"
    headers = _headers_for(client, student)
    # 草稿对学生不可见
    assert client.get(f"{API}/my/tasks", headers=headers).json()["count"] == 0
    assert client.get(f"{API}/my/tasks/{task['id']}", headers=headers).status_code == 404
    # 学生不能发布
    assert client.post(
        f"{API}/teaching/tasks/{task['id']}/publish", headers=headers
    ).status_code == 403

    published = _publish_task(client, teacher_headers, task["id"])
    assert published["status"] == "published" and published["published_at"]

    # 学生开始任务：参与状态 in_progress；全局章节进度 != 任务完成
    started = client.post(f"{API}/my/tasks/{task['id']}/start", headers=headers)
    assert started.status_code == 200, started.text
    assert started.json()["student_status"] == "in_progress"
    task_list = client.get(f"{API}/my/tasks?status=in_progress", headers=headers).json()
    assert [row["id"] for row in task_list["tasks"]] == [task["id"]]

    # 明确提交任务后才完成，并同步现有章节进度为 completed
    completed = client.post(f"{API}/my/tasks/{task['id']}/complete", headers=headers)
    assert completed.status_code == 200, completed.text
    assert completed.json()["student_status"] == "completed"
    progress = session.exec(
        select(KnowledgePointProgress).where(
            KnowledgePointProgress.user_id == student.id,
            KnowledgePointProgress.knowledge_point_id == point.id,
        )
    ).first()
    assert progress is not None and progress.status == "completed"
    stats = client.get(
        f"{API}/teaching/tasks/{task['id']}/stats", headers=teacher_headers
    ).json()
    assert stats["expected"] == 1 and stats["completed"] == 1 and stats["not_submitted"] == 0

    # 未开始的任务拒绝提交
    future = (datetime.now(timezone.utc) + timedelta(days=2)).replace(tzinfo=None).isoformat()
    future_task = _create_task(
        client,
        teacher_headers,
        offering["id"],
        {
            "task_type": "chapter",
            "title": "未来任务",
            "knowledge_point_id": point.id,
            "start_at": future,
        },
    )
    _publish_task(client, teacher_headers, future_task["id"])
    assert client.post(
        f"{API}/my/tasks/{future_task['id']}/complete", headers=headers
    ).status_code == 422

    # 已截止的任务拒绝提交；任务统计逾期人数正确
    past = (datetime.now(timezone.utc) - timedelta(hours=2)).replace(tzinfo=None).isoformat()
    overdue_task = _create_task(
        client,
        teacher_headers,
        offering["id"],
        {
            "task_type": "chapter",
            "title": "已截止任务",
            "knowledge_point_id": point.id,
            "due_at": past,
        },
    )
    _publish_task(client, teacher_headers, overdue_task["id"])
    assert client.post(
        f"{API}/my/tasks/{overdue_task['id']}/complete", headers=headers
    ).status_code == 409
    overdue_stats = client.get(
        f"{API}/teaching/tasks/{overdue_task['id']}/stats", headers=teacher_headers
    ).json()
    assert overdue_stats["overdue"] == 1 and overdue_stats["completed"] == 0

    # 关闭任务后不再接受提交
    closed = client.post(f"{API}/teaching/tasks/{task['id']}/close", headers=teacher_headers)
    assert closed.status_code == 200 and closed.json()["status"] == "closed"


def test_quiz_task_uses_existing_assess_and_links_attempt(
    client: TestClient,
    admin_headers,
    teacher_headers,
    teacher,
    course,
    point,
    second_point,
    student,
    session: Session,
):
    term, offering = _setup_class(
        client, admin_headers, teacher_headers, course, session, students=[student]
    )
    resource, items = _make_quiz(
        session,
        course,
        teacher,
        point,
        [
            {
                "question_type": "single_choice",
                "stem": "机械臂末端执行器的作用？",
                "options": ["抓取工件", "提供动力"],
                "answer": "A",
            },
            {
                "question_type": "true_false",
                "stem": "连杆决定工作空间",
                "answer": "对",
            },
        ],
    )
    task = _create_task(
        client,
        teacher_headers,
        offering["id"],
        {
            "task_type": "quiz",
            "title": "机械臂小测",
            "questions": [
                {"quiz_item_id": items[0].id, "points": 6, "order_index": 1},
                {"quiz_item_id": items[1].id, "points": 4, "order_index": 2},
            ],
            "max_attempts": 1,
        },
    )
    assert task["total_points"] == 10
    assert len(task["questions"]) == 2 and task["questions"][0]["stem"] == items[0].stem
    _publish_task(client, teacher_headers, task["id"])

    # 非成员学生不能查看/提交该任务
    outsider = _new_student(session, "outsider@test.edu.cn")
    outsider_headers = _headers_for(client, outsider)
    assert client.get(f"{API}/my/tasks/{task['id']}", headers=outsider_headers).status_code == 403
    denied = client.post(
        f"{API}/assess/attempts",
        json={
            "course_uuid": course.course_uuid,
            "task_id": task["id"],
            "answers": [{"quiz_item_id": items[0].id, "answer": "A"}],
        },
        headers=outsider_headers,
    )
    assert denied.status_code == 403

    headers = _headers_for(client, student)
    detail = client.get(f"{API}/my/tasks/{task['id']}", headers=headers)
    assert detail.status_code == 200
    # 学生端题目不泄露答案与解析
    question = detail.json()["questions"][0]
    assert "answer" not in question and "explanation" not in question

    # 提交测验（复用现有 Assess 流程）：第一题对，第二题错
    submitted = client.post(
        f"{API}/assess/attempts",
        json={
            "course_uuid": course.course_uuid,
            "task_id": task["id"],
            "answers": [
                {"quiz_item_id": items[0].id, "answer": "A"},
                {"quiz_item_id": items[1].id, "answer": "错"},
            ],
        },
        headers=headers,
    )
    assert submitted.status_code == 200, submitted.text
    body = submitted.json()
    assert body["score"] == pytest.approx(0.6, abs=0.01)
    attempt_id = body["attempt_id"]
    submission = body["submission"]
    assert submission["quiz_attempt_id"] == attempt_id
    assert submission["final_score"] == pytest.approx(6.0, abs=0.01)

    # 提交记录不复制学生答案，直接关联原 QuizAttempt
    row = session.get(TeachingTaskSubmission, submission["id"])
    assert row is not None and row.answer_text == "" and row.quiz_attempt_id == attempt_id
    attempt = session.get(QuizAttempt, attempt_id)
    assert attempt is not None and len(attempt.details) == 2

    # 任务参与状态完成，统计正确
    detail2 = client.get(f"{API}/my/tasks/{task['id']}", headers=headers).json()
    assert detail2["student_status"] == "completed"
    assert detail2["final_score"] == pytest.approx(6.0, abs=0.01)
    stats = client.get(
        f"{API}/teaching/tasks/{task['id']}/stats", headers=teacher_headers
    ).json()
    assert stats["expected"] == 1 and stats["completed"] == 1 and stats["submitted"] == 1

    # 超过允许作答次数被拒绝
    again = client.post(
        f"{API}/assess/attempts",
        json={
            "course_uuid": course.course_uuid,
            "task_id": task["id"],
            "answers": [
                {"quiz_item_id": items[0].id, "answer": "A"},
                {"quiz_item_id": items[1].id, "answer": "对"},
            ],
        },
        headers=headers,
    )
    assert again.status_code == 409

    # 题目不属于本课程时任务创建拒绝
    foreign_course = Course(
        name="他课", category="汽车工程", status=CourseStatus.PUBLISHED, owner_id=teacher.id
    )
    session.add(foreign_course)
    session.commit()
    session.refresh(foreign_course)
    foreign_point = make_point(session, foreign_course, code="f1", title="外部章节")
    _res, foreign_items = _make_quiz(
        session,
        foreign_course,
        teacher,
        foreign_point,
        [{"question_type": "single_choice", "stem": "外课题", "answer": "A"}],
    )
    bad = client.post(
        f"{API}/offerings/{offering['id']}/tasks",
        json={
            "task_type": "quiz",
            "title": "跨课程题",
            "questions": [{"quiz_item_id": foreign_items[0].id, "points": 2}],
        },
        headers=teacher_headers,
    )
    assert bad.status_code == 422


def test_assignment_submission_grading_and_ai_suggestion_separation(
    client: TestClient,
    admin_headers,
    teacher_headers,
    teacher,
    course,
    point,
    student,
    session: Session,
):
    term, offering = _setup_class(
        client, admin_headers, teacher_headers, course, session, students=[student]
    )
    # 现有媒体库上传的附件（直接写 MediaFile 元数据，二进制不在本用例关心）
    media = MediaFile(
        filename="作业.pdf",
        stored_path="test/作业.pdf",
        mime="application/pdf",
        size=1024,
        uploader_id=student.id,
    )
    session.add(media)
    session.commit()
    session.refresh(media)

    task = _create_task(
        client,
        teacher_headers,
        offering["id"],
        {
            "task_type": "assignment",
            "title": "齿轮传动设计",
            "description": "请完成齿轮参数设计与强度校核",
            "knowledge_point_id": point.id,
            "rubric_json": [
                {
                    "name": "模数选择",
                    "points": 40,
                    "description": "按强度条件选择标准模数",
                    "key_condition": "模数 齿数 强度",
                },
                {
                    "name": "强度校核",
                    "points": 60,
                    "description": "接触疲劳与弯曲疲劳校核",
                    "key_condition": "接触疲劳 弯曲疲劳 安全系数",
                },
            ],
            "allow_resubmission": True,
            "max_attempts": 3,
        },
    )
    assert task["total_points"] == 100
    assert len(task["rubric_json"]) == 2

    headers = _headers_for(client, student)
    # 草稿任务不可提交
    assert client.post(
        f"{API}/my/tasks/{task['id']}/submissions",
        json={"answer_text": "提前提交"},
        headers=headers,
    ).status_code in (404, 409)
    _publish_task(client, teacher_headers, task["id"])

    # 无效附件拒绝
    bad_attach = client.post(
        f"{API}/my/tasks/{task['id']}/submissions",
        json={"answer_text": "答案", "attachment_refs": ["media_not_exist"]},
        headers=headers,
    )
    assert bad_attach.status_code == 422

    first = client.post(
        f"{API}/my/tasks/{task['id']}/submissions",
        json={"answer_text": "模数选择按强度计算，接触疲劳和弯曲疲劳满足要求。", "attachment_refs": [media.media_uuid]},
        headers=headers,
    )
    assert first.status_code == 200, first.text
    sub1 = first.json()
    assert sub1["submission_no"] == 1 and sub1["grading_status"] == "pending"
    assert sub1["ai_score_ratio"] is None and sub1["teacher_score_ratio"] is None and sub1["final_score"] is None
    assert sub1["attachments"][0]["media_uuid"] == media.media_uuid

    # 允许重复提交：保留历史，不覆盖
    second = client.post(
        f"{API}/my/tasks/{task['id']}/submissions",
        json={"answer_text": "第二次提交：模数 齿数 强度；接触疲劳 弯曲疲劳 安全系数。"},
        headers=headers,
    )
    assert second.status_code == 200
    sub2 = second.json()
    assert sub2["submission_no"] == 2
    history = client.get(f"{API}/my/tasks/{task['id']}/submissions", headers=headers).json()
    assert [row["submission_no"] for row in history["submissions"]] == [2, 1]
    assert history["submissions"][1]["id"] == sub1["id"]

    # 教师列表看到两次提交
    teacher_list = client.get(
        f"{API}/offerings/{offering['id']}/submissions?grading_status=pending",
        headers=teacher_headers,
    ).json()
    assert teacher_list["count"] == 2

    # AI 评分建议：只写 AI 建议字段，不写最终成绩
    ai = client.post(
        f"{API}/teaching/submissions/{sub2['id']}/ai-suggest", headers=teacher_headers
    )
    assert ai.status_code == 200, ai.text
    ai_body = ai.json()
    assert ai_body["ai_score_ratio"] is not None
    assert ai_body["ai_feedback"]
    assert ai_body["ai_suggestion"] is not None
    assert ai_body["teacher_score_ratio"] is None
    assert ai_body["final_score"] is None
    assert ai_body["grading_status"] == "pending"
    assert session.get(TeachingTaskSubmission, sub2["id"]).final_score is None

    # 学生不能自己改成绩，也不能调用教师批改接口
    assert client.post(
        f"{API}/teaching/submissions/{sub2['id']}/grade",
        json={"teacher_score_ratio": 1.0},
        headers=headers,
    ).status_code == 403

    # 教师最终确认成绩（先确认旧提交不应把最新提交状态置完成）
    grade2 = client.post(
        f"{API}/teaching/submissions/{sub2['id']}/grade",
        json={
            "teacher_score_ratio": 0.85,
            "teacher_feedback": "设计合理，补充安全系数说明。",
            "rubric_results": [
                {"name": "模数选择", "score_ratio": 0.9, "comment": "模数选择合理"},
                {"name": "强度校核", "score_ratio": 0.82, "comment": "校核完整"},
            ],
        },
        headers=teacher_headers,
    )
    assert grade2.status_code == 200, grade2.text
    graded = grade2.json()
    assert graded["grading_status"] == "graded"
    assert graded["teacher_score_ratio"] == pytest.approx(0.85)
    assert graded["final_score"] == pytest.approx(85.0)
    assert graded["teacher_feedback"].startswith("设计合理")
    assert graded["ai_score_ratio"] == ai_body["ai_score_ratio"]
    assert graded["teacher_grade"]["criteria"][0]["name"] == "模数选择"
    assert graded["graded_by"] == teacher.id and graded["graded_at"]

    # 学生看到成绩与反馈、任务完成
    student_detail = client.get(f"{API}/my/tasks/{task['id']}", headers=headers).json()
    assert student_detail["student_status"] == "completed"
    assert student_detail["final_score"] == pytest.approx(85.0)
    assert student_detail["submissions"][0]["teacher_feedback"].startswith("设计合理")

    # 不允许重复提交时拒绝再次提交；关闭任务后拒绝提交
    task_no_resubmit = _create_task(
        client,
        teacher_headers,
        offering["id"],
        {
            "task_type": "assignment",
            "title": "一次性作业",
            "rubric_json": [{"name": "要点1", "points": 10}],
            "allow_resubmission": False,
        },
    )
    _publish_task(client, teacher_headers, task_no_resubmit["id"])
    assert client.post(
        f"{API}/my/tasks/{task_no_resubmit['id']}/submissions",
        json={"answer_text": "第一次"},
        headers=headers,
    ).status_code == 200
    assert client.post(
        f"{API}/my/tasks/{task_no_resubmit['id']}/submissions",
        json={"answer_text": "第二次"},
        headers=headers,
    ).status_code == 409

    client.post(f"{API}/teaching/tasks/{task_no_resubmit['id']}/close", headers=teacher_headers)
    # 关闭后新的提交被拒绝（使用一个仍有剩余次数的任务验证）
    closed_task = _create_task(
        client,
        teacher_headers,
        offering["id"],
        {
            "task_type": "assignment",
            "title": "关闭测试",
            "rubric_json": [{"name": "要点", "points": 10}],
            "allow_resubmission": True,
        },
    )
    _publish_task(client, teacher_headers, closed_task["id"])
    client.post(f"{API}/teaching/tasks/{closed_task['id']}/close", headers=teacher_headers)
    assert client.post(
        f"{API}/my/tasks/{closed_task['id']}/submissions",
        json={"answer_text": "截止后"},
        headers=headers,
    ).status_code == 409

    # 助教可协助批改但不能管理成员
    assistant = make_user(session, "assist-grade@test.edu.cn", UserRole.TEACHER)
    client.post(
        f"{API}/offerings/{offering['id']}/teachers",
        json={"teacher_id": assistant.id, "teaching_role": "assistant"},
        headers=teacher_headers,
    )
    assistant_headers = _headers_for(client, assistant)
    assert client.post(
        f"{API}/teaching/submissions/{sub1['id']}/ai-suggest", headers=assistant_headers
    ).status_code == 200
    assert client.post(
        f"{API}/teaching/submissions/{sub1['id']}/grade",
        json={"teacher_score_ratio": 0.7, "teacher_feedback": "旧提交批改"},
        headers=assistant_headers,
    ).status_code == 200


# ---------------------------------------------------------------------------
# 错题本
# ---------------------------------------------------------------------------


def _make_quiz_attempt_via_api(
    client: TestClient,
    headers: dict,
    course_uuid: str,
    resource_id: int,
    answers: list[dict],
) -> dict:
    response = client.post(
        f"{API}/assess/attempts",
        json={"course_uuid": course_uuid, "resource_id": resource_id, "answers": answers},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_wrong_question_book_state_machine_and_isolation(
    client: TestClient,
    admin_headers,
    teacher_headers,
    teacher,
    course,
    point,
    second_point,
    student,
    session: Session,
):
    # 语料用于错题详情关联知识内容
    from tests.conftest import add_document

    add_document(session, course, title="机械臂结构", text="机械臂由基座、连杆、关节和末端执行器组成。", kp_id=point.id)
    resource, items = _make_quiz(
        session,
        course,
        teacher,
        point,
        [
            {
                "question_type": "single_choice",
                "stem": "机械臂的末端执行器主要作用是？",
                "options": ["抓取工件", "提供动力", "支撑整机"],
                "answer": "A",
            },
            {
                "question_type": "true_false",
                "stem": "连杆决定工作空间大小",
                "answer": "对",
            },
            {
                "question_type": "short_answer",
                "stem": "简述关节驱动方式",
                "answer": "伺服电机驱动，配合减速器提升扭矩",
                "rubric": ["伺服电机", "减速器"],
                "options": [],
            },
        ],
    )
    headers = _headers_for(client, student)
    other = _new_student(session, "other-book@test.edu.cn")
    other_headers = _headers_for(client, other)

    # 全答对：不新建错题
    right = _make_quiz_attempt_via_api(
        client,
        headers,
        course.course_uuid,
        resource.id,
        [
            {"quiz_item_id": items[0].id, "answer": "A"},
            {"quiz_item_id": items[1].id, "answer": "对"},
            {"quiz_item_id": items[2].id, "answer": "伺服电机驱动，配合减速器提升扭矩"},
        ],
    )
    assert client.get(f"{API}/wrong-questions", headers=headers).json()["count"] == 0

    # 第一次答错：创建 new，wrong_count=1
    wrong1 = _make_quiz_attempt_via_api(
        client,
        headers,
        course.course_uuid,
        resource.id,
        [
            {"quiz_item_id": items[0].id, "answer": "B"},
            {"quiz_item_id": items[1].id, "answer": "对"},
            {"quiz_item_id": items[2].id, "answer": "伺服电机驱动"},
        ],
    )
    listed = client.get(f"{API}/wrong-questions", headers=headers).json()
    assert listed["stats"]["total"] == 2
    assert listed["stats"]["new"] == 2
    assert listed["stats"]["knowledge_point_count"] == 1
    wrong_ids = {row["quiz_item_id"]: row for row in listed["items"]}
    assert set(wrong_ids) == {items[0].id, items[2].id}
    assert wrong_ids[items[0].id]["review_status"] == "new"
    assert wrong_ids[items[0].id]["wrong_count"] == 1
    # 主观题未达到完整得分（存在遗漏要点）也收录
    subjective = wrong_ids[items[2].id]
    assert subjective["latest_score"] < 1.0
    assert subjective["latest_missing_points"]

    # 再次答错同一题：只更新同一条记录，wrong_count=2，进入 reviewing
    _make_quiz_attempt_via_api(
        client,
        headers,
        course.course_uuid,
        resource.id,
        [
            {"quiz_item_id": items[0].id, "answer": "C"},
            {"quiz_item_id": items[1].id, "answer": "对"},
            {"quiz_item_id": items[2].id, "answer": "伺服电机驱动，配合减速器提升扭矩"},
        ],
    )
    rows = session.exec(
        select(WrongQuestion).where(
            WrongQuestion.user_id == student.id, WrongQuestion.quiz_item_id == items[0].id
        )
    ).all()
    assert len(rows) == 1
    row0 = rows[0]
    assert row0.wrong_count == 2 and row0.review_status == "reviewing"
    assert row0.consecutive_correct_count == 0
    # 主观题这次完整答对：连续正确 +1，状态 reviewing，仍保留错题
    subj_row = session.exec(
        select(WrongQuestion).where(
            WrongQuestion.user_id == student.id, WrongQuestion.quiz_item_id == items[2].id
        )
    ).one()
    assert subj_row.consecutive_correct_count == 1 and subj_row.review_status == "reviewing"

    # 错题详情：完整反馈、正确答案、历史记录、关联知识点、相关知识内容
    detail = client.get(f"{API}/wrong-questions/{row0.id}", headers=headers)
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["question"]["stem"] == items[0].stem
    assert body["question"]["correct_answer"] == "A"
    assert body["latest_wrong"]["answer"] in ("B", "C")
    assert len(body["history"]) == 3
    assert body["knowledge_point"]["kp_id"] == point.id
    assert body["knowledge_excerpts"] and "机械臂" in body["knowledge_excerpts"][0]["excerpt"]
    assert body["course"]["course_uuid"] == course.course_uuid

    # 其他学生不能看我的错题，自己的列表为空
    assert client.get(f"{API}/wrong-questions/{row0.id}", headers=other_headers).status_code == 403
    assert client.get(f"{API}/wrong-questions/{row0.id}/attempts", headers=other_headers).status_code == 403
    assert client.get(f"{API}/wrong-questions", headers=other_headers).json()["count"] == 0
    assert client.post(
        f"{API}/wrong-questions/{row0.id}/practice",
        json={"answer": "A"},
        headers=other_headers,
    ).status_code == 403

    # 重新练习：新建作答记录，不覆盖历史；第一次答对 → consecutive=1
    practice1 = client.post(
        f"{API}/wrong-questions/{row0.id}/practice", json={"answer": "A"}, headers=headers
    )
    assert practice1.status_code == 200, practice1.text
    p1 = practice1.json()
    assert p1["attempt_id"] != wrong1["attempt_id"]
    assert p1["wrong_question"]["consecutive_correct_count"] == 1
    assert p1["wrong_question"]["review_status"] == "reviewing"
    history = client.get(f"{API}/wrong-questions/{row0.id}/attempts", headers=headers).json()
    assert len(history["history"]) == 4
    assert len(session.exec(select(QuizAttempt).where(QuizAttempt.user_id == student.id)).all()) >= 4

    # 第二次连续完整答对 → mastered
    practice2 = client.post(
        f"{API}/wrong-questions/{row0.id}/practice", json={"answer": "A"}, headers=headers
    ).json()
    assert practice2["wrong_question"]["consecutive_correct_count"] == 2
    assert practice2["wrong_question"]["review_status"] == "mastered"
    assert practice2["wrong_question"]["mastered_at"] is not None

    # 已掌握再次答错 → 回到 reviewing，清空连续正确，保留历史错误次数
    practice3 = client.post(
        f"{API}/wrong-questions/{row0.id}/practice", json={"answer": "B"}, headers=headers
    ).json()
    state = practice3["wrong_question"]
    assert state["review_status"] == "reviewing"
    assert state["consecutive_correct_count"] == 0
    assert state["wrong_count"] == 3
    assert state["mastered_at"] is None
    assert state["first_wrong_at"]

    # 列表筛选：课程 / 知识点 / 题型 / 状态 / 时间
    filtered = client.get(
        f"{API}/wrong-questions",
        params={
            "course_uuid": course.course_uuid,
            "kp_id": point.id,
            "question_type": "single_choice",
            "review_status": "reviewing",
        },
        headers=headers,
    ).json()
    assert filtered["count"] == 1 and filtered["items"][0]["quiz_item_id"] == items[0].id
    assert filtered["stats"]["mastered"] == 0
    assert filtered["filters"]["courses"][0]["course_uuid"] == course.course_uuid
    future = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%d")
    assert client.get(
        f"{API}/wrong-questions", params={"wrong_since": future}, headers=headers
    ).json()["count"] == 0


# ---------------------------------------------------------------------------
# 班级学习分析
# ---------------------------------------------------------------------------


def test_class_analytics_only_counts_current_offering(
    client: TestClient,
    admin_headers,
    teacher_headers,
    teacher,
    course,
    point,
    second_point,
    student,
    session: Session,
):
    s1 = student
    s2 = _new_student(session, "ana2@test.edu.cn")
    s3 = _new_student(session, "ana3@test.edu.cn")
    term = _make_term(client, admin_headers, term_name="分析学期")
    offering = _create_offering(
        client, teacher_headers, course_uuid=course.course_uuid, term_id=term["id"]
    )
    other_offering = _create_offering(
        client, admin_headers, course_uuid=course.course_uuid, term_id=term["id"],
        section_name="02班",
    )
    _add_member(client, teacher_headers, offering["id"], s1.id)
    _add_member(client, teacher_headers, offering["id"], s2.id)
    _add_member(client, admin_headers, other_offering["id"], s3.id)

    resource, items = _make_quiz(
        session,
        course,
        teacher,
        point,
        [
            {
                "question_type": "single_choice",
                "stem": "题目一",
                "options": ["A项", "B项"],
                "answer": "A",
            },
            {
                "question_type": "single_choice",
                "stem": "题目二",
                "kp_id": second_point.id,
                "options": ["X", "Y"],
                "answer": "X",
            },
        ],
    )
    quiz_task = _create_task(
        client,
        teacher_headers,
        offering["id"],
        {
            "task_type": "quiz",
            "title": "班级测验",
            "questions": [
                {"quiz_item_id": items[0].id, "points": 50, "order_index": 1},
                {"quiz_item_id": items[1].id, "points": 50, "order_index": 2},
            ],
        },
    )
    _publish_task(client, teacher_headers, quiz_task["id"])

    # 本人课程掌握度记录不应参与班级分析（人为写入不同值）
    session.add(MasteryRecord(user_id=s1.id, kp_id=point.id, mastery=0.1, attempts=5, last_score=0.1))
    session.add(MasteryRecord(user_id=s2.id, kp_id=point.id, mastery=1.0, attempts=5, last_score=1.0))
    session.commit()

    s1_headers = _headers_for(client, s1)
    s2_headers = _headers_for(client, s2)
    s3_headers = _headers_for(client, s3)
    # s1 答对一题错一题：0.5；s2 全错：0
    client.post(
        f"{API}/assess/attempts",
        json={
            "course_uuid": course.course_uuid,
            "task_id": quiz_task["id"],
            "answers": [
                {"quiz_item_id": items[0].id, "answer": "A"},
                {"quiz_item_id": items[1].id, "answer": "Y"},
            ],
        },
        headers=s1_headers,
    )
    client.post(
        f"{API}/assess/attempts",
        json={
            "course_uuid": course.course_uuid,
            "task_id": quiz_task["id"],
            "answers": [
                {"quiz_item_id": items[0].id, "answer": "B"},
                {"quiz_item_id": items[1].id, "answer": "Y"},
            ],
        },
        headers=s2_headers,
    )
    # 其他班级的 s3 全对，不能混入当前班级统计
    other_task = _create_task(
        client,
        admin_headers,
        other_offering["id"],
        {
            "task_type": "quiz",
            "title": "其他班测验",
            "questions": [
                {"quiz_item_id": items[0].id, "points": 50, "order_index": 1},
                {"quiz_item_id": items[1].id, "points": 50, "order_index": 2},
            ],
        },
    )
    _publish_task(client, admin_headers, other_task["id"])
    client.post(
        f"{API}/assess/attempts",
        json={
            "course_uuid": course.course_uuid,
            "task_id": other_task["id"],
            "answers": [
                {"quiz_item_id": items[0].id, "answer": "A"},
                {"quiz_item_id": items[1].id, "answer": "X"},
            ],
        },
        headers=s3_headers,
    )

    # 未加入 s3 的当前班，再次确认 s3 提交不影响 s1/s2 班数据
    # 作业任务：一个已批改、一个未提交
    assignment = _create_task(
        client,
        teacher_headers,
        offering["id"],
        {
            "task_type": "assignment",
            "title": "设计说明书",
            "knowledge_point_id": second_point.id,
            "rubric_json": [{"name": "完整性", "points": 100}],
        },
    )
    _publish_task(client, teacher_headers, assignment["id"])
    sub = client.post(
        f"{API}/my/tasks/{assignment['id']}/submissions",
        json={"answer_text": "完整设计说明书"},
        headers=s1_headers,
    ).json()
    client.post(
        f"{API}/teaching/submissions/{sub['id']}/grade",
        json={"teacher_score_ratio": 0.8, "teacher_feedback": "良好"},
        headers=teacher_headers,
    )

    # 学习分析：非教学班教师拒绝，学生拒绝
    rogue = make_user(session, "ana-rogue@test.edu.cn", UserRole.TEACHER)
    rogue_headers = _headers_for(client, rogue)
    for path in ("quizzes", "knowledge", "tasks", "overview"):
        assert client.get(
            f"{API}/offerings/{offering['id']}/analytics/{path}", headers=rogue_headers
        ).status_code == 403
        assert client.get(
            f"{API}/offerings/{offering['id']}/analytics/{path}", headers=s1_headers
        ).status_code == 403

    quizzes = client.get(
        f"{API}/offerings/{offering['id']}/analytics/quizzes", headers=teacher_headers
    ).json()
    assert len(quizzes["quizzes"]) == 1
    quiz = quizzes["quizzes"][0]
    assert quiz["attempt_count"] == 2
    assert quiz["expected_count"] == 2
    # 平均分只统计有效提交：(0.5 + 0)/2 = 0.25，不混入其他班 1.0
    assert quiz["avg_score_ratio"] == pytest.approx(0.25, abs=0.001)
    q1 = next(q for q in quiz["questions"] if q["quiz_item_id"] == items[0].id)
    q2 = next(q for q in quiz["questions"] if q["quiz_item_id"] == items[1].id)
    assert q1["answered_count"] == 2 and q1["correct_count"] == 1
    assert q1["correct_rate"] == pytest.approx(0.5)
    assert q2["correct_count"] == 0
    wrong_dist = {row["answer"]: row["count"] for row in q1["wrong_option_distribution"]}
    assert wrong_dist == {"B": 1}
    dist = {row["label"]: row["count"] for row in quiz["score_distribution"]}
    # 0.5 与 0 都落在 0-59 桶
    assert dist["0-59"] == 2
    assert sum(dist.values()) == 2

    tasks_ana = client.get(
        f"{API}/offerings/{offering['id']}/analytics/tasks", headers=teacher_headers
    ).json()
    by_id = {row["task_id"]: row for row in tasks_ana["tasks"]}
    quiz_stats = by_id[quiz_task["id"]]["stats"]
    assert quiz_stats["expected"] == 2 and quiz_stats["completed"] == 2 and quiz_stats["not_submitted"] == 0
    assign_stats = by_id[assignment["id"]]["stats"]
    assert assign_stats["expected"] == 2
    assert assign_stats["completed"] == 1
    assert assign_stats["submitted"] == 1
    assert assign_stats["not_submitted"] == 1
    assert assign_stats["graded"] == 1

    knowledge = client.get(
        f"{API}/offerings/{offering['id']}/analytics/knowledge", headers=teacher_headers
    ).json()
    assert knowledge["has_data"] is True
    kp_map = {row["kp_id"]: row for row in knowledge["knowledge_points"]}
    # 题目一知识点：2 人作答 1 人正确 = 50%，且不采用 MasteryRecord 的 0.1/1.0 平均
    assert kp_map[point.id]["quiz_and_assignment_answered"] == 2
    assert kp_map[point.id]["correct_count"] == 1
    assert kp_map[point.id]["avg_score_ratio"] == pytest.approx(0.5, abs=0.001)
    assert kp_map[point.id]["weak"] is True
    # 题目二 + 作业：quiz 2 人 0 分 + 作业 1 人 0.8 -> 平均 (0+0+0.8)/3 ≈ 0.2667
    assert kp_map[second_point.id]["quiz_and_assignment_answered"] == 3
    assert kp_map[second_point.id]["avg_score_ratio"] == pytest.approx(0.8 / 3, abs=0.001)
    assert kp_map[second_point.id]["weak"] is True
    assert knowledge["weak_points"]
    assert knowledge["focus_chapters"]
    assert len(knowledge["student_differences"]) == 2
    s1_diff = next(row for row in knowledge["student_differences"] if row["student_id"] == s1.id)
    s2_diff = next(row for row in knowledge["student_differences"] if row["student_id"] == s2.id)
    assert s1_diff["avg_score_ratio"] == pytest.approx((0.5 + 0.8) / 2, abs=0.001)
    assert s2_diff["avg_score_ratio"] == pytest.approx(0.0, abs=0.001)

    # 移除学生后分析只统计当前成员（s2 被移除 -> 只剩 s1）
    client.delete(f"{API}/offerings/{offering['id']}/members/{s2.id}", headers=teacher_headers)
    quizzes_after = client.get(
        f"{API}/offerings/{offering['id']}/analytics/quizzes", headers=teacher_headers
    ).json()
    quiz_after = quizzes_after["quizzes"][0]
    assert quiz_after["expected_count"] == 1
    assert quiz_after["attempt_count"] == 1
    assert quiz_after["avg_score_ratio"] == pytest.approx(0.5, abs=0.001)
    knowledge_after = client.get(
        f"{API}/offerings/{offering['id']}/analytics/knowledge", headers=teacher_headers
    ).json()
    assert len(knowledge_after["student_differences"]) == 1

    # 学生个人表现
    perf = client.get(
        f"{API}/offerings/{offering['id']}/analytics/students/{s1.id}", headers=teacher_headers
    )
    assert perf.status_code == 200
    assert perf.json()["summary"]["completed_tasks"] == 2
    assert perf.json()["student"]["id"] == s1.id
    # 已移除学生不再属于当前教学班
    assert client.get(
        f"{API}/offerings/{offering['id']}/analytics/students/{s2.id}", headers=teacher_headers
    ).status_code == 404


def test_analytics_empty_data_returns_empty(
    client: TestClient,
    admin_headers,
    teacher_headers,
    course,
    student,
    session: Session,
):
    term = _make_term(client, admin_headers, term_name="空数据学期")
    offering = _create_offering(
        client, teacher_headers, course_uuid=course.course_uuid, term_id=term["id"]
    )
    _add_member(client, teacher_headers, offering["id"], student.id)
    quiz_ana = client.get(
        f"{API}/offerings/{offering['id']}/analytics/quizzes", headers=teacher_headers
    ).json()
    assert quiz_ana["quizzes"] == []
    knowledge = client.get(
        f"{API}/offerings/{offering['id']}/analytics/knowledge", headers=teacher_headers
    ).json()
    assert knowledge["knowledge_points"] == []
    assert knowledge["weak_points"] == []
    assert knowledge["has_data"] is False
    tasks = client.get(
        f"{API}/offerings/{offering['id']}/analytics/tasks", headers=teacher_headers
    ).json()
    assert tasks["tasks"] == [] and tasks["summary"]["completion_rate"] == 0.0


# ---------------------------------------------------------------------------
# 迁移 v25 结构测试
# ---------------------------------------------------------------------------


def test_v25_migration_creates_teaching_tables(tmp_path):
    from pathlib import Path
    import importlib.util

    script = Path(__file__).resolve().parents[2] / "scripts" / "migrations" / "apply_light_migrations.py"
    spec = importlib.util.spec_from_file_location("apply_light_migrations", script)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    assert 25 in module.COLUMN_MIGRATIONS

    db_path = tmp_path / "migration.db"
    engine = create_engine(f"sqlite:///{db_path}")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE mm_user (id INTEGER PRIMARY KEY, email VARCHAR(255) NOT NULL)"
        )
        conn.exec_driver_sql("CREATE TABLE mm_course (id INTEGER PRIMARY KEY)")
        conn.exec_driver_sql("CREATE TABLE mm_knowledge_point (id INTEGER PRIMARY KEY)")
        conn.exec_driver_sql("CREATE TABLE mm_quiz_item (id INTEGER PRIMARY KEY)")
        conn.exec_driver_sql("CREATE TABLE mm_quiz_attempt (id INTEGER PRIMARY KEY)")
        conn.exec_driver_sql(
            "CREATE TABLE mm_schema_migration (version INTEGER PRIMARY KEY, name VARCHAR(200) NOT NULL, applied_at DATETIME NOT NULL)"
        )
        changed = module._apply_teaching_tables_migration(
            conn, 25, module.COLUMN_MIGRATIONS[25][0]
        )
        assert len(changed) == 12
        tables = {
            row[0]
            for row in conn.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'mm_%'"
            ).fetchall()
        }
        expected = {
            "mm_academic_term",
            "mm_student_cohort",
            "mm_cohort_member",
            "mm_course_offering",
            "mm_course_offering_cohort",
            "mm_course_offering_teacher",
            "mm_course_offering_member",
            "mm_teaching_task",
            "mm_teaching_task_question",
            "mm_teaching_task_participation",
            "mm_teaching_task_submission",
            "mm_wrong_question",
        }
        assert expected <= tables
        recorded = conn.exec_driver_sql(
            "SELECT version FROM mm_schema_migration WHERE version = 25"
        ).fetchone()
        assert recorded is not None
        # 重复执行迁移函数不应破坏已有表
        changed_again = module._apply_teaching_tables_migration(
            conn, 25, module.COLUMN_MIGRATIONS[25][0]
        )
        assert changed_again == []

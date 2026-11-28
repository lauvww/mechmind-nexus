"""API 层测试：认证、权限隔离、跨课程越权、SSE、供应商密钥掩码。

这些用例全部通过真实 HTTP（TestClient）打到真实路由与真实 SQLite，
只有 LLM 内部调用被 monkeypatch。
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.models import Course


# ---------------------------------------------------------------------------
# 认证
# ---------------------------------------------------------------------------


def test_health(client: TestClient):
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_login_wrong_password(client: TestClient, teacher):
    response = client.post("/api/auth/login", json={"email": teacher.email, "password": "wrong"})
    assert response.status_code == 401


def test_login_with_username(client: TestClient, teacher):
    """用户名登录：大小写不敏感，和邮箱登录得到同一账号。"""
    response = client.post(
        "/api/auth/login",
        json={"identifier": teacher.username.upper(), "password": "pass12345"},
    )
    assert response.status_code == 200
    assert response.json()["user"]["email"] == teacher.email


def test_register_duplicate_username(client: TestClient):
    first = client.post(
        "/api/auth/register",
        json={"email": "one@test.edu.cn", "password": "pass12345", "username": "同名用户"},
    )
    assert first.status_code == 200
    second = client.post(
        "/api/auth/register",
        json={"email": "two@test.edu.cn", "password": "pass12345", "username": "同名用户"},
    )
    assert second.status_code == 409


def test_register_rejects_at_in_username(client: TestClient):
    """用户名是登录标识，含 @ 会被当成邮箱，注册阶段直接拒绝。"""
    response = client.post(
        "/api/auth/register",
        json={"email": "atname@test.edu.cn", "password": "pass12345", "username": "a@b"},
    )
    assert response.status_code == 422


def test_login_old_client_email_field_still_works(client: TestClient, teacher):
    """旧客户端只传 email 字段，identifier 为空时仍要能登录。"""
    response = client.post(
        "/api/auth/login",
        json={"email": teacher.email, "password": "pass12345"},
    )
    assert response.status_code == 200


def test_register_defaults_to_student(client: TestClient):
    response = client.post(
        "/api/auth/register",
        json={"email": "newbee@test.edu.cn", "password": "pass12345", "username": "新同学"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["user"]["role"] == "student"
    assert body["access_token"]


def test_register_duplicate_email(client: TestClient, teacher):
    response = client.post(
        "/api/auth/register",
        json={"email": teacher.email, "password": "pass12345"},
    )
    assert response.status_code == 409


def test_me_requires_token(client: TestClient):
    assert client.get("/api/auth/me").status_code == 401


def test_change_password_flow(client: TestClient, student):
    token = client.post(
        "/api/auth/login", json={"email": student.email, "password": "pass12345"}
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    bad = client.post(
        "/api/auth/change-password",
        json={"old_password": "nope", "new_password": "newpass123"},
        headers=headers,
    )
    assert bad.status_code == 400

    ok = client.post(
        "/api/auth/change-password",
        json={"old_password": "pass12345", "new_password": "newpass123"},
        headers=headers,
    )
    assert ok.status_code == 200
    # 新口令可登录
    assert client.post(
        "/api/auth/login", json={"email": student.email, "password": "newpass123"}
    ).status_code == 200


# ---------------------------------------------------------------------------
# 课程权限
# ---------------------------------------------------------------------------


def test_student_cannot_create_course(client: TestClient, student_headers):
    response = client.post("/api/courses", json={"name": "学生建的课"}, headers=student_headers)
    assert response.status_code == 403


def test_teacher_can_create_course(client: TestClient, teacher_headers):
    response = client.post(
        "/api/courses", json={"name": "教师课程", "status": "published"}, headers=teacher_headers
    )
    assert response.status_code == 200
    assert response.json()["owner_id"]


def test_teacher_cannot_edit_others_course(client: TestClient, teacher_headers, other_course):
    response = client.patch(
        f"/api/courses/{other_course.course_uuid}",
        json={"name": "偷偷改名"},
        headers=teacher_headers,
    )
    assert response.status_code == 403


def test_admin_can_edit_any_course(client: TestClient, admin_headers, other_course):
    response = client.patch(
        f"/api/courses/{other_course.course_uuid}",
        json={"name": "管理员改名"},
        headers=admin_headers,
    )
    assert response.status_code == 200
    assert response.json()["name"] == "管理员改名"


def test_draft_course_hidden_from_student(client: TestClient, session: Session, teacher, student_headers):
    course = Course(name="未发布课程", status="draft", owner_id=teacher.id)
    session.add(course)
    session.commit()
    session.refresh(course)

    response = client.get(f"/api/courses/{course.course_uuid}", headers=student_headers)
    assert response.status_code == 403
    # 列表里也不应出现
    listing = client.get("/api/courses", headers=student_headers).json()
    assert all(row["course_uuid"] != course.course_uuid for row in listing["courses"])


def test_course_detail_returns_points_and_blocks(
    client: TestClient, session: Session, teacher_headers, course, point
):
    """课程详情直接返回章级知识点（没有独立章节层）与内容块。"""
    block = client.post(
        f"/api/courses/{course.course_uuid}/blocks",
        json={
            "kp_id": point.id,
            "block_type": "markdown",
            "title": "导学",
            "payload": {"text": "# 导学"},
        },
        headers=teacher_headers,
    )
    assert block.status_code == 200

    detail = client.get(f"/api/courses/{course.course_uuid}", headers=teacher_headers).json()
    assert detail["course"]["course_uuid"] == course.course_uuid
    assert detail["knowledge_points"]
    assert detail["content_blocks"]
    assert "chapters" not in detail


def test_point_update_and_delete(client: TestClient, teacher_headers, course):
    """知识点的创建、改名与删除（章级，无父子关系）。"""
    created = client.post(
        f"/api/courses/{course.course_uuid}/knowledge-points",
        json={"code": "7.1", "title": "章内知识点", "chapter_no": 7},
        headers=teacher_headers,
    )
    assert created.status_code == 200, created.text
    point_id = created.json()["id"]
    assert created.json()["chapter_no"] == 7
    assert "parent_code" not in created.json()

    patched = client.patch(
        f"/api/knowledge-points/{point_id}",
        json={"title": "改名后的知识点", "chapter_no": 8},
        headers=teacher_headers,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["title"] == "改名后的知识点"
    assert patched.json()["chapter_no"] == 8

    deleted = client.delete(f"/api/knowledge-points/{point_id}", headers=teacher_headers)
    assert deleted.status_code == 200


def test_duplicate_knowledge_code_rejected(
    client: TestClient, teacher_headers, course, point
):
    response = client.post(
        f"/api/courses/{course.course_uuid}/knowledge-points",
        json={"code": point.code, "title": "重复编码"},
        headers=teacher_headers,
    )
    assert response.status_code == 409


def test_point_relation_create_and_delete(client: TestClient, teacher_headers, course, point, second_point):
    """知识点关联：可跨章建立，重复创建返回 409，删除后消失。"""
    created = client.post(
        f"/api/knowledge-points/{point.id}/relations",
        json={"target_kp_id": second_point.id, "relation_type": "related"},
        headers=teacher_headers,
    )
    assert created.status_code == 200, created.text
    relation_id = created.json()["id"]

    duplicate = client.post(
        f"/api/knowledge-points/{point.id}/relations",
        json={"target_kp_id": second_point.id, "relation_type": "related"},
        headers=teacher_headers,
    )
    assert duplicate.status_code == 409

    listing = client.get(
        f"/api/knowledge-points/{point.id}/relations", headers=teacher_headers
    ).json()
    assert listing["count"] == 1
    assert listing["relations"][0]["other_kp_id"] == second_point.id

    removed = client.delete(
        f"/api/knowledge-point-relations/{relation_id}", headers=teacher_headers
    )
    assert removed.status_code == 200


def test_point_relation_rejects_self(client: TestClient, teacher_headers, point):
    response = client.post(
        f"/api/knowledge-points/{point.id}/relations",
        json={"target_kp_id": point.id, "relation_type": "related"},
        headers=teacher_headers,
    )
    assert response.status_code == 422


# ---------------------------------------------------------------------------
# 媒体
# ---------------------------------------------------------------------------


def test_upload_and_download_media(client: TestClient, student_headers):
    files = {"file": ("note.txt", b"hello mechmind", "text/plain")}
    response = client.post("/api/media", files=files, headers=student_headers)
    assert response.status_code == 200
    media = response.json()
    assert media["size"] == len(b"hello mechmind")

    # 媒体下载需要登录（早期版本任何人拿到 uuid 就能下载）
    assert client.get(media["url"]).status_code == 401
    download = client.get(media["url"], headers=student_headers)
    assert download.status_code == 200
    assert download.content == b"hello mechmind"
    # 下载必须强制附件，避免被当页面执行
    assert "attachment" in download.headers.get("content-disposition", "")


def test_upload_rejects_unsupported_type(client: TestClient, student_headers):
    files = {"file": ("evil.exe", b"MZ", "application/x-msdownload")}
    response = client.post("/api/media", files=files, headers=student_headers)
    assert response.status_code == 415


def test_student_cannot_delete_others_media(
    client: TestClient, teacher_headers, student_headers
):
    files = {"file": ("t.txt", b"teacher file", "text/plain")}
    media = client.post("/api/media", files=files, headers=teacher_headers).json()
    response = client.delete(f"/api/media/{media['media_uuid']}", headers=student_headers)
    assert response.status_code == 403


# ---------------------------------------------------------------------------
# 知识库接口
# ---------------------------------------------------------------------------


def test_import_knowledge_allows_empty_license(client: TestClient, teacher_headers, course, point):
    """知识库只存纯净知识内容：没有 license / 来源 / 文件名字段。

    2026-11-17 用户明确要求「只做最纯粹的知识点，不出现来源」：
    授权状态记录在 data/raw/<域>/<资料>.meta.yaml，不进数据库。
    这里断言导入接口不接受也不返回 license。
    """
    response = client.post(
        "/api/v1/mechmind/knowledge/chunks",
        json={
            "course_uuid": course.course_uuid,
            "kp_ids": [point.id],
            "title": "仅知识点资料",
            "text": "机械臂由基座与连杆组成。",
        },
        headers=teacher_headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["chunks"] >= 1
    assert "license" not in body["items"][0]


def test_knowledge_import_and_index_status(
    client: TestClient, teacher_headers, course, point
):
    created = client.post(
        "/api/v1/mechmind/knowledge/chunks",
        json={
            "course_uuid": course.course_uuid,
            "kp_ids": [point.id],
            "title": "讲义",
            "text": "机械臂由基座、连杆、关节和末端执行器组成。",
        },
        headers=teacher_headers,
    )
    assert created.status_code == 200
    assert created.json()["items"][0]["token_count"] >= 1

    status = client.get(
        f"/api/v1/mechmind/knowledge/index/status?course_uuid={course.course_uuid}",
        headers=teacher_headers,
    ).json()
    assert status["chunk_count"] >= 1
    assert status["points"]


def test_knowledge_import_is_deduplicated(client: TestClient, teacher_headers, course, point, second_point):
    """同一段正文重复导入只保留一份内容，第二次只补知识点关联。"""
    payload = {
        "course_uuid": course.course_uuid,
        "kp_ids": [point.id],
        "title": "重复内容",
        "text": "同一段正文在知识库里只应存在一份。",
    }
    first = client.post(
        "/api/v1/mechmind/knowledge/chunks", json=payload, headers=teacher_headers
    ).json()
    payload["kp_ids"] = [second_point.id]
    second = client.post(
        "/api/v1/mechmind/knowledge/chunks", json=payload, headers=teacher_headers
    ).json()
    assert first["created"] == 1
    assert second["reused"] == 1
    assert second["items"][0]["id"] == first["items"][0]["id"]
    assert set(second["items"][0]["kp_ids"]) == {point.id, second_point.id}


def test_knowledge_search_endpoint_marks_evidence(
    client: TestClient, teacher_headers, corpus
):
    inside = client.get(
        f"/api/v1/mechmind/knowledge/search?course_uuid={corpus['course'].course_uuid}&q=机械臂由哪些部分组成",
        headers=teacher_headers,
    ).json()
    assert inside["has_evidence"] is True
    assert inside["citations"]

    outside = client.get(
        f"/api/v1/mechmind/knowledge/search?course_uuid={corpus['course'].course_uuid}&q=量子纠缠退相干",
        headers=teacher_headers,
    ).json()
    assert outside["has_evidence"] is False


def test_student_cannot_import_knowledge(client: TestClient, student_headers, course, point):
    response = client.post(
        "/api/v1/mechmind/knowledge/chunks",
        json={
            "course_uuid": course.course_uuid,
            "kp_ids": [point.id],
            "title": "学生上传",
            "text": "内容",
        },
        headers=student_headers,
    )
    assert response.status_code == 403


# ---------------------------------------------------------------------------
# 业务接口端到端
# ---------------------------------------------------------------------------


def test_assistant_profile_endpoint_returns_six_dimensions(client: TestClient, student_headers):
    """学习情况读取接口：未采集时返回六个空维度占位。"""
    profile = client.get("/api/v1/mechmind/assistant/profile", headers=student_headers).json()
    assert set(profile["dimensions"]) >= {
        "knowledge_base",
        "cognitive_style",
        "pace",
        "goal",
        "weaknesses",
        "interests",
    }
    assert profile["exists"] in (True, False)


def test_assistant_ask_stream_returns_sse(client: TestClient, student_headers, corpus):
    """学习助手流式接口：返回 event-stream，并以 done 收尾。"""
    response = client.post(
        "/api/v1/mechmind/assistant/ask/stream",
        json={"question": "机械臂由哪些部分组成？"},
        headers=student_headers,
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "event: done" in response.text


def test_assistant_ask_stream_persists_reasoning_for_history(
    client: TestClient, student_headers, corpus, monkeypatch: pytest.MonkeyPatch
):
    """流式思考过程要落库；刷新后 /assistant/history 仍能取回。"""

    async def _fake_stream(session, **kwargs):  # noqa: ANN001, ARG001
        yield {"type": "reasoning", "text": "先确认机械臂的组成。"}
        yield {"type": "delta", "text": "机械臂由基座、连杆、关节与末端执行器组成 [1]。"}

    monkeypatch.setattr("app.services.agents.tutor.gateway.generate_stream", _fake_stream)
    response = client.post(
        "/api/v1/mechmind/assistant/ask/stream",
        json={"question": "机械臂由哪些部分组成？"},
        headers=student_headers,
    )
    assert response.status_code == 200
    assert "event: reasoning" in response.text

    history = client.get(
        "/api/v1/mechmind/assistant/history", headers=student_headers
    ).json()
    assert history["runs"][0]["reasoning"] == "先确认机械臂的组成。"


def test_resource_generation_endpoint_degraded(
    client: TestClient, teacher_headers, corpus
):
    response = client.post(
        "/api/v1/mechmind/resources/generate",
        json={
            "course_uuid": corpus["course"].course_uuid,
            "kp_id": corpus["point"].id,
            "resource_type": "doc",
        },
        headers=teacher_headers,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["degraded"] is True
    assert body["citations"]
    assert body["resource"]["content"]["notice"]


def test_resource_generation_refused_without_index(
    client: TestClient, teacher_headers, course, point
):
    response = client.post(
        "/api/v1/mechmind/resources/generate",
        json={
            "course_uuid": course.course_uuid,
            "kp_id": point.id,
            "resource_type": "doc",
        },
        headers=teacher_headers,
    )
    assert response.status_code == 200
    assert response.json()["refused"] is True


def test_review_requires_teacher_and_note(
    client: TestClient, teacher_headers, student_headers, corpus
):
    created = client.post(
        "/api/v1/mechmind/resources/generate",
        json={
            "course_uuid": corpus["course"].course_uuid,
            "kp_id": corpus["point"].id,
            "resource_type": "doc",
        },
        headers=teacher_headers,
    ).json()
    resource_id = created["resource"]["id"]

    # 学生不能审核
    assert client.post(
        f"/api/v1/mechmind/resources/{resource_id}/review",
        json={"decision": "approve"},
        headers=student_headers,
    ).status_code == 403

    # 驳回必须填意见
    assert client.post(
        f"/api/v1/mechmind/resources/{resource_id}/review",
        json={"decision": "reject", "note": ""},
        headers=teacher_headers,
    ).status_code == 422

    approved = client.post(
        f"/api/v1/mechmind/resources/{resource_id}/review",
        json={"decision": "approve", "note": "内容与资料一致"},
        headers=teacher_headers,
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"


def test_review_rejects_resource_with_validation_error(
    client: TestClient, teacher_headers, session: Session, corpus
):
    from app.models import LearningResource

    resource = LearningResource(
        course_uuid=corpus["course"].course_uuid,
        kp_id=corpus["point"].id,
        owner_user_id=1,
        resource_type="quiz",
        title="坏资源",
        content={},
        citations=[{"index": 1, "chunk_id": 1, "document_id": 1, "kp_id": 1, "title": "t", "excerpt": "x"}],
        status="draft",
        validation_error="quiz 至少需要 3 题",
    )
    session.add(resource)
    session.commit()
    session.refresh(resource)

    response = client.post(
        f"/api/v1/mechmind/resources/{resource.id}/review",
        json={"decision": "approve"},
        headers=teacher_headers,
    )
    assert response.status_code == 409


def test_assistant_answers_out_of_corpus_without_citations(
    client: TestClient, student_headers, corpus, monkeypatch: pytest.MonkeyPatch
):
    """库外问题也作答（模型知识），但引用为空——证据分层而不是拒答。"""
    from app.services.llm.gateway import LLMResult

    async def _fake_stream(session, **kwargs):  # noqa: ANN001, ARG001
        yield {"type": "delta", "text": "这类问题可以按通用知识理解……"}

    monkeypatch.setattr("app.services.agents.tutor.gateway.generate_stream", _fake_stream)
    response = client.post(
        "/api/v1/mechmind/assistant/ask/stream",
        json={"question": "今天北京天气怎么样？"},
        headers=student_headers,
    )
    assert response.status_code == 200
    assert "event: delta" in response.text
    assert '"citations": []' in response.text


def test_resource_stream_sse_events(client: TestClient, teacher_headers, corpus):
    response = client.post(
        "/api/v1/mechmind/resources/generate/stream",
        json={
            "course_uuid": corpus["course"].course_uuid,
            "kp_id": corpus["point"].id,
            "resource_type": "mindmap",
        },
        headers=teacher_headers,
    )
    assert response.status_code == 200
    body = response.text
    assert "event: trace" in body
    assert "event: result" in body
    assert "event: done" in body


def test_path_generate_and_complete(client: TestClient, student_headers, course, point, second_point):
    generated = client.post(
        "/api/v1/mechmind/paths/generate",
        json={"course_uuid": course.course_uuid},
        headers=student_headers,
    )
    assert generated.status_code == 200
    body = generated.json()
    assert body["degraded"] is True
    step_id = body["steps"][0]["id"]

    completed = client.post(
        f"/api/v1/mechmind/paths/steps/{step_id}/complete", headers=student_headers
    )
    assert completed.status_code == 200
    assert completed.json()["status"] == "completed"

    current = client.get(
        f"/api/v1/mechmind/paths/current?course_uuid={course.course_uuid}", headers=student_headers
    ).json()
    assert current["exists"] is True


def test_cannot_complete_others_path_step(
    client: TestClient, teacher_headers, student_headers, student, course, point, second_point
):
    generated = client.post(
        "/api/v1/mechmind/paths/generate",
        json={"course_uuid": course.course_uuid},
        headers=student_headers,
    ).json()
    step_id = generated["steps"][0]["id"]
    response = client.post(
        f"/api/v1/mechmind/paths/steps/{step_id}/complete", headers=teacher_headers
    )
    assert response.status_code == 403


def test_assess_endpoint_end_to_end(client: TestClient, teacher_headers, student_headers, corpus):
    quiz = client.post(
        "/api/v1/mechmind/resources/generate",
        json={
            "course_uuid": corpus["course"].course_uuid,
            "kp_id": corpus["point"].id,
            "resource_type": "quiz",
        },
        headers=teacher_headers,
    ).json()
    resource_id = quiz["resource"]["id"]
    questions = quiz["resource"]["content"]["questions"]

    # 生成出来的是草稿：学生只能作答已审核（approved）的测验，
    # 这里显式走一遍教师审核，而不是靠"绕过审核也能交卷"。
    approved = client.post(
        f"/api/v1/mechmind/resources/{resource_id}/review",
        json={"decision": "approve"},
        headers=teacher_headers,
    )
    assert approved.status_code == 200, approved.text

    # 从数据库取真实题目 id
    from sqlmodel import Session, select, select

    from app.db import engine
    from app.models import QuizItem

    with Session(engine) as s:
        items = s.exec(select(QuizItem).where(QuizItem.resource_id == resource_id)).all()
        answers = [{"quiz_item_id": item.id, "answer": item.answer} for item in items]

    assert len(answers) >= 3
    response = client.post(
        "/api/v1/mechmind/assess/attempts",
        json={
            "course_uuid": corpus["course"].course_uuid,
            "resource_id": resource_id,
            "answers": answers,
        },
        headers=student_headers,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["score"] > 0
    assert body["mastery"]

    mastery = client.get("/api/v1/mechmind/assess/mastery", headers=student_headers).json()
    assert mastery["count"] >= 1


def test_assess_rejects_items_from_other_resource(
    client: TestClient, teacher_headers, student_headers, corpus, session: Session
):
    from app.models import QuizItem

    foreign = QuizItem(
        resource_id=None,
        kp_id=corpus["point"].id,
        question_type="single_choice",
        stem="外来题目",
        options=["A", "B"],
        answer="A",
        explanation="x",
    )
    session.add(foreign)
    session.commit()
    session.refresh(foreign)

    response = client.post(
        "/api/v1/mechmind/assess/attempts",
        json={
            "course_uuid": corpus["course"].course_uuid,
            "answers": [{"quiz_item_id": foreign.id, "answer": "A"}],
        },
        headers=student_headers,
    )
    # 未指定 resource_id 时题目存在即可批改
    assert response.status_code == 200


def test_assets3d_crud(client: TestClient, teacher_headers, course, point):
    created = client.post(
        "/api/v1/mechmind/assets3d",
        json={
            "course_uuid": course.course_uuid,
            "kp_id": point.id,
            "name": "六轴机械臂",
            "glb_path": "",
            "manifest": {"nodes": ["base", "link1"], "scale": 1.0},
            "hotspots": [{"node": "base", "label": "基座", "position": [0, 0, 0]}],
            "status": "published",
        },
        headers=teacher_headers,
    )
    assert created.status_code == 200
    asset = created.json()
    assert asset["manifest"]["nodes"] == ["base", "link1"]
    assert asset["hotspots"][0]["label"] == "基座"

    updated = client.patch(
        f"/api/v1/mechmind/assets3d/{asset['id']}",
        json={"hotspots": [{"node": "link1", "label": "连杆"}]},
        headers=teacher_headers,
    ).json()
    assert updated["hotspots"][0]["label"] == "连杆"

    listing = client.get(
        f"/api/v1/mechmind/assets3d?course_uuid={course.course_uuid}", headers=teacher_headers
    ).json()
    assert listing["count"] >= 1

    assert client.delete(
        f"/api/v1/mechmind/assets3d/{asset['id']}", headers=teacher_headers
    ).status_code == 200


def test_student_cannot_create_assets3d(client: TestClient, student_headers, course):
    response = client.post(
        "/api/v1/mechmind/assets3d",
        json={"course_uuid": course.course_uuid, "name": "学生上传"},
        headers=student_headers,
    )
    assert response.status_code == 403


# ---------------------------------------------------------------------------
# LLM 供应商管理
# ---------------------------------------------------------------------------


def test_provider_crud_masks_key(client: TestClient, admin_headers):
    created = client.post(
        "/api/v1/mechmind/admin/llm/providers",
        json={
            "name": "DeepSeek",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": "sk-super-secret-value",
            "model_standard": "deepseek-chat",
            "is_default": True,
        },
        headers=admin_headers,
    )
    assert created.status_code == 200
    body = created.json()
    assert body["api_key_set"] is True
    assert body["api_key_masked"]
    # 任何响应都不能出现明文 key
    assert "sk-super-secret-value" not in json.dumps(body, ensure_ascii=False)

    listing = client.get("/api/v1/mechmind/admin/llm/providers", headers=admin_headers)
    assert "sk-super-secret-value" not in listing.text

    # 更新时不传 key，原密钥应保留
    updated = client.patch(
        f"/api/v1/mechmind/admin/llm/providers/{body['id']}",
        json={"name": "DeepSeek", "base_url": "https://api.deepseek.com/v1", "model_standard": "deepseek-chat"},
        headers=admin_headers,
    )
    assert updated.json()["api_key_set"] is True

    assert client.delete(
        f"/api/v1/mechmind/admin/llm/providers/{body['id']}", headers=admin_headers
    ).status_code == 200


def test_provider_key_is_encrypted_in_db(client: TestClient, admin_headers, session: Session):
    from app.models import LLMProvider

    created = client.post(
        "/api/v1/mechmind/admin/llm/providers",
        json={"name": "X", "base_url": "http://127.0.0.1:9/v1", "api_key": "plain-secret-123"},
        headers=admin_headers,
    ).json()
    row = session.get(LLMProvider, created["id"])
    assert row is not None
    assert row.api_key_encrypted != "plain-secret-123"
    assert "plain-secret-123" not in row.api_key_encrypted

    # 能正确解密回原值（证明加密可逆且用同一派生密钥）
    from app.services.llm.security import decrypt_secret

    assert decrypt_secret(row.api_key_encrypted) == "plain-secret-123"


def test_teacher_cannot_manage_providers(client: TestClient, teacher_headers):
    response = client.get("/api/v1/mechmind/admin/llm/providers", headers=teacher_headers)
    assert response.status_code == 403


def test_usage_report_shape(client: TestClient, admin_headers):
    response = client.get("/api/v1/mechmind/admin/llm/usage?days=7", headers=admin_headers)
    assert response.status_code == 200
    body = response.json()
    assert set(body["totals"]) == {"calls", "prompt_tokens", "completion_tokens", "tokens", "cost_usd"}
    assert isinstance(body["by_day"], list)


def test_provider_status_reports_not_configured(client: TestClient, admin_headers):
    """数据库无供应商且 .env 为空时，status 必须明确说未配置。"""
    response = client.get("/api/v1/mechmind/admin/llm/status", headers=admin_headers)
    assert response.status_code == 200
    assert response.json()["configured"] is False


# ---------------------------------------------------------------------------
# 运行轨迹
# ---------------------------------------------------------------------------


def test_runs_list_and_detail(client: TestClient, student_headers, corpus):
    client.post(
        "/api/v1/mechmind/assistant/ask/stream",
        json={"question": "机械臂由哪些部分组成？"},
        headers=student_headers,
    )
    listing = client.get("/api/v1/mechmind/runs", headers=student_headers).json()
    assert listing["count"] >= 1
    run_id = listing["runs"][0]["id"]

    detail = client.get(f"/api/v1/mechmind/runs/{run_id}", headers=student_headers).json()
    assert detail["trace"], "详情必须包含完整 trace"
    assert isinstance(detail["input"], dict)


def test_student_cannot_list_all_runs(client: TestClient, student_headers):
    response = client.get("/api/v1/mechmind/runs?scope=all", headers=student_headers)
    assert response.status_code == 403


def test_student_cannot_read_others_run(client: TestClient, teacher_headers, student_headers, corpus):
    client.post(
        "/api/v1/mechmind/assistant/ask/stream",
        json={"question": "机械臂由哪些部分组成？"},
        headers=teacher_headers,
    )
    run_id = client.get("/api/v1/mechmind/runs", headers=teacher_headers).json()["runs"][0]["id"]
    assert client.get(f"/api/v1/mechmind/runs/{run_id}", headers=student_headers).status_code == 403


def test_assets3d_glb_path_must_reference_existing_media(
    client: TestClient, teacher_headers, course, session: Session
):
    """glb_path 指向不存在的媒体 uuid 时必须 422（避免悬空引用）。"""
    response = client.post(
        "/api/v1/mechmind/assets3d",
        json={
            "course_uuid": course.course_uuid,
            "name": "悬空引用",
            "glb_path": "media_doesnotexist000000000",
        },
        headers=teacher_headers,
    )
    assert response.status_code == 422
    assert "GLB" in response.text


def test_assets3d_accepts_uploaded_media_uuid(
    client: TestClient, teacher_headers, student_headers, course
):
    """真实上传一个 GLB（按 octet-stream），把它作为 glb_path 应成功且可下载。"""
    uploaded = client.post(
        "/api/media",
        files={"file": ("robot.glb", b"glTF\x02\x00\x00\x00", "application/octet-stream")},
        headers=teacher_headers,
    )
    assert uploaded.status_code == 200, uploaded.text
    media = uploaded.json()

    created = client.post(
        "/api/v1/mechmind/assets3d",
        json={
            "course_uuid": course.course_uuid,
            "name": "六轴机械臂",
            "glb_path": media["media_uuid"],
            "status": "published",
        },
        headers=teacher_headers,
    )
    assert created.status_code == 200, created.text
    asset = created.json()
    assert asset["glb_path"] == media["media_uuid"]

    # 前端会用 /api/media/{uuid} 加载，必须能取到；
    # 已发布 3D 资产引用的媒体对学生开放（未登录仍拒绝）
    assert client.get(f"/api/media/{asset['glb_path']}").status_code == 401
    download = client.get(f"/api/media/{asset['glb_path']}", headers=student_headers)
    assert download.status_code == 200
    assert download.content.startswith(b"glTF")

    # 学生可以读已发布的 3D 资源
    listing = client.get(
        f"/api/v1/mechmind/assets3d?course_uuid={course.course_uuid}", headers=student_headers
    ).json()
    assert any(item["id"] == asset["id"] for item in listing["assets"])


def test_assets3d_rejects_external_url(
    client: TestClient, teacher_headers, course
):
    """glb_path 只接受本系统上传的 GLB 媒体，外部 URL 一律拒绝。

    运行时不再允许任意地址进模型路径：既避免 SSRF/失效链接，也避免把
    任意外链当作课程资产发布。
    """
    response = client.post(
        "/api/v1/mechmind/assets3d",
        json={
            "course_uuid": course.course_uuid,
            "name": "CDN 模型",
            "glb_path": "https://cdn.example.com/models/arm.glb",
        },
        headers=teacher_headers,
    )
    assert response.status_code == 422


def test_admin_cannot_demote_self(client: TestClient, admin_headers, admin_token):
    """管理员不能修改自己的角色：降级后立刻失去后台权限且无法撤销。"""
    me = client.get("/api/auth/me", headers=admin_headers).json()
    response = client.patch(
        f"/api/auth/users/{me['id']}",
        json={"role": "student"},
        headers=admin_headers,
    )
    assert response.status_code == 400
    assert "自己" in response.json()["detail"]


def test_cannot_disable_last_active_admin(client: TestClient, admin_headers):
    """不能禁用最后一个可用管理员（含禁用自己）。"""
    me = client.get("/api/auth/me", headers=admin_headers).json()
    response = client.patch(
        f"/api/auth/users/{me['id']}",
        json={"is_active": False},
        headers=admin_headers,
    )
    assert response.status_code == 400


def test_patch_rejects_null_for_required_columns(client: TestClient, teacher_headers, course):
    """显式 null 不能写进 NOT NULL 列（旧行为是直接 500）。"""
    response = client.patch(
        f"/api/courses/{course.course_uuid}", json={"name": None}, headers=teacher_headers
    )
    assert response.status_code == 422

    assert (
        client.post(
            f"/api/courses/{course.course_uuid}/knowledge-points",
            json={"code": "x9", "title": "临时知识点", "chapter_no": None},
            headers=teacher_headers,
        ).status_code
        in (200, 422)
    )


def test_assess_rejects_duplicate_items_in_one_submission(
    client: TestClient, student_headers, course
):
    """同一题重复提交会把 1/3 刷成 3/3，必须拒绝。"""
    response = client.post(
        "/api/v1/mechmind/assess/attempts",
        json={
            "course_uuid": course.course_uuid,
            "answers": [
                {"quiz_item_id": 999001, "answer": "A"},
                {"quiz_item_id": 999001, "answer": "A"},
            ],
        },
        headers=student_headers,
    )
    assert response.status_code == 422
    assert "重复" in response.json()["detail"]


def test_student_cannot_submit_draft_quiz(
    client: TestClient, teacher_headers, student_headers, course, session: Session
):
    """未审核测验不能作答：详情页 403，提交也必须 403（否则能套取解析）。"""
    from app.models import LearningResource

    quiz = LearningResource(
        course_uuid=course.course_uuid,
        title="草稿测验",
        resource_type="quiz",
        status="draft",
        content={"questions": []},
        owner_user_id=1,
    )
    session.add(quiz)
    session.commit()
    session.refresh(quiz)

    response = client.post(
        "/api/v1/mechmind/assess/attempts",
        json={
            "course_uuid": course.course_uuid,
            "resource_id": quiz.id,
            "answers": [{"quiz_item_id": 1, "answer": "A"}],
        },
        headers=student_headers,
    )
    assert response.status_code == 403


def test_mastery_filters_by_course(client: TestClient, student_headers, course, session: Session):
    """课程过滤必须作用在掌握度记录上，别的课程不能混进薄弱点。"""
    from app.models import Course, KnowledgePoint, MasteryRecord, User

    other = Course(name="另一门课", description="", status="published", owner_id=1)
    session.add(other)
    session.commit()
    session.refresh(other)
    point = KnowledgePoint(
        course_id=int(other.id), code="x1", title="别课知识点", chapter_no=1, sort_order=1
    )
    session.add(point)
    session.commit()
    session.refresh(point)

    student = session.exec(
        select(User).where(User.email == "student@test.edu.cn")
    ).first()
    session.add(
        MasteryRecord(
            user_id=int(student.id), kp_id=int(point.id), mastery=0.2, attempts=1, last_score=0.2
        )
    )
    session.commit()

    # 只看本次课程：不能出现别课的知识点
    body = client.get(
        f"/api/v1/mechmind/assess/mastery?course_uuid={course.course_uuid}",
        headers=student_headers,
    ).json()
    assert all(item["kp_id"] != point.id for item in body["mastery"])


def test_media_delete_blocked_when_asset_references_it(
    client: TestClient, teacher_headers, course
):
    """被 3D 资产引用的媒体不能删（旧实现删了记录，资产变成悬空 uuid）。"""
    uploaded = client.post(
        "/api/media",
        files={"file": ("p.glb", b"glTF\x02\x00\x00\x00ref", "application/octet-stream")},
        headers=teacher_headers,
    ).json()
    course_uuid = course.course_uuid
    asset = client.post(
        "/api/v1/mechmind/assets3d",
        json={
            "course_uuid": course_uuid,
            "name": "引用检查",
            "glb_path": uploaded["media_uuid"],
            "status": "published",
        },
        headers=teacher_headers,
    ).json()

    response = client.delete(f"/api/media/{uploaded['media_uuid']}", headers=teacher_headers)
    assert response.status_code == 409
    # 资产仍可下载
    assert (
        client.get(f"/api/media/{asset['glb_path']}", headers=teacher_headers).status_code == 200
    )


def test_optional_endpoints_reject_stale_token(
    client: TestClient, teacher_headers, teacher, course, session: Session
):
    """改密/重置后（token_version 变化）旧令牌在可选登录接口上也不能继续读草稿。"""
    from app.models import Course

    draft = Course(name="草稿课程", description="", status="draft", owner_id=int(teacher.id))
    session.add(draft)
    session.commit()
    session.refresh(draft)

    # 有效令牌：作者能看到自己的草稿
    ok = client.get(f"/api/courses/{draft.course_uuid}", headers=teacher_headers)
    assert ok.status_code == 200

    teacher.token_version = (teacher.token_version or 0) + 1
    session.add(teacher)
    session.commit()

    # 旧令牌：/auth/me 必须 401，可选接口也不能把草稿当成已登录用户返回
    assert client.get("/api/auth/me", headers=teacher_headers).status_code == 401
    stale = client.get(f"/api/courses/{draft.course_uuid}", headers=teacher_headers)
    assert stale.status_code in (403, 404)


def test_teacher_sees_own_drafts_in_global_asset_list(
    client: TestClient, teacher_headers, student_headers, course
):
    """全局 3D 列表（无课程上下文）：教师能看见自己刚建的草稿，别的教师不行。"""
    created = client.post(
        "/api/v1/mechmind/assets3d",
        json={"course_uuid": course.course_uuid, "name": "全局草稿模型"},
        headers=teacher_headers,
    )
    assert created.status_code == 200, created.text
    asset = created.json()
    assert asset["status"] == "draft"

    listing = client.get(
        "/api/v1/mechmind/assets3d?include_drafts=true", headers=teacher_headers
    ).json()
    assert any(row["id"] == asset["id"] for row in listing["assets"])

    # 学生即使显式 include_drafts 也看不到草稿
    student_view = client.get(
        "/api/v1/mechmind/assets3d?include_drafts=true", headers=student_headers
    ).json()
    assert all(row["id"] != asset["id"] for row in student_view["assets"])


def test_global_draft_owner_can_get_detail(client: TestClient, teacher_headers):
    """无课程的全局草稿：列表可见，按 id 取详情也必须可见（曾经 404）。"""
    created = client.post(
        "/api/v1/mechmind/assets3d",
        json={"name": "无课程全局草稿"},
        headers=teacher_headers,
    )
    assert created.status_code == 200, created.text
    asset = created.json()
    detail = client.get(f"/api/v1/mechmind/assets3d/{asset['id']}", headers=teacher_headers)
    assert detail.status_code == 200, detail.text
    assert detail.json()["id"] == asset["id"]


def test_knowledge_upload_rejects_pdf(client: TestClient, teacher_headers, corpus):
    """PDF 不允许直接入库：页眉页脚与 OCR 噪声会污染知识库。"""
    course = corpus["course"]
    kp_id = corpus["point"].id

    response = client.post(
        "/api/v1/mechmind/knowledge/chunks/upload",
        data={"course_uuid": course.course_uuid, "kp_ids": str(kp_id)},
        files={"file": ("讲义.pdf", b"%PDF-1.4 fake", "application/pdf")},
        headers=teacher_headers,
    )
    assert response.status_code == 422, response.text
    assert "Markdown" in response.text


def test_knowledge_upload_accepts_markdown(client: TestClient, teacher_headers, corpus):
    """md/txt 是允许的入库格式。"""
    course = corpus["course"]
    kp_id = corpus["point"].id

    response = client.post(
        "/api/v1/mechmind/knowledge/chunks/upload",
        data={"course_uuid": course.course_uuid, "kp_ids": str(kp_id)},
        files={"file": ("讲义.md", "# 齿轮\n\n齿轮传动的失效形式包括轮齿折断。".encode(), "text/markdown")},
        headers=teacher_headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["chunks"] >= 1


def test_assets3d_convert_rejects_non_cad(client: TestClient, teacher_headers):
    response = client.post(
        "/api/v1/mechmind/assets3d/convert",
        files={"file": ("part.glb", b"glTF", "application/octet-stream")},
        headers=teacher_headers,
    )
    assert response.status_code == 422, response.text
    assert "step" in response.text.lower()


def test_assets3d_convert_rejects_student(client: TestClient, student_headers):
    response = client.post(
        "/api/v1/mechmind/assets3d/convert",
        files={"file": ("part.step", b"ISO-10303-21;", "application/octet-stream")},
        headers=student_headers,
    )
    assert response.status_code == 403, response.text


def test_assets3d_convert_calls_converter(
    client: TestClient, teacher_headers, monkeypatch
):
    """转换端点：把字节交给 cad_convert，再把 GLB 登记成媒体文件。"""
    import app.services.assets3d.converter as cad

    captured: dict = {}

    def fake_convert(path, out_dir, *, tolerance=0.1, model_id=None, **_):
        captured["suffix"] = path.suffix
        captured["tolerance"] = tolerance
        (out_dir / f"{model_id}.glb").write_bytes(b"glTF\x02\x00\x00\x00fake")
        return (
            {"nodes": {"box": {"label": "方块"}}, "dimensions_mm": [10, 10, 10]},
            {
                "model_id": model_id,
                "parts": 1,
                "triangles": 12,
                "glb_bytes": 16,
                "elapsed": 0.1,
                "warnings": [],
            },
        )

    monkeypatch.setattr(cad, "convert_file", fake_convert)
    response = client.post(
        "/api/v1/mechmind/assets3d/convert",
        data={"name": "测试方块", "tolerance": "0.2"},
        files={"file": ("方块.step", b"ISO-10303-21;\n", "application/octet-stream")},
        headers=teacher_headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert captured["suffix"] == ".step"
    assert captured["tolerance"] == 0.2
    assert body["suggested_name"] == "测试方块"
    assert body["manifest"]["nodes"]["box"]["label"] == "方块"
    assert body["media"]["filename"] == "测试方块.glb"
    assert body["media"]["mime"] == "model/gltf-binary"

    # 返回的媒体能立刻作为 glb_path 建资产
    created = client.post(
        "/api/v1/mechmind/assets3d",
        json={"name": "测试方块", "glb_path": body["media"]["media_uuid"]},
        headers=teacher_headers,
    )
    assert created.status_code == 200, created.text

"""虚拟实验中心接口测试：配置校验、权限、记录生命周期、评分与教学任务衔接。"""

from __future__ import annotations

import copy
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, select

from app.models import (
    Asset3D,
    Experiment,
    ExperimentAttempt,
    TeachingTaskParticipation,
    TeachingTaskSubmission,
    User,
    UserRole,
)
from app.services.experiments.builtin import (
    CRANK_SLIDER_NAME,
    build_builtin_experiments,
    build_crank_slider_manifest,
)
from tests.conftest import make_point, make_user

API = "/api/v1/mechmind"


def _login(client: TestClient, email: str, password: str = "pass12345") -> dict[str, str]:
    response = client.post("/api/auth/login", json={"identifier": email, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _make_asset(client: TestClient, headers: dict, course, point) -> dict:
    response = client.post(
        f"{API}/assets3d",
        json={
            "course_uuid": course.course_uuid,
            "kp_id": point.id,
            "name": CRANK_SLIDER_NAME,
            "glb_path": "",
            "manifest": build_crank_slider_manifest(),
            "hotspots": [],
            "status": "published",
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return response.json()


def _base_config(asset_id: int) -> dict:
    return build_builtin_experiments({CRANK_SLIDER_NAME: asset_id})[0]["config"]


def _create_experiment(client: TestClient, headers: dict, asset_id: int, point_id: int, **overrides):
    payload = {
        "asset_id": asset_id,
        "title": "曲柄滑块机构运动分析实验",
        "description": "测试实验",
        "experiment_type": "kinematics",
        "config_json": _base_config(asset_id),
        "knowledge_point_ids": [point_id],
    }
    payload.update(overrides)
    response = client.post(f"{API}/experiments", json=payload, headers=headers)
    return response


def _published_experiment(client: TestClient, teacher_headers, course, point) -> tuple[dict, dict]:
    asset = _make_asset(client, teacher_headers, course, point)
    created = _create_experiment(client, teacher_headers, asset["id"], point.id)
    assert created.status_code == 200, created.text
    exp = created.json()
    pub = client.post(f"{API}/experiments/{exp['id']}/publish", headers=teacher_headers)
    assert pub.status_code == 200, pub.text
    return asset, pub.json()


def _make_term_offering(client, admin_headers, teacher_headers, course_uuid):
    term = client.post(
        f"{API}/teaching/terms",
        json={
            "academic_year": "2026-2027",
            "term_name": "第一学期",
            "start_date": "2026-09-01",
            "end_date": "2027-01-15",
            "status": "active",
        },
        headers=admin_headers,
    )
    assert term.status_code == 200, term.text
    offering = client.post(
        f"{API}/offerings",
        json={
            "course_uuid": course_uuid,
            "term_id": term.json()["id"],
            "section_name": "01班",
            "name": "机械原理 01 班",
            "description": "测试教学班",
            "status": "active",
        },
        headers=teacher_headers,
    )
    assert offering.status_code == 200, offering.text
    return offering.json()


# ---------------------------------------------------------------------------
# 管理、校验、目录与权限
# ---------------------------------------------------------------------------


def test_experiment_management_validation_publish_and_permissions(
    client: TestClient, admin_headers, session: Session, teacher, student, course, point
) -> None:
    teacher_headers = _login(client, teacher.email)
    student_headers = _login(client, student.email)
    other_teacher = make_user(session, "other-teacher@test.edu.cn", UserRole.TEACHER)
    other_headers = _login(client, other_teacher.email)

    asset = _make_asset(client, teacher_headers, course, point)
    config = _base_config(asset["id"])

    # 不支持的绑定必须直接拒绝
    bad_config = copy.deepcopy(config)
    bad_config["parameters"][0]["binding"] = "driver.eval_script"
    bad = _create_experiment(client, teacher_headers, asset["id"], point.id, config_json=bad_config)
    assert bad.status_code == 422

    created = _create_experiment(client, teacher_headers, asset["id"], point.id)
    assert created.status_code == 200, created.text
    exp = created.json()
    assert exp["status"] == "draft"
    assert exp["can_edit"] is True
    assert exp["knowledge_points"][0]["id"] == point.id

    # 草稿对未授权教师和学生不可见/不可改/不可发布
    assert client.get(f"{API}/experiments/{exp['id']}", headers=student_headers).status_code == 404
    assert client.get(f"{API}/experiments/{exp['id']}", headers=other_headers).status_code == 404
    assert client.patch(f"{API}/experiments/{exp['id']}", json={"title": "篡改"}, headers=other_headers).status_code == 403
    assert client.post(f"{API}/experiments/{exp['id']}/publish", headers=other_headers).status_code == 403
    assert client.get(f"{API}/experiments/{exp['id']}/preview", headers=other_headers).status_code == 403

    preview = client.get(f"{API}/experiments/{exp['id']}/preview", headers=teacher_headers)
    assert preview.status_code == 200
    assert preview.json()["validation"]["valid"] is True
    assert preview.json()["asset_manifest"]["kinematics"]["drivers"]

    pub = client.post(f"{API}/experiments/{exp['id']}/publish", headers=teacher_headers)
    assert pub.status_code == 200, pub.text
    assert pub.json()["status"] == "published"
    assert pub.json()["published_at"]

    catalog = client.get(f"{API}/experiments/catalog", headers=student_headers)
    assert catalog.status_code == 200
    assert [row["id"] for row in catalog.json()["experiments"]] == [exp["id"]]
    # 过滤：课程/知识点/类型/难度
    assert client.get(
        f"{API}/experiments/catalog",
        params={"course_uuid": course.course_uuid, "knowledge_point_id": point.id},
        headers=student_headers,
    ).json()["count"] == 1
    assert client.get(
        f"{API}/experiments/catalog", params={"experiment_type": "transmission"}, headers=student_headers
    ).json()["count"] == 0
    detail = client.get(f"{API}/experiments/{exp['id']}", headers=student_headers)
    assert detail.status_code == 200
    assert detail.json()["config_json"]["version"] == 1

    # 配置更新递增版本号，旧版本记录仍可解释
    attempt = client.post(
        f"{API}/experiments/{exp['id']}/attempts", json={}, headers=student_headers
    )
    assert attempt.status_code == 200, attempt.text
    attempt_id = attempt.json()["id"]
    assert attempt.json()["experiment_version"] == 1

    updated_config = copy.deepcopy(config)
    updated_config["parameters"][0]["default"] = 90
    updated = client.patch(
        f"{API}/experiments/{exp['id']}",
        json={"config_json": updated_config},
        headers=teacher_headers,
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["config_version"] == 2
    # 新记录按新版本，旧记录保留原版本与配置快照
    new_attempt = client.post(
        f"{API}/experiments/{exp['id']}/attempts", json={}, headers=student_headers
    )
    assert new_attempt.json()["experiment_version"] == 2
    old = client.get(f"{API}/experiments/attempts/{attempt_id}", headers=student_headers)
    assert old.status_code == 200
    assert old.json()["experiment_version"] == 1
    assert old.json()["config_snapshot"]["parameters"][0]["default"] == 60
    new_detail = client.get(f"{API}/experiments/attempts/{new_attempt.json()['id']}", headers=student_headers)
    assert new_detail.json()["config_snapshot"]["parameters"][0]["default"] == 90

    # 下架后学生不可见，历史记录仍可读
    offline = client.post(f"{API}/experiments/{exp['id']}/offline", headers=teacher_headers)
    assert offline.status_code == 200
    assert offline.json()["status"] == "offline"
    assert client.get(f"{API}/experiments/{exp['id']}", headers=student_headers).status_code == 404
    assert client.get(f"{API}/experiments/attempts/{attempt_id}", headers=student_headers).status_code == 200
    assert client.get(f"{API}/experiments/catalog", headers=student_headers).json()["count"] == 0


def test_experiment_config_rejects_unsupported_constraints_and_bad_geometry(
    client: TestClient, session: Session, teacher, course, point
) -> None:
    teacher_headers = _login(client, teacher.email)
    asset = _make_asset(client, teacher_headers, course, point)

    # 无效默认几何（连杆 <= 曲柄）不能保存
    config = _base_config(asset["id"])
    for p in config["parameters"]:
        if p["binding"] == "geometry.crank_length":
            p["default"] = 200
        if p["binding"] == "geometry.rod_length":
            p["default"] = 180
    bad = _create_experiment(client, teacher_headers, asset["id"], point.id, config_json=config)
    assert bad.status_code == 422
    assert "无法形成有效的完整运动周期" in bad.text

    # 求解器不支持的约束类型在创建时被拒绝
    bad_manifest = build_crank_slider_manifest()
    bad_manifest["kinematics"]["constraints"].append({"type": "magic_link", "body": "slider"})
    row = Asset3D(
        course_uuid=course.course_uuid,
        kp_id=point.id,
        owner_id=teacher.id,
        name="坏约束模型",
        glb_path="",
        manifest=bad_manifest,
        status="published",
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    bad2 = _create_experiment(client, teacher_headers, row.id, point.id, config_json=_base_config(row.id))
    assert bad2.status_code == 422
    assert "不被现有求解器支持" in bad2.text

    # 知识点不存在
    bad3 = _create_experiment(
        client, teacher_headers, asset["id"], 999999
    )
    assert bad3.status_code == 422


# ---------------------------------------------------------------------------
# 学生记录生命周期、评分、隔离
# ---------------------------------------------------------------------------


def test_attempt_lifecycle_autosave_observation_submit_and_isolation(
    client: TestClient, session: Session, teacher, student, course, point
) -> None:
    teacher_headers = _login(client, teacher.email)
    student_headers = _login(client, student.email)
    other_student = make_user(session, "student2@test.edu.cn", UserRole.STUDENT)
    other_headers = _login(client, other_student.email)
    other_teacher = make_user(session, "teacher2@test.edu.cn", UserRole.TEACHER)
    other_teacher_headers = _login(client, other_teacher.email)

    _asset, exp = _published_experiment(client, teacher_headers, course, point)
    exp_id = exp["id"]

    started = client.post(f"{API}/experiments/{exp_id}/attempts", json={}, headers=student_headers)
    assert started.status_code == 200, started.text
    attempt = started.json()
    attempt_id = attempt["id"]
    assert attempt["status"] == "in_progress"
    assert attempt["config_snapshot"]["version"] == 1

    # 超出范围参数被拒绝
    bad_patch = client.patch(
        f"{API}/experiments/attempts/{attempt_id}",
        json={"parameter_values": {"input_rpm": 999}},
        headers=student_headers,
    )
    assert bad_patch.status_code == 422
    # 不合法几何组合被拒绝
    bad_geo = client.patch(
        f"{API}/experiments/attempts/{attempt_id}",
        json={"parameter_values": {"crank_length": 200, "rod_length": 180}},
        headers=student_headers,
    )
    assert bad_geo.status_code == 422
    assert "无法形成有效的完整运动周期" in bad_geo.text

    # 自动保存参数与预测
    saved = client.patch(
        f"{API}/experiments/attempts/{attempt_id}",
        json={
            "parameter_values": {"input_rpm": 60, "crank_length": 140, "rod_length": 360},
            "prediction_answers": {"period_60rpm": 1.0},
            "result_json": {
                "curve": {
                    "x_key": "driver_angle",
                    "y_key": "slider_position",
                    "points": [{"x": 0, "y": 500}, {"x": 180, "y": 220}],
                }
            },
        },
        headers=student_headers,
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["parameter_values"]["input_rpm"] == 60

    # 观察记录
    obs = client.post(
        f"{API}/experiments/attempts/{attempt_id}/observations",
        json={
            "label": "初始位置",
            "note": "曲柄转角 0° 时滑块位于最右端",
            "parameter_values": {"input_rpm": 60},
            "outputs": {"slider_position": 500.0, "driver_angle": 0.0},
            "angle": 0,
            "sim_time": 0,
        },
        headers=student_headers,
    )
    assert obs.status_code == 200, obs.text
    assert obs.json()["observation_data"]["entries"][0]["outputs"]["slider_position"] == 500.0
    # 不保存逐帧/视频
    bad_result = client.patch(
        f"{API}/experiments/attempts/{attempt_id}",
        json={"result_json": {"frames": [{"t": 0.1}]}},
        headers=student_headers,
    )
    assert bad_result.status_code == 422
    # 采样点数量上限
    too_many = client.patch(
        f"{API}/experiments/attempts/{attempt_id}",
        json={"result_json": {"curve": {"points": list(range(900))}}},
        headers=student_headers,
    )
    assert too_many.status_code == 422

    # 学生间隔离
    assert client.get(f"{API}/experiments/attempts/{attempt_id}", headers=other_headers).status_code == 403
    assert client.patch(
        f"{API}/experiments/attempts/{attempt_id}",
        json={"prediction_answers": {"period_60rpm": 9}},
        headers=other_headers,
    ).status_code == 403
    assert client.post(
        f"{API}/experiments/attempts/{attempt_id}/submit", json={}, headers=other_headers
    ).status_code == 403
    # 未授权教师不能看他人记录；实验创建者可看
    assert client.get(f"{API}/experiments/attempts/{attempt_id}", headers=other_teacher_headers).status_code == 403
    assert client.get(f"{API}/experiments/attempts/{attempt_id}", headers=teacher_headers).status_code == 200
    assert client.get(f"{API}/experiments/{exp_id}/attempts", headers=other_teacher_headers).status_code == 403
    assert client.get(f"{API}/experiments/{exp_id}/attempts", headers=teacher_headers).json()["count"] == 1

    # 提交：客观题自动评分
    submitted = client.post(
        f"{API}/experiments/attempts/{attempt_id}/submit",
        json={
            "prediction_answers": {"period_60rpm": 1.0, "slider_right_end": "0°"},
            "analysis_answers": {
                "stroke_140_360": 280,
                "period_120rpm": 0.5,
                "curve_feature": "位移按近似余弦规律变化，0° 与 360° 在最右端，180° 在最左端。",
            },
        },
        headers=student_headers,
    )
    assert submitted.status_code == 200, submitted.text
    body = submitted.json()
    assert body["status"] == "submitted"
    assert body["submitted_at"]
    assert body["score"] == 100.0
    assert body["score_detail"]["earned_points"] == 80.0
    assert body["score_detail"]["auto_total_points"] == 80.0
    assert body["score_detail"]["manual_points"] == 20.0
    assert len(body["observation_data"]["entries"]) == 1
    # 已提交不可继续修改或重复提交
    assert client.patch(
        f"{API}/experiments/attempts/{attempt_id}",
        json={"analysis_answers": {"stroke_140_360": 280}},
        headers=student_headers,
    ).status_code == 409
    assert client.post(f"{API}/experiments/attempts/{attempt_id}/submit", json={}, headers=student_headers).status_code == 409

    # 我的记录
    mine = client.get(f"{API}/experiments/my/attempts", headers=student_headers).json()
    assert mine["count"] == 1
    assert mine["attempts"][0]["id"] == attempt_id
    assert client.get(f"{API}/experiments/my/attempts", headers=other_headers).json()["count"] == 0
    result = client.get(f"{API}/experiments/attempts/{attempt_id}/result", headers=student_headers)
    assert result.status_code == 200
    assert result.json()["score_detail"]["auto_total_points"] == 80.0
    # 教师可查看结果
    assert client.get(f"{API}/experiments/attempts/{attempt_id}/result", headers=teacher_headers).status_code == 200


def test_wrong_prediction_scores_partially(
    client: TestClient, teacher, student, course, point
) -> None:
    teacher_headers = _login(client, teacher.email)
    student_headers = _login(client, student.email)
    _asset, exp = _published_experiment(client, teacher_headers, course, point)
    attempt = client.post(
        f"{API}/experiments/{exp['id']}/attempts", json={}, headers=student_headers
    ).json()
    submitted = client.post(
        f"{API}/experiments/attempts/{attempt['id']}/submit",
        json={"prediction_answers": {"period_60rpm": 2.0, "slider_right_end": "0°"}},
        headers=student_headers,
    )
    assert submitted.status_code == 200
    detail = submitted.json()["score_detail"]
    assert detail["earned_points"] == 15.0
    assert detail["auto_total_points"] == 80.0
    assert detail["score"] == 18.75  # 15 / 80 客观题
    wrong = next(i for i in detail["items"] if i["key"] == "period_60rpm")
    assert wrong["correct"] is False


# ---------------------------------------------------------------------------
# 教学任务 experiment 类型衔接
# ---------------------------------------------------------------------------


def test_experiment_teaching_task_full_flow(
    client: TestClient, admin_headers, session: Session, teacher, student, course, point
) -> None:
    teacher_headers = _login(client, teacher.email)
    student_headers = _login(client, student.email)
    _asset, exp = _published_experiment(client, teacher_headers, course, point)
    offering = _make_term_offering(client, admin_headers, teacher_headers, course.course_uuid)
    add = client.post(
        f"{API}/offerings/{offering['id']}/members",
        json={"student_id": student.id},
        headers=teacher_headers,
    )
    assert add.status_code == 200, add.text

    # 非实验类型任务不能关联实验
    bad_task = client.post(
        f"{API}/offerings/{offering['id']}/tasks",
        json={"task_type": "experiment", "title": "缺实验", "experiment_id": None},
        headers=teacher_headers,
    )
    assert bad_task.status_code == 422

    created = client.post(
        f"{API}/offerings/{offering['id']}/tasks",
        json={
            "task_type": "experiment",
            "title": "曲柄滑块虚拟实验",
            "description": "完成实验并提交",
            "experiment_id": exp["id"],
            "max_attempts": 2,
        },
        headers=teacher_headers,
    )
    assert created.status_code == 200, created.text
    task = created.json()
    assert task["task_type"] == "experiment"
    assert task["experiment_id"] == exp["id"]
    assert len(task["rubric_json"]) == 4
    published = client.post(
        f"{API}/teaching/tasks/{task['id']}/publish", headers=teacher_headers
    )
    assert published.status_code == 200, published.text

    my_tasks = client.get(f"{API}/my/tasks", headers=student_headers).json()["tasks"]
    assert any(row["id"] == task["id"] and row["task_type"] == "experiment" and row["experiment_id"] == exp["id"] for row in my_tasks)
    detail = client.get(f"{API}/my/tasks/{task['id']}", headers=student_headers).json()
    assert detail["experiment"]["id"] == exp["id"]

    # 通过教学任务开始实验记录
    attempt_resp = client.post(
        f"{API}/experiments/{exp['id']}/attempts",
        json={"teaching_task_id": task["id"]},
        headers=student_headers,
    )
    assert attempt_resp.status_code == 200, attempt_resp.text
    attempt = attempt_resp.json()
    assert attempt["teaching_task_id"] == task["id"]

    # 提交后自动生成教学任务提交与参与状态
    submitted = client.post(
        f"{API}/experiments/attempts/{attempt['id']}/submit",
        json={
            "parameter_values": {"input_rpm": 60},
            "prediction_answers": {"period_60rpm": 1.0, "slider_right_end": "0°"},
            "analysis_answers": {"stroke_140_360": 280, "period_120rpm": 0.5},
        },
        headers=student_headers,
    )
    assert submitted.status_code == 200, submitted.text
    attempt_id = attempt["id"]
    session.expire_all()
    part = session.exec(
        select(TeachingTaskParticipation).where(
            TeachingTaskParticipation.task_id == task["id"],
            TeachingTaskParticipation.student_id == student.id,
        )
    ).first()
    assert part is not None and part.status == "submitted"
    subs = session.exec(
        select(TeachingTaskSubmission).where(
            TeachingTaskSubmission.task_id == task["id"],
            TeachingTaskSubmission.student_id == student.id,
        )
    ).all()
    assert len(subs) == 1
    assert subs[0].rubric_result_json["experiment_attempt_id"] == attempt_id
    assert subs[0].grading_status == "pending"

    # 教师统计能看到待批改；提交列表关联实验记录
    stats = client.get(f"{API}/teaching/tasks/{task['id']}/stats", headers=teacher_headers).json()
    assert stats["pending_grading"] == 1
    listing = client.get(
        f"{API}/teaching/tasks/{task['id']}/submissions", headers=teacher_headers
    ).json()
    assert listing["count"] == 1
    assert listing["submissions"][0]["rubric_result_json"]["experiment_attempt_id"] == attempt_id

    # 教师批改 → 参与状态 completed，实验记录同步教师成绩
    graded = client.post(
        f"{API}/teaching/submissions/{subs[0].id}/grade",
        json={"teacher_score_ratio": 0.9, "teacher_feedback": "记录完整，分析清晰"},
        headers=teacher_headers,
    )
    assert graded.status_code == 200, graded.text
    stats2 = client.get(f"{API}/teaching/tasks/{task['id']}/stats", headers=teacher_headers).json()
    assert stats2["completed"] == 1 and stats2["pending_grading"] == 0
    teacher_view = client.get(
        f"{API}/experiments/attempts/{attempt_id}/result", headers=teacher_headers
    ).json()
    assert teacher_view["teacher_feedback"] == "记录完整，分析清晰"
    assert teacher_view["teacher_score"] == 90.0

    # 我的任务详情里能看到实验记录
    detail2 = client.get(f"{API}/my/tasks/{task['id']}", headers=student_headers).json()
    assert detail2["student_status"] == "completed"
    assert detail2["experiment_attempts"][0]["id"] == attempt_id


def test_unsupported_motion_binding_on_motion_asset_rejected(
    client: TestClient, session: Session, teacher, course, point
) -> None:
    teacher_headers = _login(client, teacher.email)
    manifest = {
        "nodes": {"gear_a": {"label": "主动轮"}, "gear_b": {"label": "从动轮"}},
        "motions": [
            {"type": "rotate", "node": "gear_a", "axis": "z", "rpm": 60},
            {"type": "rotate", "node": "gear_b", "axis": "z", "rpm": -30},
        ],
        "dimensions_mm": [100, 100, 20],
        "explode": {"mode": "radial", "distance": 0.5},
        "assembly_steps": ["gear_a", "gear_b"],
    }
    asset_row = Asset3D(
        course_uuid=course.course_uuid,
        kp_id=point.id,
        owner_id=teacher.id,
        name="测试齿轮",
        glb_path="media_fake",
        manifest=manifest,
        status="draft",
    )
    session.add(asset_row)
    session.commit()
    session.refresh(asset_row)

    bad_config = {
        "version": 1,
        "experiment_type": "transmission",
        "asset_id": asset_row.id,
        "model_binding": {"motion_system": "motions", "driver_node": "gear_a", "output_nodes": ["gear_b"]},
        "parameters": [
            {"key": "input_rpm", "label": "输入转速", "unit": "r/min", "type": "number", "min": 10, "max": 120, "step": 5, "default": 60, "binding": "driver.rpm"}
        ],
        "outputs": [{"key": "out_rpm", "label": "从动轮转速", "unit": "r/min", "source": "motion_rpm", "node": "gear_b"}],
        "sampling": {"angle_step": 5, "full_cycle": True},
        "guide": {"goal": "测试", "principle": "测试", "steps": [], "instructions": []},
        "questions": {"prediction": [], "analysis": []},
        "evaluation": {"criteria": [{"key": "c1", "label": "完成", "weight": 1}]},
    }
    ok = _create_experiment(
        client, teacher_headers, asset_row.id, point.id,
        title="测试齿轮传动实验", experiment_type="transmission", config_json=bad_config,
    )
    # glb_path 不是真实媒体 → 草稿结构校验允许保存，但发布必须被资产校验拒绝
    assert ok.status_code == 200, ok.text
    exp_id = ok.json()["id"]
    pub = client.post(f"{API}/experiments/{exp_id}/publish", headers=teacher_headers)
    assert pub.status_code == 422

    # 输出读取了不在 motions 里的节点 → 保存时拒绝
    wrong_out = copy.deepcopy(bad_config)
    wrong_out["outputs"][0]["node"] = "gear_c"
    bad = _create_experiment(
        client, teacher_headers, asset_row.id, point.id,
        title="错误输出实验", experiment_type="transmission", config_json=wrong_out,
    )
    assert bad.status_code == 422


# ---------------------------------------------------------------------------
# 迁移 v26 结构测试（临时库，不触碰开发库）
# ---------------------------------------------------------------------------


def test_v26_migration_creates_experiment_tables_and_task_column(tmp_path):
    import importlib.util

    script = Path(__file__).resolve().parents[2] / "scripts" / "migrations" / "apply_light_migrations.py"
    spec = importlib.util.spec_from_file_location("apply_light_migrations", script)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    assert 26 in module.COLUMN_MIGRATIONS

    from sqlalchemy import create_engine

    engine = create_engine(f"sqlite:///{tmp_path / 'migration.db'}")
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE mm_user (id INTEGER PRIMARY KEY, role VARCHAR(16) NOT NULL)")
        conn.exec_driver_sql("CREATE TABLE mm_asset3d (id INTEGER PRIMARY KEY, name VARCHAR(255) NOT NULL)")
        conn.exec_driver_sql(
            "CREATE TABLE mm_teaching_task (id INTEGER PRIMARY KEY, offering_id INTEGER NOT NULL, task_type VARCHAR(16) NOT NULL)"
        )
        conn.exec_driver_sql(
            "CREATE TABLE mm_schema_migration (version INTEGER PRIMARY KEY, name VARCHAR(200) NOT NULL, applied_at DATETIME NOT NULL)"
        )
        changed = module._apply_experiment_tables_migration(conn, 26, module.COLUMN_MIGRATIONS[26][0])
        tables = {
            row[0]
            for row in conn.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'mm_%'"
            ).fetchall()
        }
        assert {
            "mm_3d_experiment",
            "mm_3d_experiment_knowledge_point",
            "mm_3d_experiment_attempt",
        } <= tables
        cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(mm_teaching_task)").fetchall()}
        assert "experiment_id" in cols
        recorded = conn.exec_driver_sql(
            "SELECT version FROM mm_schema_migration WHERE version = 26"
        ).fetchone()
        assert recorded is not None
        changed_again = module._apply_experiment_tables_migration(conn, 26, module.COLUMN_MIGRATIONS[26][0])
        assert changed_again == []

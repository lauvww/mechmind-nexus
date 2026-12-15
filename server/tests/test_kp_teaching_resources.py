"""知识点 ↔ 三维教学资源关联（多对多）验收测试。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlmodel import Session, select

from app.models import (
    Asset3D,
    Course,
    KnowledgePoint,
    KnowledgePointAsset3D,
    MediaFile,
    User,
)

PREFIX = "/api/v1/mechmind"
MANIFEST_A = {
    "nodes": {
        "base": {"label": "机架"},
        "gear_a": {"label": "主动齿轮"},
        "gear_b": {"label": "从动齿轮"},
    },
    "motions": [{"type": "rotate", "node": "gear_a", "rpm": 10}],
    "explode": {"mode": "radial", "distance": 0.5},
    "assembly_steps": ["base", "gear_b", "gear_a"],
}
MANIFEST_MINIMAL = {"nodes": {"frame": {"label": "机架"}, "slider": {"label": "滑块"}}, "motions": [], "explode": {}, "assembly_steps": []}


def _asset(client: TestClient, headers: dict, *, name: str, manifest: dict, status: str = "published", course_uuid: str | None = None) -> dict:
    payload = {
        "name": name,
        "manifest": manifest,
        "status": status,
        "glb_path": "",
    }
    if course_uuid:
        payload["course_uuid"] = course_uuid
    response = client.post(f"{PREFIX}/assets3d", json=payload, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _add_link(client: TestClient, headers: dict, kp_id: int, asset_id: int, **extra) -> dict:
    response = client.post(
        f"{PREFIX}/knowledge-points/{kp_id}/teaching-resources",
        json={"asset_id": asset_id, **extra},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_link_crud_roles_focus_nodes_and_delete_keeps_asset(
    client: TestClient, teacher_headers, course, point, second_point
):
    a1 = _asset(client, teacher_headers, name="齿轮机构", manifest=MANIFEST_A, course_uuid=course.course_uuid)
    a2 = _asset(client, teacher_headers, name="滑块机构", manifest=MANIFEST_MINIMAL, course_uuid=course.course_uuid)

    link1 = _add_link(
        client,
        teacher_headers,
        int(point.id),
        a1["id"],
        display_role="primary",
        focus_nodes=["gear_a", "gear_b"],
        node_notes={"gear_a": "主动轮带动从动轮", "gear_b": "从动轮改变转向"},
        learning_note="观察两齿轮啮合关系",
        display_order=20,
    )
    assert link1["display_role"] == "primary"
    assert link1["focus_nodes"] == ["gear_a", "gear_b"]
    assert link1["node_notes"]["gear_a"]
    assert link1["asset"]["id"] == a1["id"]
    assert link1["capabilities"] == {"structure": True, "explode": True, "assembly": True, "motion": True}
    assert link1["node_labels"]["gear_a"] == "主动齿轮"

    # 同一模型可再关联同一课程的另一个知识点，且配置互相独立
    link_other = _add_link(
        client,
        teacher_headers,
        int(second_point.id),
        a1["id"],
        display_role="supplementary",
        focus_nodes=["base"],
        node_notes={"base": "固定支承"},
        learning_note="另一个知识点的说明",
    )
    assert link_other["focus_nodes"] == ["base"]
    assert link_other["learning_note"] != link1["learning_note"]

    # 一个知识点多个模型；再设 primary 会把旧的 primary 降级，始终最多一个
    link2 = _add_link(client, teacher_headers, int(point.id), a2["id"], display_role="primary")
    listing = client.get(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-resources", headers=teacher_headers
    ).json()
    assert listing["count"] == 2
    assert [row["asset"]["id"] for row in listing["resources"]][0] == a2["id"]
    roles = [row["display_role"] for row in listing["resources"]]
    assert roles.count("primary") == 1
    assert listing["experiments"] == []

    # 显式设置 primary
    primary = client.post(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-resources/{link1['id']}/primary",
        headers=teacher_headers,
    ).json()
    assert primary["display_role"] == "primary"
    listing = client.get(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-resources", headers=teacher_headers
    ).json()
    assert sum(1 for row in listing["resources"] if row["display_role"] == "primary") == 1
    assert listing["resources"][0]["id"] == link1["id"]

    # 单独设置 focus_nodes / node_notes
    updated_focus = client.put(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-resources/{link1['id']}/focus-nodes",
        json={"focus_nodes": ["base", "gear_a"]},
        headers=teacher_headers,
    ).json()
    assert updated_focus["focus_nodes"] == ["base", "gear_a"]
    updated_notes = client.put(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-resources/{link1['id']}/node-notes",
        json={"node_notes": {"base": "固定机架说明"}},
        headers=teacher_headers,
    ).json()
    assert updated_notes["node_notes"] == {"base": "固定机架说明"}

    # 排序
    reordered = client.post(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-resources/reorder",
        json={"link_ids": [link2["id"], link1["id"]]},
        headers=teacher_headers,
    )
    assert reordered.status_code == 200, reordered.text
    orders = {row["id"]: row["display_order"] for row in reordered.json()["resources"]}
    assert orders[link1["id"]] == 2 and orders[link2["id"]] == 1

    # 删除关联不删除资产
    deleted = client.delete(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-resources/{link2['id']}",
        headers=teacher_headers,
    )
    assert deleted.status_code == 200
    assert deleted.json()["asset_deleted"] is False
    assert client.get(f"{PREFIX}/assets3d/{a2['id']}", headers=teacher_headers).status_code == 200
    assert client.get(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-resources", headers=teacher_headers
    ).json()["count"] == 1


def test_duplicate_link_and_invalid_focus_nodes_rejected(
    client: TestClient, teacher_headers, course, point
):
    asset = _asset(client, teacher_headers, name="重复校验模型", manifest=MANIFEST_A, course_uuid=course.course_uuid)
    _add_link(client, teacher_headers, int(point.id), asset["id"])

    duplicate = client.post(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-resources",
        json={"asset_id": asset["id"]},
        headers=teacher_headers,
    )
    assert duplicate.status_code == 409

    bad_focus = client.post(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-resources",
        json={"asset_id": asset["id"], "focus_nodes": ["not_a_node"]},
        headers=teacher_headers,
    )
    assert bad_focus.status_code in (409, 422)

    other = _asset(client, teacher_headers, name="节点校验模型", manifest=MANIFEST_A, course_uuid=course.course_uuid)
    bad = client.post(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-resources",
        json={"asset_id": other["id"], "focus_nodes": ["gear_a", "ghost_node"]},
        headers=teacher_headers,
    )
    assert bad.status_code == 422
    assert "ghost_node" in bad.text

    bad_notes = client.post(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-resources",
        json={"asset_id": other["id"], "node_notes": {"ghost_node": "不存在"}},
        headers=teacher_headers,
    )
    assert bad_notes.status_code == 422

    created = _add_link(client, teacher_headers, int(point.id), other["id"], focus_nodes=["gear_a"])
    # 数组索引/非实际节点同样拒绝
    invalid = client.patch(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-resources/{created['id']}",
        json={"focus_nodes": ["0"]},
        headers=teacher_headers,
    )
    assert invalid.status_code == 422


def test_cross_course_reuse_without_duplicating_asset_or_config(
    client: TestClient, teacher_headers, student_headers, teacher, course, point
):
    other_course = client.post(
        f"{PREFIX}/courses",
        json={"name": "机械设计复用课", "category": "机械基础与设计", "status": "published"},
        headers=teacher_headers,
    )
    assert other_course.status_code == 200, other_course.text
    course_b = other_course.json()
    point_b_resp = client.post(
        f"{PREFIX}/courses/{course_b['course_uuid']}/knowledge-points",
        json={"code": "b1", "title": "第1章 齿轮传动", "chapter_no": 1, "status": "published"},
        headers=teacher_headers,
    )
    assert point_b_resp.status_code == 200, point_b_resp.text
    point_b = point_b_resp.json()

    asset = _asset(client, teacher_headers, name="跨课程齿轮", manifest=MANIFEST_A, course_uuid=course.course_uuid)
    link_a = _add_link(
        client,
        teacher_headers,
        int(point.id),
        asset["id"],
        display_role="primary",
        focus_nodes=["gear_a"],
        node_notes={"gear_a": "机械原理：传动比"},
        learning_note="原理课说明",
    )
    link_b = _add_link(
        client,
        teacher_headers,
        int(point_b["id"]),
        asset["id"],
        display_role="primary",
        focus_nodes=["gear_b"],
        node_notes={"gear_b": "机械设计：强度校核"},
        learning_note="设计课说明",
    )
    assert link_b["asset_id"] == link_a["asset_id"] == asset["id"]
    assert link_b["focus_nodes"] == ["gear_b"] and link_a["focus_nodes"] == ["gear_a"]
    from app.db import engine

    with Session(engine) as session:
        assets = session.exec(select(Asset3D).where(Asset3D.name == "跨课程齿轮")).all()
        assert len(assets) == 1

    # 学生两端都看到同一个资产，各自说明独立
    res_a = client.get(f"{PREFIX}/knowledge-points/{point.id}/teaching-resources", headers=student_headers).json()
    res_b = client.get(f"{PREFIX}/knowledge-points/{point_b['id']}/teaching-resources", headers=student_headers).json()
    assert res_a["resources"][0]["asset"]["id"] == asset["id"]
    assert res_b["resources"][0]["asset"]["id"] == asset["id"]
    assert res_a["resources"][0]["learning_note"] == "原理课说明"
    assert res_b["resources"][0]["learning_note"] == "设计课说明"

    # 资产管理页可查看关联到两门课程/两个知识点
    links = client.get(f"{PREFIX}/assets3d/{asset['id']}/teaching-links", headers=teacher_headers).json()
    assert links["course_count"] == 2
    assert links["knowledge_point_count"] == 2
    assert links["count"] == 2
    assert {row["display_role"] for row in links["links"]} == {"primary"}
    assert all(row["can_manage"] for row in links["links"])


def test_permissions_student_published_only_and_teacher_ownership_rules(
    client: TestClient, session: Session, teacher_headers, student_headers, course, point, teacher
):
    from app.core.security import hash_password
    from app.models import UserRole

    other_teacher = User(
        email="other_teacher_res@test.edu.cn",
        username="other_teacher_res",
        password_hash=hash_password("pass12345"),
        role=UserRole.TEACHER,
    )
    session.add(other_teacher)
    session.commit()
    session.refresh(other_teacher)
    login = client.post("/api/auth/login", json={"identifier": other_teacher.email, "password": "pass12345"})
    other_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    published = _asset(client, teacher_headers, name="已发布模型", manifest=MANIFEST_A, status="published", course_uuid=course.course_uuid)
    draft = _asset(client, teacher_headers, name="草稿模型", manifest=MANIFEST_MINIMAL, status="draft", course_uuid=course.course_uuid)
    _add_link(client, teacher_headers, int(point.id), published["id"], display_role="primary", focus_nodes=["gear_a"])
    draft_link = _add_link(client, teacher_headers, int(point.id), draft["id"])

    # 学生：只返回已发布；不能写管理接口
    student_view = client.get(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-resources?include_drafts=true",
        headers=student_headers,
    ).json()
    assert student_view["count"] == 1
    assert student_view["resources"][0]["asset"]["id"] == published["id"]
    assert student_view["can_manage"] is False
    for method, url, body in [
        ("post", f"{PREFIX}/knowledge-points/{point.id}/teaching-resources", {"asset_id": draft["id"]}),
        ("patch", f"{PREFIX}/knowledge-points/{point.id}/teaching-resources/{draft_link['id']}", {"display_role": "reference"}),
        ("delete", f"{PREFIX}/knowledge-points/{point.id}/teaching-resources/{draft_link['id']}", None),
        ("post", f"{PREFIX}/knowledge-points/{point.id}/teaching-resources/{draft_link['id']}/primary", None),
        ("post", f"{PREFIX}/knowledge-points/{point.id}/teaching-resources/reorder", {"link_ids": [draft_link["id"], student_view["resources"][0]["id"]]}),
    ]:
        resp = getattr(client, method)(url, headers=student_headers, **({"json": body} if body is not None else {}))
        assert resp.status_code == 403, (method, url, resp.text)

    # 其他教师不能维护该课程知识点关联
    deny = client.post(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-resources",
        json={"asset_id": published["id"]},
        headers=other_headers,
    )
    assert deny.status_code == 403

    # 课程负责人带 include_drafts 可见草稿（管理页）
    owner_view = client.get(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-resources?include_drafts=true",
        headers=teacher_headers,
    ).json()
    assert owner_view["count"] == 2
    assert owner_view["can_manage"] is True

    # 关联不赋予资产编辑权：管理员/其他教师不能因关联修改他人模型
    deny_edit = client.patch(
        f"{PREFIX}/assets3d/{published['id']}",
        json={"name": "被篡改"},
        headers=other_headers,
    )
    assert deny_edit.status_code in (403, 404)
    status = client.get(f"{PREFIX}/assets3d/{published['id']}", headers=teacher_headers).json()["name"]
    assert status == "已发布模型"


def test_manifest_update_prunes_invalid_refs_and_asset_delete_cascades(
    client: TestClient, session: Session, teacher_headers, course, point, second_point
):
    asset = _asset(client, teacher_headers, name="待改节点模型", manifest=MANIFEST_A, course_uuid=course.course_uuid)
    link1 = _add_link(
        client, teacher_headers, int(point.id), asset["id"],
        focus_nodes=["gear_a", "gear_b"], node_notes={"gear_a": "A 说明", "gear_b": "B 说明"},
    )
    link2 = _add_link(
        client, teacher_headers, int(second_point.id), asset["id"],
        focus_nodes=["gear_b", "base"], node_notes={"gear_b": "第二处说明"},
    )
    new_manifest = {"nodes": {"base": {"label": "机架"}, "gear_a": {"label": "主动齿轮"}}, "motions": [], "explode": {}}
    patched = client.patch(
        f"{PREFIX}/assets3d/{asset['id']}",
        json={"manifest": new_manifest},
        headers=teacher_headers,
    )
    assert patched.status_code == 200, patched.text
    warnings = patched.json().get("teaching_warnings") or []
    assert any(row["link_id"] == link1["id"] and row["removed_focus_nodes"] == ["gear_b"] for row in warnings)
    assert any(row["link_id"] == link2["id"] and row["removed_focus_nodes"] == ["gear_b"] for row in warnings)

    res1 = client.get(f"{PREFIX}/knowledge-points/{point.id}/teaching-resources", headers=teacher_headers).json()["resources"][0]
    assert res1["focus_nodes"] == ["gear_a"]
    assert res1["node_notes"] == {"gear_a": "A 说明"}
    res2 = client.get(f"{PREFIX}/knowledge-points/{second_point.id}/teaching-resources", headers=teacher_headers).json()["resources"][0]
    assert res2["focus_nodes"] == ["base"]
    assert res2["node_notes"] == {}

    # 删除资产：关联随之清理，不留下孤儿
    deleted = client.delete(f"{PREFIX}/assets3d/{asset['id']}", headers=teacher_headers)
    assert deleted.status_code == 200
    assert deleted.json()["teaching_links_deleted"] == 2
    from app.db import engine

    with Session(engine) as s:
        assert s.exec(select(KnowledgePointAsset3D).where(KnowledgePointAsset3D.asset_id == asset["id"])).all() == []


def test_capabilities_follow_real_manifest_and_experiment_interface_reserved(
    client: TestClient, teacher_headers, student_headers, course, point
):
    plain = _asset(client, teacher_headers, name="无可视能力模型", manifest={"nodes": {}}, course_uuid=course.course_uuid)
    minimal = _asset(client, teacher_headers, name="极简模型", manifest=MANIFEST_MINIMAL, course_uuid=course.course_uuid)
    full = _asset(client, teacher_headers, name="完整模型", manifest=MANIFEST_A, course_uuid=course.course_uuid)
    _add_link(client, teacher_headers, int(point.id), plain["id"])
    _add_link(client, teacher_headers, int(point.id), minimal["id"])
    _add_link(client, teacher_headers, int(point.id), full["id"])

    listing = client.get(f"{PREFIX}/knowledge-points/{point.id}/teaching-resources", headers=student_headers).json()
    by_id = {row["asset"]["id"]: row for row in listing["resources"]}
    assert by_id[plain["id"]]["capabilities"] == {"structure": False, "explode": False, "assembly": False, "motion": False}
    assert by_id[minimal["id"]]["capabilities"] == {"structure": True, "explode": False, "assembly": False, "motion": False}
    assert by_id[full["id"]]["capabilities"] == {"structure": True, "explode": True, "assembly": True, "motion": True}
    assert listing["experiments"] == []

    exp = client.get(f"{PREFIX}/knowledge-points/{point.id}/teaching-experiments", headers=student_headers).json()
    assert exp["available"] is True and exp["reserved"] is False
    assert exp["count"] == 0 and exp["experiments"] == []
    post_exp = client.post(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-experiments",
        headers=teacher_headers,
        json={"experiment_id": 99999},
    )
    assert post_exp.status_code == 404


def test_list_endpoint_batches_manifest_queries(
    client: TestClient, teacher_headers, course, point
):
    """多个关联模型一次列表返回，不逐模型请求 Manifest / 不产生 N+1 查询。"""
    created = []
    for index in range(6):
        asset = _asset(
            client,
            teacher_headers,
            name=f"批量模型 {index}",
            manifest={"nodes": {f"n{index}": {"label": f"零件{index}"}}, "motions": []},
            course_uuid=course.course_uuid,
        )
        created.append(asset)
        _add_link(client, teacher_headers, int(point.id), asset["id"], focus_nodes=[f"n{index}"])

    from app.db import engine

    selects = []

    def _before(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001
        if statement.lstrip().lower().startswith("select"):
            selects.append(statement)

    event.listen(engine, "before_cursor_execute", _before)
    try:
        response = client.get(
            f"{PREFIX}/knowledge-points/{point.id}/teaching-resources",
            headers=teacher_headers,
        )
    finally:
        event.remove(engine, "before_cursor_execute", _before)
    assert response.status_code == 200
    rows = response.json()["resources"]
    assert len(rows) == 6
    assert all(row["asset"]["manifest"]["nodes"] for row in rows)
    assert len(selects) <= 8, selects


def test_legacy_asset_kp_id_maps_to_link_table(client: TestClient, teacher_headers, course, point):
    """旧 kp_id 创建/修改参数兼容，但真实关系落在多对多表。"""
    created = client.post(
        f"{PREFIX}/assets3d",
        json={
            "course_uuid": course.course_uuid,
            "kp_id": int(point.id),
            "name": "旧接口模型",
            "manifest": MANIFEST_A,
            "status": "published",
        },
        headers=teacher_headers,
    )
    assert created.status_code == 200, created.text
    asset = created.json()
    assert asset["kp_id"] == int(point.id)
    listing = client.get(f"{PREFIX}/knowledge-points/{point.id}/teaching-resources", headers=teacher_headers).json()
    assert [row["asset_id"] for row in listing["resources"]] == [asset["id"]]
    assert listing["resources"][0]["display_role"] == "primary"

    cleared = client.patch(
        f"{PREFIX}/assets3d/{asset['id']}", json={"kp_id": None}, headers=teacher_headers
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["kp_id"] is None
    assert client.get(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-resources", headers=teacher_headers
    ).json()["count"] == 0


def test_kp_experiment_association_uses_existing_experiment_links(
    client: TestClient, teacher_headers, student_headers, course, point
):
    """知识点关联实验复用 mm_3d_experiment_knowledge_point 单一来源；学生只看已发布。"""
    from app.db import engine
    from app.models import Experiment, ExperimentKnowledgePoint

    asset = _asset(client, teacher_headers, name="实验模型", manifest=MANIFEST_A, course_uuid=course.course_uuid)
    with Session(engine) as s:
        exp = Experiment(
            asset_id=asset["id"],
            title="齿轮运动实验",
            description="真实实验说明",
            experiment_type="kinematics",
            config_json={"difficulty": "basic", "guide": {"goal": "观察齿轮运动"}},
            config_version=1,
            status="published",
        )
        s.add(exp)
        s.commit()
        s.refresh(exp)
        exp_id = int(exp.id or 0)
        s.add(
            ExperimentKnowledgePoint(
                experiment_id=exp_id,
                knowledge_point_id=int(point.id),
                display_order=10,
                learning_note="先预测转向",
            )
        )
        s.commit()

    listing = client.get(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-resources", headers=student_headers
    ).json()
    assert [row["name"] for row in listing["experiments"]] == ["齿轮运动实验"]
    item = listing["experiments"][0]
    assert item["id"] == exp_id and item["learning_note"] == "先预测转向"
    assert item["experiment_type"] == "kinematics" and item["goal"] == "观察齿轮运动"

    # 学生不能写关联；重复关联拒绝；教师可更新说明与解除关联
    denied = client.post(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-experiments",
        headers=student_headers,
        json={"experiment_id": exp_id},
    )
    assert denied.status_code in (401, 403)
    dup = client.post(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-experiments",
        headers=teacher_headers,
        json={"experiment_id": exp_id},
    )
    assert dup.status_code == 409
    patched = client.patch(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-experiments/{exp_id}",
        headers=teacher_headers,
        json={"learning_note": "更新说明", "display_order": 20},
    )
    assert patched.status_code == 200 and patched.json()["learning_note"] == "更新说明"
    removed = client.delete(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-experiments/{exp_id}",
        headers=teacher_headers,
    )
    assert removed.status_code == 200
    after = client.get(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-experiments", headers=student_headers
    ).json()
    assert after["count"] == 0 and after["experiments"] == []


def test_migration_v26_backfills_legacy_single_kp_id(tmp_path: Path):
    """v26 迁移：旧单归属 kp_id 回填新表、不重复、保留资产/分类/状态。"""
    script = Path(__file__).resolve().parents[2] / "scripts" / "migrations" / "apply_light_migrations.py"
    spec = importlib.util.spec_from_file_location("apply_light_migrations_res_test", script)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    db = tmp_path / "legacy_v26.db"
    eng = create_engine(f"sqlite:///{db}")
    with eng.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE mm_user (id INTEGER PRIMARY KEY, role VARCHAR(16) NOT NULL DEFAULT 'teacher')"
        )
        conn.exec_driver_sql(
            "CREATE TABLE mm_course (id INTEGER PRIMARY KEY, course_uuid VARCHAR(64), name VARCHAR(255))"
        )
        conn.exec_driver_sql(
            "CREATE TABLE mm_knowledge_point (id INTEGER PRIMARY KEY, course_id INTEGER, code VARCHAR(64), title VARCHAR(255))"
        )
        conn.exec_driver_sql(
            "CREATE TABLE mm_asset3d (id INTEGER PRIMARY KEY, course_uuid VARCHAR(64), kp_id INTEGER, "
            "category_id INTEGER, owner_id INTEGER, name VARCHAR(255), glb_path VARCHAR(1000), "
            "manifest JSON NOT NULL DEFAULT '{}', hotspots JSON NOT NULL DEFAULT '[]', "
            "status VARCHAR(16) NOT NULL DEFAULT 'draft', created_at DATETIME, updated_at DATETIME, "
            "FOREIGN KEY(kp_id) REFERENCES mm_knowledge_point (id) ON DELETE SET NULL)"
        )
        module._ensure_version_table(conn)
        conn.exec_driver_sql("INSERT INTO mm_user(id, role) VALUES (1,'teacher')")
        conn.exec_driver_sql("INSERT INTO mm_course(id, course_uuid, name) VALUES (1,'c1','课程一')")
        conn.exec_driver_sql("INSERT INTO mm_knowledge_point(id, course_id, code, title) VALUES (10,1,'k1','知识点一')")
        conn.exec_driver_sql("INSERT INTO mm_knowledge_point(id, course_id, code, title) VALUES (11,1,'k2','知识点二')")
        conn.exec_driver_sql(
            "INSERT INTO mm_asset3d(id, course_uuid, kp_id, category_id, owner_id, name, status) "
            "VALUES (1,'c1',10,3,1,'资产一','published')"
        )
        conn.exec_driver_sql(
            "INSERT INTO mm_asset3d(id, course_uuid, kp_id, category_id, owner_id, name, status) "
            "VALUES (2,'c1',10,3,1,'资产二','published')"
        )
        conn.exec_driver_sql(
            "INSERT INTO mm_asset3d(id, course_uuid, kp_id, category_id, owner_id, name, status) "
            "VALUES (3,'c1',NULL,4,1,'未关联资产','draft')"
        )
        changed = module._apply_teaching_resources_migration(conn, 26, "测试迁移")
        assert any("回填关联 2 条" in item for item in changed)
        rows = conn.exec_driver_sql(
            "SELECT knowledge_point_id, asset_id, display_role, display_order, created_by "
            "FROM mm_knowledge_point_asset3d ORDER BY asset_id"
        ).fetchall()
        assert rows == [(10, 1, "primary", 10, 1), (10, 2, "supplementary", 20, 1)]
        # 旧列值清空，资产分类/所有者/状态保留
        assets = conn.exec_driver_sql(
            "SELECT id, kp_id, category_id, owner_id, status FROM mm_asset3d ORDER BY id"
        ).fetchall()
        assert assets == [
            (1, None, 3, 1, "published"),
            (2, None, 3, 1, "published"),
            (3, None, 4, 1, "draft"),
        ]
        # 新表唯一约束与 primary 部分唯一索引生效
        with pytest.raises(Exception):
            conn.exec_driver_sql(
                "INSERT INTO mm_knowledge_point_asset3d(knowledge_point_id, asset_id, display_role, "
                "focus_nodes, node_notes, learning_note, display_order, created_at, updated_at) "
                "VALUES (10,1,'supplementary','[]','{}','',30,'2026-01-01','2026-01-01')"
            )
        # 不创建实验表
        assert conn.exec_driver_sql(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='mm_knowledge_point_experiment'"
        ).fetchone() is None
    eng.dispose()


def test_asset_list_kp_filter_uses_link_table_and_draft_kp_hidden_from_student(
    client: TestClient, session: Session, teacher_headers, student_headers, course, point
):
    asset = _asset(client, teacher_headers, name="按知识点筛选模型", manifest=MANIFEST_A, course_uuid=course.course_uuid)
    _add_link(client, teacher_headers, int(point.id), asset["id"])
    listed = client.get(
        f"{PREFIX}/assets3d?kp_id={point.id}", headers=student_headers
    )
    assert listed.status_code == 200, listed.text
    assert any(row["id"] == asset["id"] for row in listed.json()["assets"])
    assert listed.json()["assets"][0]["kp_id"] == int(point.id)

    # 草稿章节：学生看不到章节教学资源，编辑者仍可管理
    point.status = "draft"
    session.add(point)
    session.commit()
    assert client.get(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-resources", headers=student_headers
    ).status_code == 404
    owner = client.get(
        f"{PREFIX}/knowledge-points/{point.id}/teaching-resources", headers=teacher_headers
    )
    assert owner.status_code == 200 and owner.json()["count"] == 1

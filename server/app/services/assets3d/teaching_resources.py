"""知识点 ↔ 三维教学资源：业务逻辑唯一实现。

- 关系表 ``mm_knowledge_point_asset3d`` 是知识点使用模型的唯一来源；
- Manifest 只负责 nodes/groups/motions/explode/assembly_steps/primitive/
  kinematics/dimensions_mm，教学说明与重点观察零件只存在关联表；
- 权限沿用课程规则：读要求课程可见且（学生/非编辑者）只看已发布章节与
  已发布模型；写要求课程负责人或管理员（``ensure_can_edit``）。关联不赋予
  模型编辑权；
- 对资产详情页的「已关联课程/知识点」查询使用批量 SQL，读取模型字段时
  直接读取 ``mm_asset3d.manifest``（一次取回，不按模型逐个发请求/加载 GLB）。
"""

from __future__ import annotations

from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func
from sqlmodel import Session, select

from app.core.deps import can_edit, can_view, ensure_can_edit, ensure_can_view
from app.core.time import iso_utc
from app.models import (
    TEACHING_DISPLAY_ROLES,
    Asset3D,
    Course,
    Experiment,
    ExperimentKnowledgePoint,
    KnowledgePoint,
    KnowledgePointAsset3D,
    User,
    UserRole,
)
from app.models.course import PointStatus
from app.models.user import utcnow

# 展示顺序：primary 永远优先；无 primary 时所有关联按 display_order 展示。
_ROLE_RANK = {"primary": 0, "supplementary": 1, "reference": 2}
MAX_NOTE_LENGTH = 2000
MAX_NODE_NOTE_LENGTH = 500


# ---------------------------------------------------------------------------
# Manifest 能力摘要（只基于真实 Manifest 字段，不臆造）
# ---------------------------------------------------------------------------


def _manifest_dict(manifest: object) -> dict:
    return manifest if isinstance(manifest, dict) else {}


def manifest_node_names(manifest: object) -> list[str]:
    """Manifest 中真实声明的节点名（nodes 为对象时取键；兼容旧数组形式）。"""
    data = _manifest_dict(manifest)
    nodes = data.get("nodes")
    if isinstance(nodes, dict):
        return [str(key) for key in nodes.keys() if str(key)]
    if isinstance(nodes, list):
        return [str(item) for item in nodes if isinstance(item, str) and item]
    return []


def manifest_node_labels(manifest: object) -> dict[str, str]:
    """节点名 → 教学显示名（Manifest nodes[*].label，缺失时回退节点名）。"""
    data = _manifest_dict(manifest)
    nodes = data.get("nodes")
    labels: dict[str, str] = {}
    if isinstance(nodes, dict):
        for name, info in nodes.items():
            label = ""
            if isinstance(info, dict) and isinstance(info.get("label"), str):
                label = info["label"].strip()
            labels[str(name)] = label or str(name)
    else:
        for name in manifest_node_names(manifest):
            labels[name] = name
    return labels


def manifest_capabilities(manifest: object) -> dict:
    """按真实 Manifest 标注可用能力：结构观察/爆炸/装配/运动演示。"""
    data = _manifest_dict(manifest)
    nodes = manifest_node_names(data)
    explode = data.get("explode")
    steps = data.get("assembly_steps")
    motions = data.get("motions")
    kinematics = data.get("kinematics")
    return {
        "structure": bool(nodes),
        "explode": bool(explode),
        "assembly": isinstance(steps, list) and len(steps) > 0,
        "motion": (isinstance(motions, list) and len(motions) > 0)
        or bool(kinematics),
    }


def normalize_focus_nodes(manifest: object, value: object) -> list[str]:
    """校验重点观察零件：必须来自 Manifest 实际 nodes，去重保序。"""
    if value is None:
        return []
    if not isinstance(value, list):
        raise HTTPException(status_code=422, detail="focus_nodes 必须是节点名称数组")
    valid = set(manifest_node_names(manifest))
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise HTTPException(status_code=422, detail="focus_nodes 只能包含非空节点名称")
        name = item.strip()
        if name not in valid:
            raise HTTPException(status_code=422, detail=f"重点节点不存在于模型 Manifest：{name}")
        if name not in result:
            result.append(name)
    return result


def normalize_node_notes(manifest: object, value: object) -> dict[str, str]:
    """校验重点零件说明：键必须是 Manifest 实际节点名，值为文本。"""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise HTTPException(status_code=422, detail="node_notes 必须是节点名称到说明的映射")
    valid = set(manifest_node_names(manifest))
    result: dict[str, str] = {}
    for key, raw in value.items():
        if not isinstance(key, str) or key.strip() not in valid:
            raise HTTPException(status_code=422, detail=f"说明对应的节点不存在于模型 Manifest：{key}")
        if not isinstance(raw, str):
            raise HTTPException(status_code=422, detail="零件说明必须是文本")
        text = raw.strip()
        if len(text) > MAX_NODE_NOTE_LENGTH:
            raise HTTPException(status_code=422, detail=f"单个零件说明不能超过 {MAX_NODE_NOTE_LENGTH} 字")
        if text:
            result[key.strip()] = text
    return result


def normalize_role(value: object, *, default: Optional[str] = None) -> str:
    if value is None and default is not None:
        return default
    if value not in TEACHING_DISPLAY_ROLES:
        raise HTTPException(
            status_code=422,
            detail="display_role 只能是 primary / supplementary / reference",
        )
    return str(value)


def normalize_learning_note(value: object) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise HTTPException(status_code=422, detail="learning_note 必须是文本")
    text = value.strip()
    if len(text) > MAX_NOTE_LENGTH:
        raise HTTPException(status_code=422, detail=f"教学说明不能超过 {MAX_NOTE_LENGTH} 字")
    return text


# ---------------------------------------------------------------------------
# 权限与取数
# ---------------------------------------------------------------------------


def _point_and_course(session: Session, kp_id: int) -> tuple[KnowledgePoint, Course]:
    point = session.get(KnowledgePoint, kp_id)
    if point is None:
        raise HTTPException(status_code=404, detail="知识点不存在")
    course = session.get(Course, point.course_id)
    if course is None:
        raise HTTPException(status_code=404, detail="课程不存在")
    return point, course


def can_manage_asset(asset: Asset3D, user: Optional[User]) -> bool:
    """模型编辑权（与 assets3d API 同一口径）：管理员或上传者本人。"""
    if user is None:
        return False
    if user.role == UserRole.ADMIN:
        return True
    return asset.owner_id is not None and asset.owner_id == user.id


def _asset_course(session: Session, asset: Asset3D) -> Optional[Course]:
    if not asset.course_uuid:
        return None
    return session.exec(select(Course).where(Course.course_uuid == asset.course_uuid)).first()


def _asset_linked_public(session: Session, asset: Asset3D) -> bool:
    """模型是否通过关联出现在已发布课程/已发布章节中。"""
    if asset.status != "published":
        return False
    row = session.exec(
        select(KnowledgePointAsset3D.id)
        .join(KnowledgePoint, KnowledgePoint.id == KnowledgePointAsset3D.knowledge_point_id)
        .join(Course, Course.id == KnowledgePoint.course_id)
        .where(
            KnowledgePointAsset3D.asset_id == asset.id,
            KnowledgePoint.status == PointStatus.PUBLISHED,
            Course.status == "published",
        )
        .limit(1)
    ).first()
    return row is not None


def asset_visible_to(session: Session, asset: Asset3D, user: Optional[User]) -> bool:
    """当前用户能否看到该模型（列表/详情/关联管理共用口径）。"""
    if user is not None and (user.role == UserRole.ADMIN or can_manage_asset(asset, user)):
        return True
    course = _asset_course(session, asset)
    if course is not None and user is not None and can_edit(user, course):
        return True

    if asset.status != "published":
        # 草稿：仅管理员、上传者本人、所属课程编辑者（上面已处理）；无课程全局草稿仅本人/管理员
        return False

    # 已发布：所属课程可见，或通过已发布课程的知识点关联可见
    if course is None:
        return True
    if can_view(user, course):
        return True
    return _asset_linked_public(session, asset)


def _require_read_access(
    session: Session, kp_id: int, viewer: User
) -> tuple[KnowledgePoint, Course, bool]:
    point, course = _point_and_course(session, kp_id)
    ensure_can_view(viewer, course)
    is_editor = can_edit(viewer, course)
    if not is_editor and point.status != PointStatus.PUBLISHED:
        raise HTTPException(status_code=404, detail="章节不存在")
    return point, course, is_editor


def _require_editor(session: Session, kp_id: int, user: User) -> tuple[KnowledgePoint, Course]:
    point, course = _point_and_course(session, kp_id)
    ensure_can_edit(user, course)
    return point, course


def ensure_kp_editor(session: Session, kp_id: int, user: User) -> None:
    """公开给预留接口/路由的课程编辑权校验。"""
    _require_editor(session, kp_id, user)


def _display_sort_key(link: KnowledgePointAsset3D) -> tuple:
    return (
        _ROLE_RANK.get(link.display_role, 9),
        int(link.display_order or 0),
        int(link.id or 0),
    )


def _asset_payload(asset: Asset3D, viewer: Optional[User]) -> dict:
    return {
        "id": asset.id,
        "name": asset.name,
        "glb_path": asset.glb_path,
        "manifest": asset.manifest or {},
        "hotspots": asset.hotspots or [],
        "status": asset.status,
        "category_id": asset.category_id,
        "owner_id": asset.owner_id,
        "course_uuid": asset.course_uuid,
        "can_edit": can_manage_asset(asset, viewer),
        "updated_at": iso_utc(asset.updated_at),
    }


def _link_payload(
    link: KnowledgePointAsset3D,
    asset: Asset3D,
    viewer: Optional[User],
    *,
    include_invalid: bool = False,
) -> dict:
    manifest = asset.manifest or {}
    valid_nodes = set(manifest_node_names(manifest))
    focus_nodes = [name for name in (link.focus_nodes or []) if name in valid_nodes]
    node_notes = {
        str(key): str(value)
        for key, value in (link.node_notes or {}).items()
        if str(key) in valid_nodes and str(value).strip()
    }
    missing = [name for name in (link.focus_nodes or []) if name not in valid_nodes]
    row = {
        "id": link.id,
        "knowledge_point_id": link.knowledge_point_id,
        "asset_id": link.asset_id,
        "display_role": link.display_role,
        "display_order": link.display_order,
        "focus_nodes": focus_nodes,
        "node_notes": node_notes,
        "learning_note": link.learning_note or "",
        "created_by": link.created_by,
        "created_at": iso_utc(link.created_at),
        "updated_at": iso_utc(link.updated_at),
        "asset": _asset_payload(asset, viewer),
        "capabilities": manifest_capabilities(manifest),
        "node_labels": manifest_node_labels(manifest),
    }
    if include_invalid:
        row["invalid_focus_nodes"] = missing
    return row


# ---------------------------------------------------------------------------
# 虚拟实验关联（复用 mm_3d_experiment_knowledge_point 作为唯一关系来源）
# ---------------------------------------------------------------------------


def _experiment_link_item(
    session: Session, exp: Experiment, link: ExperimentKnowledgePoint
) -> dict:
    asset = session.get(Asset3D, exp.asset_id)
    config = exp.config_json or {}
    guide = config.get("guide") if isinstance(config.get("guide"), dict) else {}
    return {
        "id": exp.id,
        "experiment_id": exp.id,
        "name": exp.title,
        "title": exp.title,
        "description": exp.description or "",
        "experiment_type": exp.experiment_type,
        "difficulty": config.get("difficulty", "basic"),
        "goal": str(guide.get("goal") or ""),
        "asset_id": exp.asset_id,
        "asset_name": asset.name if asset else "",
        "asset_status": asset.status if asset else "",
        "display_order": int(link.display_order or 0),
        "learning_note": link.learning_note or "",
        "is_primary": bool(link.is_primary),
        "status": exp.status,
        "published_at": iso_utc(exp.published_at),
    }


def list_teaching_experiments(
    session: Session,
    kp_id: int,
    viewer: Optional[User] = None,
    *,
    include_unpublished: bool = False,
) -> list[dict]:
    """某知识点关联的虚拟实验；学生只看到已发布且模型可见的实验。"""
    rows = list(
        session.exec(
            select(Experiment, ExperimentKnowledgePoint)
            .join(
                ExperimentKnowledgePoint,
                ExperimentKnowledgePoint.experiment_id == Experiment.id,
            )
            .where(ExperimentKnowledgePoint.knowledge_point_id == kp_id)
            .order_by(
                ExperimentKnowledgePoint.display_order.asc(),  # type: ignore[attr-defined]
                ExperimentKnowledgePoint.id.asc(),  # type: ignore[attr-defined]
            )
        ).all()
    )
    items: list[dict] = []
    for exp, link in rows:
        if not include_unpublished:
            if exp.status != "published":
                continue
            asset = session.get(Asset3D, exp.asset_id)
            if asset is None or asset.status != "published":
                continue
            if viewer is not None and not asset_visible_to(session, asset, viewer):
                continue
        items.append(_experiment_link_item(session, exp, link))
    return items


def _experiment_for_link(session: Session, kp_id: int, experiment_id: int) -> tuple[Experiment, ExperimentKnowledgePoint]:
    exp = session.get(Experiment, int(experiment_id))
    if exp is None:
        raise HTTPException(status_code=404, detail="虚拟实验不存在")
    link = session.exec(
        select(ExperimentKnowledgePoint).where(
            ExperimentKnowledgePoint.experiment_id == exp.id,
            ExperimentKnowledgePoint.knowledge_point_id == kp_id,
        )
    ).first()
    if link is None:
        raise HTTPException(status_code=404, detail="知识点未关联该虚拟实验")
    return exp, link


def add_teaching_experiment(
    session: Session,
    kp_id: int,
    user: User,
    *,
    experiment_id: int,
    display_order: Optional[int] = None,
    learning_note: object = None,
) -> dict:
    _require_editor(session, kp_id, user)
    exp = session.get(Experiment, int(experiment_id))
    if exp is None:
        raise HTTPException(status_code=404, detail="虚拟实验不存在")
    from app.services.experiments.catalog import can_manage_experiment

    if exp.status != "published" and not can_manage_experiment(exp, user):
        raise HTTPException(status_code=404, detail="虚拟实验不存在或未发布")
    existing = session.exec(
        select(ExperimentKnowledgePoint).where(
            ExperimentKnowledgePoint.experiment_id == exp.id,
            ExperimentKnowledgePoint.knowledge_point_id == kp_id,
        )
    ).first()
    if existing is not None:
        raise HTTPException(status_code=409, detail="该知识点已关联此虚拟实验")
    note = normalize_learning_note(learning_note)
    if display_order is None:
        current_max = session.exec(
            select(func.max(ExperimentKnowledgePoint.display_order)).where(
                ExperimentKnowledgePoint.knowledge_point_id == kp_id
            )
        ).one()
        order = int(current_max or 0) + 10
    else:
        if int(display_order) < 0:
            raise HTTPException(status_code=422, detail="display_order 不能为负数")
        order = int(display_order)
    link = ExperimentKnowledgePoint(
        experiment_id=int(exp.id or 0),
        knowledge_point_id=kp_id,
        is_primary=False,
        display_order=order,
        learning_note=note,
    )
    session.add(link)
    session.commit()
    session.refresh(link)
    return _experiment_link_item(session, exp, link)


def update_teaching_experiment_link(
    session: Session,
    kp_id: int,
    experiment_id: int,
    user: User,
    *,
    display_order: Optional[int] = None,
    learning_note: object = None,
) -> dict:
    _require_editor(session, kp_id, user)
    exp, link = _experiment_for_link(session, kp_id, experiment_id)
    changed = False
    if display_order is not None:
        if int(display_order) < 0:
            raise HTTPException(status_code=422, detail="display_order 不能为负数")
        link.display_order = int(display_order)
        changed = True
    if learning_note is not None:
        link.learning_note = normalize_learning_note(learning_note)
        changed = True
    if changed:
        session.add(link)
        session.commit()
        session.refresh(link)
    return _experiment_link_item(session, exp, link)


def delete_teaching_experiment_link(
    session: Session, kp_id: int, experiment_id: int, user: User
) -> dict:
    _require_editor(session, kp_id, user)
    _exp, link = _experiment_for_link(session, kp_id, experiment_id)
    session.delete(link)
    session.commit()
    return {"deleted": int(experiment_id), "experiment_deleted": False, "knowledge_point_id": kp_id}


def reorder_teaching_experiments(
    session: Session, kp_id: int, user: User, experiment_ids: list[int]
) -> dict:
    _require_editor(session, kp_id, user)
    rows = list(
        session.exec(
            select(ExperimentKnowledgePoint).where(
                ExperimentKnowledgePoint.knowledge_point_id == kp_id
            )
        ).all()
    )
    by_exp = {int(row.experiment_id): row for row in rows}
    if len(set(experiment_ids)) != len(experiment_ids):
        raise HTTPException(status_code=422, detail="排序列表包含重复实验")
    if set(int(x) for x in experiment_ids) != set(by_exp.keys()):
        raise HTTPException(status_code=422, detail="排序列表必须包含该知识点的全部关联实验")
    for index, exp_id in enumerate(experiment_ids, start=1):
        row = by_exp[int(exp_id)]
        row.display_order = index
        session.add(row)
    session.commit()
    return list_experiments_for_kp(session, kp_id, user)


# ---------------------------------------------------------------------------
# 查询
# ---------------------------------------------------------------------------


def list_teaching_resources(
    session: Session,
    kp_id: int,
    viewer: User,
    *,
    include_drafts: bool = False,
) -> dict:
    """某知识点的三维教学资源 + 预留实验列表（一次批量查询）。"""
    _point, _course, is_editor = _require_read_access(session, kp_id, viewer)
    # 学生 / 非编辑者永远只能看到已发布模型；编辑者打开管理时可选带草稿。
    show_drafts = bool(include_drafts and is_editor)
    statement = (
        select(KnowledgePointAsset3D, Asset3D)
        .join(Asset3D, Asset3D.id == KnowledgePointAsset3D.asset_id)
        .where(KnowledgePointAsset3D.knowledge_point_id == kp_id)
    )
    if not show_drafts:
        statement = statement.where(Asset3D.status == "published")
    rows = list(session.exec(statement).all())
    rows.sort(key=lambda pair: _display_sort_key(pair[0]))
    resources = [
        _link_payload(link, asset, viewer, include_invalid=is_editor)
        for link, asset in rows
    ]
    return {
        "knowledge_point_id": kp_id,
        "count": len(resources),
        "can_manage": is_editor,
        "resources": resources,
        "experiments": list_teaching_experiments(
            session, kp_id, viewer, include_unpublished=show_drafts
        ),
    }


def list_experiments_for_kp(session: Session, kp_id: int, viewer: User) -> dict:
    """知识点关联的已发布虚拟实验列表。"""
    _point, _course, is_editor = _require_read_access(session, kp_id, viewer)
    experiments = list_teaching_experiments(
        session, kp_id, viewer, include_unpublished=is_editor
    )
    return {
        "knowledge_point_id": kp_id,
        "reserved": False,
        "available": True,
        "count": len(experiments),
        "experiments": experiments,
    }


def primary_kp_map(session: Session, asset_ids: list[int]) -> dict[int, int]:
    """批量取资产当前关联的知识点 id（兼容旧资产接口的 kp_id 字段）。"""
    if not asset_ids:
        return {}
    rows = list(
        session.exec(
            select(KnowledgePointAsset3D).where(
                KnowledgePointAsset3D.asset_id.in_(asset_ids)  # type: ignore[attr-defined]
            )
        ).all()
    )
    chosen: dict[int, KnowledgePointAsset3D] = {}
    for row in rows:
        current = chosen.get(int(row.asset_id))
        if current is None:
            chosen[int(row.asset_id)] = row
            continue
        if row.display_role == "primary" and current.display_role != "primary":
            chosen[int(row.asset_id)] = row
        elif row.display_role == current.display_role and _display_sort_key(row) < _display_sort_key(current):
            chosen[int(row.asset_id)] = row
    return {asset_id: int(row.knowledge_point_id) for asset_id, row in chosen.items()}


def asset_primary_kp_id(session: Session, asset_id: int) -> Optional[int]:
    return primary_kp_map(session, [asset_id]).get(asset_id)


def links_for_asset(session: Session, asset_id: int, viewer: User) -> dict:
    """资产详情：查看已关联的课程/知识点/角色/数量。"""
    asset = session.get(Asset3D, asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="3D 资源不存在")
    if not asset_visible_to(session, asset, viewer):
        raise HTTPException(status_code=404, detail="3D 资源不存在")

    rows = list(
        session.exec(
            select(KnowledgePointAsset3D, KnowledgePoint, Course)
            .join(KnowledgePoint, KnowledgePoint.id == KnowledgePointAsset3D.knowledge_point_id)
            .join(Course, Course.id == KnowledgePoint.course_id)
            .where(KnowledgePointAsset3D.asset_id == asset_id)
            .order_by(KnowledgePointAsset3D.knowledge_point_id, KnowledgePointAsset3D.id)  # type: ignore[attr-defined]
        ).all()
    )
    links: list[dict] = []
    role_counts = {role: 0 for role in TEACHING_DISPLAY_ROLES}
    courses_seen: set[str] = set()
    points_seen: set[int] = set()
    for link, point, course in rows:
        manages_course = can_edit(viewer, course)
        if not manages_course:
            if asset.status != "published" or point.status != PointStatus.PUBLISHED:
                continue
            if not can_view(viewer, course):
                continue
        links.append(
            {
                "id": link.id,
                "course_uuid": course.course_uuid,
                "course_name": course.name,
                "knowledge_point_id": point.id,
                "knowledge_point_title": point.title,
                "knowledge_point_code": point.code,
                "chapter_no": point.chapter_no,
                "display_role": link.display_role,
                "display_order": link.display_order,
                "learning_note": link.learning_note or "",
                "focus_nodes": list(link.focus_nodes or []),
                "can_manage": manages_course,
            }
        )
        role_counts[link.display_role] = role_counts.get(link.display_role, 0) + 1
        courses_seen.add(course.course_uuid)
        points_seen.add(int(point.id or 0))
    links.sort(
        key=lambda row: (
            row["course_name"],
            int(row["chapter_no"] or 0),
            _ROLE_RANK.get(row["display_role"], 9),
            int(row["display_order"] or 0),
            int(row["id"] or 0),
        )
    )
    return {
        "asset_id": asset.id,
        "asset_name": asset.name,
        "count": len(links),
        "course_count": len(courses_seen),
        "knowledge_point_count": len(points_seen),
        "role_counts": role_counts,
        "links": links,
    }


# ---------------------------------------------------------------------------
# 写操作（教师/管理员，逐请求校验课程编辑权）
# ---------------------------------------------------------------------------


def _get_link(session: Session, kp_id: int, link_id: int) -> KnowledgePointAsset3D:
    link = session.get(KnowledgePointAsset3D, link_id)
    if link is None or int(link.knowledge_point_id) != kp_id:
        raise HTTPException(status_code=404, detail="教学资源关联不存在")
    return link


def _asset_for_link(session: Session, asset_id: int) -> Asset3D:
    asset = session.get(Asset3D, asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="3D 资源不存在")
    return asset


def _ensure_asset_linkable(session: Session, asset: Asset3D, user: User) -> None:
    """关联只选已有且当前用户可见的模型；不授予模型编辑权。"""
    if not asset_visible_to(session, asset, user):
        raise HTTPException(status_code=404, detail="3D 资源不存在")


def _demote_other_primaries(
    session: Session, kp_id: int, keep_id: Optional[int] = None
) -> None:
    rows = list(
        session.exec(
            select(KnowledgePointAsset3D).where(
                KnowledgePointAsset3D.knowledge_point_id == kp_id,
                KnowledgePointAsset3D.display_role == "primary",
            )
        ).all()
    )
    for row in rows:
        if keep_id is not None and int(row.id or 0) == keep_id:
            continue
        row.display_role = "supplementary"
        row.updated_at = utcnow()
        session.add(row)
    session.flush()


def create_link(
    session: Session,
    kp_id: int,
    user: User,
    *,
    asset_id: int,
    display_role: Optional[str] = None,
    focus_nodes: object = None,
    node_notes: object = None,
    learning_note: object = None,
    display_order: Optional[int] = None,
) -> dict:
    _require_editor(session, kp_id, user)
    asset = _asset_for_link(session, asset_id)
    _ensure_asset_linkable(session, asset, user)
    existing = session.exec(
        select(KnowledgePointAsset3D).where(
            KnowledgePointAsset3D.knowledge_point_id == kp_id,
            KnowledgePointAsset3D.asset_id == asset_id,
        )
    ).first()
    if existing is not None:
        raise HTTPException(status_code=409, detail="该知识点已关联此三维模型")

    role = normalize_role(display_role, default="supplementary")
    manifest = asset.manifest or {}
    focus = normalize_focus_nodes(manifest, focus_nodes) if focus_nodes is not None else []
    notes = normalize_node_notes(manifest, node_notes) if node_notes is not None else {}
    note = normalize_learning_note(learning_note)
    if display_order is None:
        current_max = session.exec(
            select(func.max(KnowledgePointAsset3D.display_order)).where(
                KnowledgePointAsset3D.knowledge_point_id == kp_id
            )
        ).one()
        order = int(current_max or 0) + 10
    else:
        if int(display_order) < 0:
            raise HTTPException(status_code=422, detail="display_order 不能为负数")
        order = int(display_order)
    if role == "primary":
        _demote_other_primaries(session, kp_id)

    now = utcnow()
    link = KnowledgePointAsset3D(
        knowledge_point_id=kp_id,
        asset_id=asset_id,
        display_role=role,
        focus_nodes=focus,
        node_notes=notes,
        learning_note=note,
        display_order=order,
        created_by=int(user.id) if user.id is not None else None,
        created_at=now,
        updated_at=now,
    )
    session.add(link)
    session.flush()
    session.commit()
    session.refresh(link)
    return _link_payload(link, asset, user, include_invalid=True)


def update_link(
    session: Session,
    kp_id: int,
    link_id: int,
    user: User,
    *,
    display_role: Optional[str] = None,
    focus_nodes: object = None,
    node_notes: object = None,
    learning_note: object = None,
    display_order: Optional[int] = None,
) -> dict:
    _require_editor(session, kp_id, user)
    link = _get_link(session, kp_id, link_id)
    asset = _asset_for_link(session, int(link.asset_id))
    manifest = asset.manifest or {}
    changed = False
    if display_role is not None:
        role = normalize_role(display_role)
        if role == "primary":
            _demote_other_primaries(session, kp_id, keep_id=int(link.id or 0))
        link.display_role = role
        changed = True
    if focus_nodes is not None:
        link.focus_nodes = normalize_focus_nodes(manifest, focus_nodes)
        changed = True
    if node_notes is not None:
        link.node_notes = normalize_node_notes(manifest, node_notes)
        changed = True
    if learning_note is not None:
        link.learning_note = normalize_learning_note(learning_note)
        changed = True
    if display_order is not None:
        if int(display_order) < 0:
            raise HTTPException(status_code=422, detail="display_order 不能为负数")
        link.display_order = int(display_order)
        changed = True
    if changed:
        link.updated_at = utcnow()
        session.add(link)
        session.flush()
    session.commit()
    session.refresh(link)
    return _link_payload(link, asset, user, include_invalid=True)


def delete_link(session: Session, kp_id: int, link_id: int, user: User) -> dict:
    """只删除关联，不删除模型资产。"""
    _require_editor(session, kp_id, user)
    link = _get_link(session, kp_id, link_id)
    asset_id = int(link.asset_id)
    session.delete(link)
    session.commit()
    return {"deleted": link_id, "asset_deleted": False, "asset_id": asset_id}


def reorder_links(session: Session, kp_id: int, user: User, link_ids: list[int]) -> dict:
    _require_editor(session, kp_id, user)
    rows = list(
        session.exec(
            select(KnowledgePointAsset3D).where(
                KnowledgePointAsset3D.knowledge_point_id == kp_id
            )
        ).all()
    )
    by_id = {int(row.id or 0): row for row in rows}
    if len(set(link_ids)) != len(link_ids):
        raise HTTPException(status_code=422, detail="排序列表包含重复关联")
    if set(link_ids) != set(by_id.keys()):
        raise HTTPException(status_code=422, detail="排序列表必须包含该知识点的全部关联资源")
    for index, link_id in enumerate(link_ids, start=1):
        row = by_id[int(link_id)]
        row.display_order = index
        row.updated_at = utcnow()
        session.add(row)
    session.commit()
    return list_teaching_resources(session, kp_id, user, include_drafts=True)


def set_primary_link(session: Session, kp_id: int, link_id: int, user: User) -> dict:
    _require_editor(session, kp_id, user)
    link = _get_link(session, kp_id, link_id)
    _demote_other_primaries(session, kp_id, keep_id=int(link.id or 0))
    link.display_role = "primary"
    link.updated_at = utcnow()
    session.add(link)
    session.flush()
    session.commit()
    session.refresh(link)
    asset = _asset_for_link(session, int(link.asset_id))
    return _link_payload(link, asset, user, include_invalid=True)


# ---------------------------------------------------------------------------
# 与资产 API 的桥接（兼容旧 kp_id 字段 / Manifest 变更清理）
# ---------------------------------------------------------------------------


def set_legacy_asset_kp(
    session: Session,
    asset: Asset3D,
    kp_id: Optional[int],
    user: User,
    *,
    commit: bool = True,
) -> int:
    """兼容旧接口的单个 kp_id：映射为主关联（不保留两套关系来源）。"""
    if kp_id is None:
        rows = list(
            session.exec(
                select(KnowledgePointAsset3D).where(
                    KnowledgePointAsset3D.asset_id == asset.id
                )
            ).all()
        )
        for row in rows:
            session.delete(row)
        if commit:
            session.commit()
        return 0
    point = session.get(KnowledgePoint, kp_id)
    if point is None:
        raise HTTPException(status_code=404, detail="知识点不存在")
    # 旧接口语义：一个资产只归属一个知识点，替换其它关联
    rows = list(
        session.exec(
            select(KnowledgePointAsset3D).where(
                KnowledgePointAsset3D.asset_id == asset.id
            )
        ).all()
    )
    keep = next((row for row in rows if int(row.knowledge_point_id) == int(kp_id)), None)
    for row in rows:
        if keep is not None and int(row.id or 0) == int(keep.id or 0):
            continue
        session.delete(row)
    session.flush()
    now = utcnow()
    if keep is None:
        _demote_other_primaries(session, kp_id)
        keep = KnowledgePointAsset3D(
            knowledge_point_id=int(kp_id),
            asset_id=int(asset.id or 0),
            display_role="primary",
            focus_nodes=[],
            node_notes={},
            learning_note="",
            display_order=10,
            created_by=int(user.id) if user.id is not None else None,
            created_at=now,
            updated_at=now,
        )
        session.add(keep)
    else:
        _demote_other_primaries(session, kp_id, keep_id=int(keep.id or 0))
        keep.display_role = "primary"
        keep.updated_at = now
        session.add(keep)
    session.flush()
    if commit:
        session.commit()
    return int(kp_id)


def prune_invalid_teaching_refs(
    session: Session, asset_id: int, removed_nodes: set[str]
) -> list[dict]:
    """Manifest 删除节点后，清理关联表里已失效的 focus_nodes / node_notes。

    不自动改模型 Manifest；只移除已不存在的节点引用并在资产保存响应里返回提示。
    """
    if not removed_nodes:
        return []
    links = list(
        session.exec(
            select(KnowledgePointAsset3D).where(KnowledgePointAsset3D.asset_id == asset_id)
        ).all()
    )
    warnings: list[dict] = []
    now = utcnow()
    for link in links:
        old_focus = list(link.focus_nodes or [])
        new_focus = [name for name in old_focus if str(name) not in removed_nodes]
        old_notes = dict(link.node_notes or {})
        new_notes = {key: value for key, value in old_notes.items() if str(key) not in removed_nodes}
        removed_focus = [name for name in old_focus if str(name) in removed_nodes]
        removed_notes = [key for key in old_notes if str(key) in removed_nodes]
        if removed_focus or removed_notes:
            link.focus_nodes = new_focus
            link.node_notes = new_notes
            link.updated_at = now
            session.add(link)
            warnings.append(
                {
                    "link_id": link.id,
                    "knowledge_point_id": link.knowledge_point_id,
                    "removed_focus_nodes": removed_focus,
                    "removed_node_notes": removed_notes,
                }
            )
    if warnings:
        session.flush()
    return warnings


__all__ = [
    "MAX_NOTE_LENGTH",
    "add_teaching_experiment",
    "asset_primary_kp_id",
    "asset_visible_to",
    "can_manage_asset",
    "create_link",
    "delete_link",
    "delete_teaching_experiment_link",
    "ensure_kp_editor",
    "links_for_asset",
    "list_experiments_for_kp",
    "list_teaching_experiments",
    "list_teaching_resources",
    "manifest_capabilities",
    "manifest_node_labels",
    "manifest_node_names",
    "normalize_focus_nodes",
    "normalize_learning_note",
    "normalize_node_notes",
    "normalize_role",
    "primary_kp_map",
    "prune_invalid_teaching_refs",
    "reorder_links",
    "reorder_teaching_experiments",
    "set_legacy_asset_kp",
    "set_primary_link",
    "update_teaching_experiment_link",
    "update_link",
]

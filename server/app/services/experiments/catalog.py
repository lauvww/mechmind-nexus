"""实验目录与教师实验管理服务。"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy import func, or_
from sqlmodel import Session, select

from app.core.deps import can_view, ensure_can_edit
from app.core.time import iso_utc
from app.models import (
    Asset3D,
    Course,
    Experiment,
    ExperimentAttempt,
    ExperimentKnowledgePoint,
    KnowledgePoint,
    User,
    UserRole,
    utcnow,
)
from app.services.experiments.config import (
    CONFIG_VERSION,
    validate_experiment_config,
)

DIFFICULTY_LABELS = {"basic": "基础", "intermediate": "进阶", "advanced": "综合"}


def get_experiment_or_404(session: Session, experiment_id: int) -> Experiment:
    row = session.get(Experiment, experiment_id)
    if row is None:
        raise HTTPException(status_code=404, detail="实验不存在")
    return row


def can_manage_experiment(exp: Experiment, user: Optional[User]) -> bool:
    if user is None:
        return False
    if user.role == UserRole.ADMIN:
        return True
    return user.role == UserRole.TEACHER and exp.created_by == user.id


def experiment_consumable(session: Session, exp: Experiment, user: Optional[User] = None) -> bool:
    """已发布实验能否对学生/普通教师开放：关联资产及所属课程必须仍为 published 且可见。"""
    if exp.status != "published":
        return False
    asset = session.get(Asset3D, exp.asset_id)
    if asset is None or asset.status != "published":
        return False
    if asset.course_uuid:
        course = session.exec(select(Course).where(Course.course_uuid == asset.course_uuid)).first()
        if course is None or course.status != "published":
            return False
        if user is not None and not can_view(user, course):
            return False
    return True


def require_manage_experiment(exp: Experiment, user: User) -> None:
    if not can_manage_experiment(exp, user):
        raise HTTPException(status_code=403, detail="无权管理该实验（仅创建者或管理员）")


def normalize_kp_ids(
    session: Session,
    raw: Any,
    asset: Optional[Asset3D] = None,
    user: Optional[User] = None,
) -> list[int]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise HTTPException(status_code=422, detail="knowledge_point_ids 必须是数组")
    cleaned: list[int] = []
    for item in raw:
        try:
            kp_id = int(item)
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="知识点编号无效") from None
        if kp_id in cleaned:
            continue
        point = session.get(KnowledgePoint, kp_id)
        if point is None:
            raise HTTPException(status_code=422, detail=f"知识点不存在：{kp_id}")
        course = session.get(Course, point.course_id)
        if course is None:
            raise HTTPException(status_code=422, detail=f"知识点所属课程不存在：{kp_id}")
        if user is not None:
            # 关联实验到知识点属于课程编辑行为：教师必须是该课程负责人，管理员不限。
            ensure_can_edit(user, course)
        cleaned.append(kp_id)
    if len(cleaned) > 10:
        raise HTTPException(status_code=422, detail="关联知识点不能超过 10 个")
    return cleaned


def set_experiment_kps(session: Session, exp: Experiment, kp_ids: list[int]) -> None:
    existing = list(
        session.exec(
            select(ExperimentKnowledgePoint).where(
                ExperimentKnowledgePoint.experiment_id == exp.id
            )
        ).all()
    )
    by_kp = {int(row.knowledge_point_id): row for row in existing}
    keep = set(kp_ids)
    for row in existing:
        if int(row.knowledge_point_id) not in keep:
            session.delete(row)
    session.flush()
    for index, kp_id in enumerate(kp_ids):
        row = by_kp.get(kp_id)
        if row is not None:
            row.is_primary = index == 0
            row.display_order = (index + 1) * 10
            session.add(row)
            continue
        session.add(
            ExperimentKnowledgePoint(
                experiment_id=int(exp.id or 0),
                knowledge_point_id=kp_id,
                is_primary=index == 0,
                display_order=(index + 1) * 10,
                learning_note="",
            )
        )


def experiment_knowledge_points(
    session: Session, exp_id: int, *, include_unpublished: bool = True
) -> list[dict]:
    rows = list(
        session.exec(
            select(ExperimentKnowledgePoint)
            .where(ExperimentKnowledgePoint.experiment_id == exp_id)
            .order_by(
                ExperimentKnowledgePoint.is_primary.desc(),  # type: ignore[attr-defined]
                ExperimentKnowledgePoint.id.asc(),  # type: ignore[attr-defined]
            )
        ).all()
    )
    result: list[dict] = []
    for row in rows:
        point = session.get(KnowledgePoint, row.knowledge_point_id)
        if point is None:
            continue
        course = session.get(Course, point.course_id)
        if not include_unpublished:
            if course is None or course.status != "published":
                continue
            if getattr(point, "status", "published") != "published":
                continue
        result.append(
            {
                "id": point.id,
                "title": point.title,
                "code": point.code,
                "chapter_no": point.chapter_no,
                "course_id": point.course_id,
                "course_uuid": course.course_uuid if course else "",
                "course_name": course.name if course else "",
                "is_primary": bool(row.is_primary),
            }
        )
    return result


def attempt_brief(row: ExperimentAttempt) -> dict:
    return {
        "id": row.id,
        "experiment_id": row.experiment_id,
        "experiment_version": row.experiment_version,
        "teaching_task_id": row.teaching_task_id,
        "status": row.status,
        "score": row.score,
        "teacher_score": row.teacher_score,
        "teacher_feedback": row.teacher_feedback,
        "started_at": iso_utc(row.started_at),
        "submitted_at": iso_utc(row.submitted_at),
        "updated_at": iso_utc(row.updated_at),
    }


def experiment_payload(
    session: Session,
    exp: Experiment,
    user: Optional[User] = None,
    *,
    detail: bool = False,
    include_manifest: bool = False,
    attempt_counts: Optional[dict[str, int]] = None,
) -> dict:
    asset = session.get(Asset3D, exp.asset_id)
    config = exp.config_json or {}
    kps = experiment_knowledge_points(
        session, int(exp.id or 0), include_unpublished=can_manage_experiment(exp, user)
    )
    payload = {
        "id": exp.id,
        "asset_id": exp.asset_id,
        "asset_name": asset.name if asset else "",
        "asset_glb_path": asset.glb_path if asset else "",
        "asset_status": asset.status if asset else "",
        "asset_has_manifest": bool(asset and asset.manifest),
        "title": exp.title,
        "description": exp.description,
        "experiment_type": exp.experiment_type,
        "difficulty": config.get("difficulty", "basic"),
        "difficulty_label": DIFFICULTY_LABELS.get(config.get("difficulty", "basic"), "基础"),
        "config_version": exp.config_version,
        "status": exp.status,
        "created_by": exp.created_by,
        "creator_name": "",
        "can_edit": can_manage_experiment(exp, user),
        "knowledge_points": kps,
        "created_at": iso_utc(exp.created_at),
        "updated_at": iso_utc(exp.updated_at),
        "published_at": iso_utc(exp.published_at),
        "goal": (config.get("guide") or {}).get("goal", ""),
        "motion_system": (config.get("model_binding") or {}).get("motion_system", ""),
        "parameter_count": len(config.get("parameters") or []),
        "output_count": len(config.get("outputs") or []),
    }
    if exp.created_by:
        creator = session.get(User, exp.created_by)
        if creator:
            payload["creator_name"] = creator.username or creator.email
    if attempt_counts is not None:
        payload["attempt_count"] = attempt_counts.get("total", 0)
        payload["submitted_count"] = attempt_counts.get("submitted", 0)
    if detail:
        payload["config_json"] = config
        payload["config"] = config
        payload["guide"] = config.get("guide") or {}
        payload["questions"] = config.get("questions") or {}
        payload["evaluation"] = config.get("evaluation") or {}
        payload["sampling"] = config.get("sampling") or {}
    if include_manifest:
        payload["asset"] = {
            "id": asset.id if asset else None,
            "name": asset.name if asset else "",
            "glb_path": asset.glb_path if asset else "",
            "manifest": (asset.manifest if asset else {}) or {},
            "dimensions_mm": ((asset.manifest if asset else {}) or {}).get("dimensions_mm"),
            "status": asset.status if asset else "",
        }
    return payload


def validate_for_asset(
    session: Session,
    asset_id: int,
    config: dict,
    *,
    require_ready: bool = True,
) -> dict:
    asset = session.get(Asset3D, asset_id)
    if asset is None:
        return {"valid": False, "errors": ["关联三维资产不存在"], "warnings": [], "stats": {}}
    report = validate_experiment_config(
        config,
        manifest=asset.manifest or {},
        asset_id=asset.id,
        asset_status=asset.status,
        asset_glb_path=asset.glb_path or "",
        require_asset_ready=require_ready,
    )
    if require_ready and asset.glb_path:
        # 发布前额外核对 GLB 媒体真实存在且是有效 GLB 文件头，不能只检查字符串非空。
        from app.config import settings
        from app.models import MediaFile

        media = session.exec(
            select(MediaFile).where(MediaFile.media_uuid == asset.glb_path)
        ).first()
        if media is None:
            report["errors"].append("关联 GLB 媒体不存在")
        else:
            path = settings.upload_path / media.stored_path
            if not path.is_file():
                report["errors"].append("关联 GLB 媒体文件已丢失")
            else:
                try:
                    with path.open("rb") as fh:
                        magic = fh.read(4)
                except OSError:
                    magic = b""
                if magic != b"glTF":
                    report["errors"].append("关联 GLB 媒体不是有效的 GLB 文件")
        report["valid"] = not report["errors"]
    return report


def _raise_if_invalid(report: dict) -> None:
    if not report["valid"]:
        raise HTTPException(status_code=422, detail="；".join(report["errors"]))


def _normalize_config(asset_id: int, exp_type: str, config: Any) -> dict:
    if not isinstance(config, dict):
        raise HTTPException(status_code=422, detail="实验配置必须是 JSON 对象")
    normalized = dict(config)
    normalized["version"] = CONFIG_VERSION
    normalized["experiment_type"] = exp_type
    normalized["asset_id"] = asset_id
    return normalized


def create_experiment(
    session: Session,
    user: User,
    *,
    asset_id: int,
    title: str,
    description: str,
    experiment_type: str,
    config: Any,
    kp_ids: Optional[list] = None,
) -> Experiment:
    if user.role not in (UserRole.TEACHER, UserRole.ADMIN):
        raise HTTPException(status_code=403, detail="只有教师或管理员可以创建实验")
    title = (title or "").strip()
    if not title:
        raise HTTPException(status_code=422, detail="实验名称不能为空")
    asset = session.get(Asset3D, asset_id)
    if asset is None:
        raise HTTPException(status_code=422, detail="关联三维资产不存在")
    if user.role != UserRole.ADMIN and asset.status != "published" and asset.owner_id != user.id:
        raise HTTPException(status_code=403, detail="无权使用他人未发布的三维资产")
    normalized = _normalize_config(asset_id, experiment_type, config)
    report = validate_for_asset(session, asset_id, normalized, require_ready=False)
    _raise_if_invalid(report)
    kp_clean = normalize_kp_ids(session, kp_ids, asset, user)
    exp = Experiment(
        asset_id=asset_id,
        title=title,
        description=description or "",
        experiment_type=experiment_type,
        config_json=normalized,
        config_version=1,
        status="draft",
        created_by=user.id,
    )
    session.add(exp)
    session.flush()
    set_experiment_kps(session, exp, kp_clean)
    session.commit()
    session.refresh(exp)
    return exp


def update_experiment(session: Session, exp: Experiment, actor: User, data: dict) -> Experiment:
    require_manage_experiment(exp, actor)
    if "asset_id" in data and data["asset_id"] is not None:
        asset = session.get(Asset3D, int(data["asset_id"]))
        if asset is None:
            raise HTTPException(status_code=422, detail="关联三维资产不存在")
        if actor.role != UserRole.ADMIN and asset.status != "published" and asset.owner_id != actor.id:
            raise HTTPException(status_code=403, detail="无权使用他人未发布的三维资产")
        exp.asset_id = int(asset.id or 0)
    if "title" in data:
        title = (data.get("title") or "").strip()
        if not title:
            raise HTTPException(status_code=422, detail="实验名称不能为空")
        exp.title = title
    if "description" in data and data["description"] is not None:
        exp.description = str(data["description"])
    if "experiment_type" in data and data["experiment_type"] is not None:
        from app.models.experiment import EXPERIMENT_TYPES

        if data["experiment_type"] not in EXPERIMENT_TYPES:
            raise HTTPException(status_code=422, detail="实验类型无效")
        exp.experiment_type = data["experiment_type"]
    config_changed = False
    if "config_json" in data and data["config_json"] is not None:
        normalized = _normalize_config(exp.asset_id, exp.experiment_type, data["config_json"])
        report = validate_for_asset(
            session, exp.asset_id, normalized, require_ready=exp.status == "published"
        )
        _raise_if_invalid(report)
        if normalized != (exp.config_json or {}):
            exp.config_json = normalized
            exp.config_version = int(exp.config_version or 1) + 1
            config_changed = True
    else:
        # asset / type changed without supplying config: re-validate existing config
        normalized = _normalize_config(exp.asset_id, exp.experiment_type, exp.config_json or {})
        report = validate_for_asset(
            session, exp.asset_id, normalized, require_ready=exp.status == "published"
        )
        _raise_if_invalid(report)
        if normalized != (exp.config_json or {}):
            exp.config_json = normalized
            config_changed = True
    if "knowledge_point_ids" in data and data["knowledge_point_ids"] is not None:
        set_experiment_kps(
            session, exp, normalize_kp_ids(session, data["knowledge_point_ids"], user=actor)
        )
    exp.updated_at = utcnow()
    session.add(exp)
    session.commit()
    session.refresh(exp)
    return exp


def publish_experiment(session: Session, exp: Experiment, actor: User) -> Experiment:
    require_manage_experiment(exp, actor)
    normalized = _normalize_config(exp.asset_id, exp.experiment_type, exp.config_json or {})
    report = validate_for_asset(session, exp.asset_id, normalized, require_ready=True)
    _raise_if_invalid(report)
    exp.config_json = normalized
    if exp.status != "published":
        exp.status = "published"
        exp.published_at = utcnow()
    exp.updated_at = utcnow()
    session.add(exp)
    session.commit()
    session.refresh(exp)
    return exp


def offline_experiment(session: Session, exp: Experiment, actor: User) -> Experiment:
    require_manage_experiment(exp, actor)
    if exp.status == "published":
        exp.status = "offline"
        exp.updated_at = utcnow()
        session.add(exp)
        session.commit()
        session.refresh(exp)
    return exp


def preview_experiment(session: Session, exp: Experiment, actor: User) -> dict:
    require_manage_experiment(exp, actor)
    normalized = _normalize_config(exp.asset_id, exp.experiment_type, exp.config_json or {})
    report = validate_for_asset(session, exp.asset_id, normalized, require_ready=True)
    asset = session.get(Asset3D, exp.asset_id)
    return {
        "experiment": experiment_payload(
            session, exp, actor, detail=True, include_manifest=True
        ),
        "validation": report,
        "asset_manifest": (asset.manifest if asset else {}) or {},
    }


def list_catalog(
    session: Session,
    user: User,
    *,
    course_uuid: Optional[str] = None,
    knowledge_point_id: Optional[int] = None,
    experiment_type: Optional[str] = None,
    difficulty: Optional[str] = None,
    keyword: Optional[str] = None,
) -> list[dict]:
    statement = select(Experiment).where(Experiment.status == "published")
    if experiment_type:
        statement = statement.where(Experiment.experiment_type == experiment_type)
    rows = [
        row
        for row in session.exec(statement.order_by(Experiment.updated_at.desc())).all()  # type: ignore[attr-defined]
        if experiment_consumable(session, row, user)
    ]
    attempt_counts: dict[int, dict[str, int]] = {}
    if rows:
        for row in session.exec(
            select(ExperimentAttempt).where(
                ExperimentAttempt.user_id == user.id,
                ExperimentAttempt.experiment_id.in_([int(r.id or 0) for r in rows]),  # type: ignore[attr-defined]
            )
        ).all():
            bucket = attempt_counts.setdefault(int(row.experiment_id), {"total": 0, "submitted": 0})
            bucket["total"] += 1
            if row.status == "submitted":
                bucket["submitted"] += 1
    result: list[dict] = []
    for exp in rows:
        config = exp.config_json or {}
        if difficulty and config.get("difficulty", "basic") != difficulty:
            continue
        payload = experiment_payload(
            session,
            exp,
            user,
            attempt_counts=attempt_counts.get(int(exp.id or 0), {"total": 0, "submitted": 0}),
        )
        kps = payload["knowledge_points"]
        if course_uuid and not any(kp["course_uuid"] == course_uuid for kp in kps):
            continue
        if knowledge_point_id and not any(kp["id"] == int(knowledge_point_id) for kp in kps):
            continue
        if keyword:
            needle = keyword.strip().lower()
            haystack = " ".join(
                [
                    payload["title"],
                    payload["description"],
                    payload["goal"],
                    payload["asset_name"],
                    " ".join(kp["title"] for kp in kps),
                    " ".join(kp["course_name"] for kp in kps),
                ]
            ).lower()
            if needle not in haystack:
                continue
        latest = session.exec(
            select(ExperimentAttempt)
            .where(
                ExperimentAttempt.experiment_id == exp.id,
                ExperimentAttempt.user_id == user.id,
            )
            .order_by(ExperimentAttempt.id.desc())  # type: ignore[attr-defined]
            .limit(1)
        ).first()
        payload["my_latest_attempt"] = attempt_brief(latest) if latest else None
        result.append(payload)
    return result


def list_manage(session: Session, user: User, *, status: Optional[str] = None) -> list[dict]:
    if user.role not in (UserRole.TEACHER, UserRole.ADMIN):
        raise HTTPException(status_code=403, detail="只有教师或管理员可以管理实验")
    statement = select(Experiment)
    if user.role != UserRole.ADMIN:
        statement = statement.where(Experiment.created_by == user.id)
    if status:
        statement = statement.where(Experiment.status == status)
    rows = list(
        session.exec(statement.order_by(Experiment.updated_at.desc())).all()  # type: ignore[attr-defined]
    )
    result = []
    for exp in rows:
        counts = {
            "total": int(
                session.exec(
                    select(func.count())
                    .select_from(ExperimentAttempt)
                    .where(ExperimentAttempt.experiment_id == exp.id)
                ).one()
            ),
            "submitted": int(
                session.exec(
                    select(func.count())
                    .select_from(ExperimentAttempt)
                    .where(
                        ExperimentAttempt.experiment_id == exp.id,
                        ExperimentAttempt.status == "submitted",
                    )
                ).one()
            ),
        }
        result.append(
            experiment_payload(session, exp, user, detail=False, attempt_counts=counts)
        )
    return result

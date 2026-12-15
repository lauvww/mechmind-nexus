"""虚拟实验中心接口：实验目录、教师实验管理、实验记录与提交。"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlmodel import Session

from app.core.security import get_current_user
from app.db import get_session
from app.models import Asset3D, User
from app.services.experiments import attempts as attempt_service
from app.services.experiments import catalog as catalog_service
from app.services.experiments.config import validate_experiment_config

router = APIRouter()


class ExperimentCreate(BaseModel):
    asset_id: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=300)
    description: str = Field(default="", max_length=20000)
    experiment_type: str = Field(pattern="^(kinematics|transmission|assembly|engineering_parameter)$")
    config_json: dict = Field(default_factory=dict)
    knowledge_point_ids: list[int] = Field(default_factory=list)


class ExperimentUpdate(BaseModel):
    asset_id: Optional[int] = Field(default=None, ge=1)
    title: Optional[str] = Field(default=None, min_length=1, max_length=300)
    description: Optional[str] = Field(default=None, max_length=20000)
    experiment_type: Optional[str] = Field(
        default=None, pattern="^(kinematics|transmission|assembly|engineering_parameter)$"
    )
    config_json: Optional[dict] = None
    knowledge_point_ids: Optional[list[int]] = None


class ConfigValidateRequest(BaseModel):
    asset_id: int = Field(ge=1)
    experiment_type: str = Field(pattern="^(kinematics|transmission|assembly|engineering_parameter)$")
    config_json: dict = Field(default_factory=dict)


class AttemptCreate(BaseModel):
    teaching_task_id: Optional[int] = Field(default=None, ge=1)


class AttemptProgress(BaseModel):
    parameter_values: Optional[dict[str, Any]] = None
    prediction_answers: Optional[dict[str, Any]] = None
    observation_data: Optional[dict[str, Any]] = None
    analysis_answers: Optional[dict[str, Any]] = None
    result_json: Optional[dict[str, Any]] = None


class ObservationCreate(BaseModel):
    label: str = Field(default="", max_length=120)
    note: str = Field(default="", max_length=1000)
    parameter_values: dict[str, Any] = Field(default_factory=dict)
    outputs: dict[str, Any] = Field(default_factory=dict)
    angle: Optional[float] = None
    sim_time: Optional[float] = None


class AttemptSubmit(AttemptProgress):
    pass


# ---------------------------------------------------------------------------
# 实验目录与学生记录（固定路径必须放在 /{experiment_id} 之前）
# ---------------------------------------------------------------------------


@router.get("/experiments/catalog", summary="实验大厅：已发布实验列表")
def list_catalog_api(
    course_uuid: Optional[str] = Query(default=None),
    knowledge_point_id: Optional[int] = Query(default=None),
    experiment_type: Optional[str] = Query(default=None),
    difficulty: Optional[str] = Query(default=None),
    keyword: Optional[str] = Query(default=None, max_length=100),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    rows = catalog_service.list_catalog(
        session,
        user,
        course_uuid=course_uuid,
        knowledge_point_id=knowledge_point_id,
        experiment_type=experiment_type,
        difficulty=difficulty,
        keyword=keyword,
    )
    return {"count": len(rows), "experiments": rows}


@router.get("/experiments/my/attempts", summary="我的实验记录")
def my_attempts_api(
    status: Optional[str] = Query(default=None, pattern="^(in_progress|submitted)$"),
    experiment_id: Optional[int] = Query(default=None),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    rows = attempt_service.list_my_attempts(
        session, user, status=status, experiment_id=experiment_id
    )
    return {"count": len(rows), "attempts": rows}


@router.get("/experiments/manage", summary="教师实验管理列表")
def manage_experiments_api(
    status: Optional[str] = Query(default=None, pattern="^(draft|published|offline)$"),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    rows = catalog_service.list_manage(session, user, status=status)
    return {"count": len(rows), "experiments": rows}


@router.post("/experiments/validate-config", summary="校验实验配置（不保存）")
def validate_config_api(
    payload: ConfigValidateRequest,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    if user.role not in ("teacher", "admin"):
        raise HTTPException(status_code=403, detail="只有教师或管理员可以校验实验配置")
    normalized = dict(payload.config_json or {})
    normalized["version"] = 1
    normalized["experiment_type"] = payload.experiment_type
    normalized["asset_id"] = payload.asset_id
    asset = session.get(Asset3D, payload.asset_id)
    if asset is None:
        return {"valid": False, "errors": ["关联三维资产不存在"], "warnings": [], "stats": {}}
    from app.services.assets3d.teaching_resources import asset_visible_to

    if not asset_visible_to(session, asset, user):
        raise HTTPException(status_code=404, detail="三维资产不存在")
    report = validate_experiment_config(
        normalized,
        manifest=asset.manifest or {},
        asset_id=asset.id,
        asset_status=asset.status,
        asset_glb_path=asset.glb_path or "",
        require_asset_ready=True,
    )
    return report


@router.post("/experiments", summary="创建实验（草稿）")
def create_experiment_api(
    payload: ExperimentCreate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    exp = catalog_service.create_experiment(
        session,
        user,
        asset_id=payload.asset_id,
        title=payload.title,
        description=payload.description,
        experiment_type=payload.experiment_type,
        config=payload.config_json,
        kp_ids=payload.knowledge_point_ids,
    )
    return catalog_service.experiment_payload(session, exp, user, detail=True)


# ---------------------------------------------------------------------------
# 实验记录
# ---------------------------------------------------------------------------


@router.post("/experiments/{experiment_id}/attempts", summary="开始一次实验记录")
def create_attempt_api(
    experiment_id: int,
    payload: Optional[AttemptCreate] = None,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    attempt = attempt_service.create_attempt(
        session,
        user,
        experiment_id,
        teaching_task_id=payload.teaching_task_id if payload else None,
    )
    return attempt_service.attempt_payload(session, attempt, include_config=True, detail=True)


@router.get("/experiments/attempts/{attempt_id}", summary="实验记录详情")
def get_attempt_api(
    attempt_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    attempt = attempt_service.get_attempt_or_404(session, attempt_id)
    attempt_service.require_attempt_viewer(session, attempt, user)
    return attempt_service.attempt_payload(session, attempt, include_config=True, detail=True)


@router.get("/experiments/attempts/{attempt_id}/result", summary="实验记录结果与评分")
def get_attempt_result_api(
    attempt_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    attempt = attempt_service.get_attempt_or_404(session, attempt_id)
    attempt_service.require_attempt_viewer(session, attempt, user)
    payload = attempt_service.attempt_payload(session, attempt, include_config=True, detail=True)
    return {
        "attempt_id": payload["id"],
        "status": payload["status"],
        "score": payload["score"],
        "teacher_score": payload["teacher_score"],
        "teacher_feedback": payload["teacher_feedback"],
        "score_detail": payload["score_detail"],
        "result_json": payload["result_json"],
        "prediction_answers": payload["prediction_answers"],
        "analysis_answers": payload["analysis_answers"],
        "observation_data": payload["observation_data"],
        "parameter_values": payload["parameter_values"],
        "experiment_version": payload["experiment_version"],
        "config_snapshot": payload["config_snapshot"],
    }


@router.patch("/experiments/attempts/{attempt_id}", summary="保存实验进度（自动保存）")
def save_attempt_api(
    attempt_id: int,
    payload: AttemptProgress,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    attempt = attempt_service.save_attempt_progress(
        session, user, attempt_id, payload.model_dump(exclude_unset=True)
    )
    return attempt_service.attempt_payload(session, attempt, include_config=False, detail=True)


@router.post("/experiments/attempts/{attempt_id}/observations", summary="保存一条实验观察记录")
def add_observation_api(
    attempt_id: int,
    payload: ObservationCreate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    attempt = attempt_service.append_observation(
        session, user, attempt_id, payload.model_dump()
    )
    return attempt_service.attempt_payload(session, attempt, include_config=False, detail=True)


@router.post("/experiments/attempts/{attempt_id}/submit", summary="提交实验记录")
def submit_attempt_api(
    attempt_id: int,
    payload: Optional[AttemptSubmit] = None,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    attempt = attempt_service.submit_attempt(
        session, user, attempt_id, payload.model_dump(exclude_unset=True) if payload else {}
    )
    return attempt_service.attempt_payload(session, attempt, include_config=True, detail=True)


@router.get("/experiments/{experiment_id}/attempts", summary="某实验的全部学生记录（创建者/管理员）")
def list_experiment_attempts_api(
    experiment_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    rows = attempt_service.list_experiment_attempts(session, user, experiment_id)
    return {"count": len(rows), "attempts": rows}


# ---------------------------------------------------------------------------
# 实验定义与教师管理
# ---------------------------------------------------------------------------


@router.get("/experiments/{experiment_id}", summary="实验详情（含配置与资产 manifest）")
def get_experiment_api(
    experiment_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    exp = catalog_service.get_experiment_or_404(session, experiment_id)
    manager = catalog_service.can_manage_experiment(exp, user)
    if exp.status != "published" and not manager:
        raise HTTPException(status_code=404, detail="实验不存在或未发布")
    if not manager and not catalog_service.experiment_consumable(session, exp, user):
        raise HTTPException(status_code=404, detail="实验不存在或未发布")
    payload = catalog_service.experiment_payload(
        session, exp, user, detail=True, include_manifest=True
    )
    return payload


@router.patch("/experiments/{experiment_id}", summary="编辑实验（创建者/管理员）")
def update_experiment_api(
    experiment_id: int,
    payload: ExperimentUpdate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    exp = catalog_service.get_experiment_or_404(session, experiment_id)
    exp = catalog_service.update_experiment(
        session, exp, user, payload.model_dump(exclude_unset=True)
    )
    return catalog_service.experiment_payload(
        session, exp, user, detail=True, include_manifest=True
    )


@router.get("/experiments/{experiment_id}/preview", summary="教师实验预览与发布前校验")
def preview_experiment_api(
    experiment_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    exp = catalog_service.get_experiment_or_404(session, experiment_id)
    return catalog_service.preview_experiment(session, exp, user)


@router.post("/experiments/{experiment_id}/publish", summary="发布实验（必须通过求解器/配置校验）")
def publish_experiment_api(
    experiment_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    exp = catalog_service.get_experiment_or_404(session, experiment_id)
    exp = catalog_service.publish_experiment(session, exp, user)
    report = catalog_service.validate_for_asset(
        session, exp.asset_id, exp.config_json or {}, require_ready=True
    )
    payload = catalog_service.experiment_payload(
        session, exp, user, detail=True, include_manifest=True
    )
    payload["validation"] = report
    return payload


@router.post("/experiments/{experiment_id}/offline", summary="下架实验")
def offline_experiment_api(
    experiment_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    exp = catalog_service.get_experiment_or_404(session, experiment_id)
    exp = catalog_service.offline_experiment(session, exp, user)
    return catalog_service.experiment_payload(session, exp, user, detail=True)


__all__ = ["router"]

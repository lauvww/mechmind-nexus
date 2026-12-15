"""知识点 ↔ 三维教学资源关联接口。

挂载在 ``/api/v1/mechmind``。路由层只做请求体校验、当前用户注入与调用
Service；权限（课程负责人/管理员）与 Manifest 节点校验都在
``app.services.assets3d.teaching_resources`` 内完成。

虚拟实验关联复用实验模块的 ``mm_3d_experiment_knowledge_point`` 多对多关系
（唯一来源，不另建重复关系表）；学生只看到已发布且模型可见的实验。
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlmodel import Session

from app.core.security import get_current_user
from app.db import get_session
from app.models import User
from app.services.assets3d import teaching_resources as service

router = APIRouter()


class TeachingResourceCreate(BaseModel):
    asset_id: int = Field(ge=1)
    display_role: Optional[str] = Field(default=None, pattern="^(primary|supplementary|reference)$")
    focus_nodes: Optional[list[str]] = None
    node_notes: Optional[dict[str, str]] = None
    learning_note: Optional[str] = Field(default=None, max_length=service.MAX_NOTE_LENGTH)
    display_order: Optional[int] = Field(default=None, ge=0)


class TeachingResourceUpdate(BaseModel):
    display_role: Optional[str] = Field(default=None, pattern="^(primary|supplementary|reference)$")
    focus_nodes: Optional[list[str]] = None
    node_notes: Optional[dict[str, str]] = None
    learning_note: Optional[str] = Field(default=None, max_length=service.MAX_NOTE_LENGTH)
    display_order: Optional[int] = Field(default=None, ge=0)


class FocusNodesUpdate(BaseModel):
    focus_nodes: list[str] = Field(default_factory=list)


class NodeNotesUpdate(BaseModel):
    node_notes: dict[str, str] = Field(default_factory=dict)


class ReorderRequest(BaseModel):
    link_ids: list[int] = Field(min_length=1)


class TeachingExperimentCreate(BaseModel):
    experiment_id: int = Field(ge=1)
    display_order: Optional[int] = Field(default=None, ge=0)
    learning_note: Optional[str] = Field(default=None, max_length=service.MAX_NOTE_LENGTH)


class TeachingExperimentUpdate(BaseModel):
    display_order: Optional[int] = Field(default=None, ge=0)
    learning_note: Optional[str] = Field(default=None, max_length=service.MAX_NOTE_LENGTH)


class TeachingExperimentReorder(BaseModel):
    experiment_ids: list[int] = Field(min_length=1)


@router.get(
    "/knowledge-points/{kp_id}/teaching-resources",
    summary="知识点关联的三维教学资源（含预留实验列表）",
)
def get_teaching_resources(
    kp_id: int,
    include_drafts: bool = Query(default=False, description="课程编辑者可选带未发布模型"),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    return service.list_teaching_resources(
        session, kp_id, user, include_drafts=include_drafts
    )


@router.post(
    "/knowledge-points/{kp_id}/teaching-resources",
    summary="为知识点添加已存在的三维模型关联",
)
def add_teaching_resource(
    kp_id: int,
    body: TeachingResourceCreate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    return service.create_link(
        session,
        kp_id,
        user,
        asset_id=body.asset_id,
        display_role=body.display_role,
        focus_nodes=body.focus_nodes,
        node_notes=body.node_notes,
        learning_note=body.learning_note,
        display_order=body.display_order,
    )


@router.patch(
    "/knowledge-points/{kp_id}/teaching-resources/{link_id}",
    summary="修改关联配置（角色/顺序/说明/重点零件）",
)
def update_teaching_resource(
    kp_id: int,
    link_id: int,
    body: TeachingResourceUpdate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    data = body.model_dump(exclude_unset=True)
    return service.update_link(
        session,
        kp_id,
        link_id,
        user,
        display_role=data.get("display_role") if "display_role" in data else None,
        focus_nodes=data.get("focus_nodes") if "focus_nodes" in data else None,
        node_notes=data.get("node_notes") if "node_notes" in data else None,
        learning_note=data.get("learning_note") if "learning_note" in data else None,
        display_order=data.get("display_order") if "display_order" in data else None,
    )


@router.delete(
    "/knowledge-points/{kp_id}/teaching-resources/{link_id}",
    summary="移除知识点与三维模型的关联（不删除模型）",
)
def remove_teaching_resource(
    kp_id: int,
    link_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    return service.delete_link(session, kp_id, link_id, user)


@router.post(
    "/knowledge-points/{kp_id}/teaching-resources/reorder",
    summary="调整知识点关联资源展示顺序",
)
def reorder_teaching_resources(
    kp_id: int,
    body: ReorderRequest,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    return service.reorder_links(session, kp_id, user, body.link_ids)


@router.post(
    "/knowledge-points/{kp_id}/teaching-resources/{link_id}/primary",
    summary="设为主教学资源（primary）",
)
def set_primary_teaching_resource(
    kp_id: int,
    link_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    return service.set_primary_link(session, kp_id, link_id, user)


@router.put(
    "/knowledge-points/{kp_id}/teaching-resources/{link_id}/focus-nodes",
    summary="设置重点观察零件（必须来自 Manifest nodes）",
)
def set_teaching_focus_nodes(
    kp_id: int,
    link_id: int,
    body: FocusNodesUpdate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    return service.update_link(session, kp_id, link_id, user, focus_nodes=body.focus_nodes)


@router.put(
    "/knowledge-points/{kp_id}/teaching-resources/{link_id}/node-notes",
    summary="修改重点零件教学说明（节点名→说明）",
)
def set_teaching_node_notes(
    kp_id: int,
    link_id: int,
    body: NodeNotesUpdate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    return service.update_link(session, kp_id, link_id, user, node_notes=body.node_notes)


@router.get(
    "/knowledge-points/{kp_id}/teaching-experiments",
    summary="知识点关联的虚拟实验",
)
def get_teaching_experiments(
    kp_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    return service.list_experiments_for_kp(session, kp_id, user)


@router.post(
    "/knowledge-points/{kp_id}/teaching-experiments",
    summary="为知识点关联已有虚拟实验",
)
def add_teaching_experiment(
    kp_id: int,
    body: TeachingExperimentCreate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    return service.add_teaching_experiment(
        session,
        kp_id,
        user,
        experiment_id=body.experiment_id,
        display_order=body.display_order,
        learning_note=body.learning_note,
    )


@router.post(
    "/knowledge-points/{kp_id}/teaching-experiments/reorder",
    summary="调整知识点关联虚拟实验的展示顺序",
)
def reorder_teaching_experiments(
    kp_id: int,
    body: TeachingExperimentReorder,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    return service.reorder_teaching_experiments(
        session, kp_id, user, body.experiment_ids
    )


@router.patch(
    "/knowledge-points/{kp_id}/teaching-experiments/{experiment_id}",
    summary="修改虚拟实验关联的顺序/教学说明",
)
def update_teaching_experiment_link(
    kp_id: int,
    experiment_id: int,
    body: TeachingExperimentUpdate,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    return service.update_teaching_experiment_link(
        session,
        kp_id,
        experiment_id,
        user,
        display_order=body.display_order,
        learning_note=body.learning_note,
    )


@router.delete(
    "/knowledge-points/{kp_id}/teaching-experiments/{experiment_id}",
    summary="解除知识点与虚拟实验的关联",
)
def remove_teaching_experiment(
    kp_id: int,
    experiment_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    return service.delete_teaching_experiment_link(
        session, kp_id, experiment_id, user
    )


@router.get(
    "/assets3d/{asset_id}/teaching-links",
    summary="三维模型已关联的课程/知识点/角色/数量",
)
def get_asset_teaching_links(
    asset_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    return service.links_for_asset(session, asset_id, user)


__all__ = ["router"]

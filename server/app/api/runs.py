"""机理智枢：Agent 运行轨迹查询接口。

- ``GET /runs``：按类型/状态分页列出运行记录（不含 trace 全量）
- ``GET /runs/{id}``：单条运行详情，含完整 trace、输入输出与引用

权限：普通用户只能看自己的运行；管理员可以看全部
（用于教学督导与问题排查，接口层显式区分，不做隐式放行）。
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlmodel import Session, select

from app.core.security import get_current_user
from app.db import get_session
from app.models import AgentRun, User, UserRole

router = APIRouter()

_SUMMARY_FIELDS = (
    "id",
    "user_id",
    "agent_type",
    "course_uuid",
    "status",
    "prompt_tokens",
    "completion_tokens",
    "cost_usd",
    "error",
)


def _summary(run: AgentRun) -> dict:
    """列表用的摘要（不含 trace 全量，避免响应过大）。"""
    payload: dict[str, Any] = {field: getattr(run, field) for field in _SUMMARY_FIELDS}
    payload["started_at"] = run.started_at.isoformat() if run.started_at else None
    payload["finished_at"] = run.finished_at.isoformat() if run.finished_at else None
    payload["citation_count"] = len(run.citations or [])
    payload["trace_steps"] = len(run.trace or [])
    return payload


@router.get("/runs", summary="执行轨迹列表")
def list_runs(
    agent_type: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    course_uuid: Optional[str] = Query(default=None),
    scope: str = Query(default="self", pattern="^(self|all)$"),
    limit: int = Query(default=30, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """分页返回运行记录。``scope=all`` 仅管理员可用。"""
    statement = select(AgentRun)
    if scope == "all":
        if user.role != UserRole.ADMIN:
            raise HTTPException(status_code=403, detail="只有管理员可以查看全部运行记录")
    else:
        statement = statement.where(AgentRun.user_id == user.id)
    if agent_type:
        statement = statement.where(AgentRun.agent_type == agent_type)
    if status:
        statement = statement.where(AgentRun.status == status)
    if course_uuid:
        statement = statement.where(AgentRun.course_uuid == course_uuid)

    rows = list(
        session.exec(
            statement.order_by(AgentRun.id.desc()).offset(offset).limit(limit)  # type: ignore[attr-defined]
        ).all()
    )
    return {"count": len(rows), "offset": offset, "runs": [_summary(row) for row in rows]}


@router.get("/runs/{run_id}", summary="执行轨迹详情")
def get_run(
    run_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """返回单条运行的全量信息（含 trace）。"""
    run = session.get(AgentRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="运行记录不存在")
    if run.user_id != user.id and user.role != UserRole.ADMIN:
        raise HTTPException(status_code=403, detail="无权查看他人的运行记录")

    return {
        **{field: getattr(run, field) for field in _SUMMARY_FIELDS},
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "input": run.input,
        "output": run.output,
        "citations": run.citations,
        "trace": run.trace,
    }


__all__ = ["router"]

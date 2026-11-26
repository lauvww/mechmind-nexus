"""机理智枢：学习画像接口。

- ``POST /profile/chat``：一轮对话 + 画像更新（同步）
- ``GET /profile``：读取六维画像
- ``GET /profile/messages``：画像对话历史
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.core.security import get_current_user
from app.db import get_session
from app.models import ProfileMessage, User
from app.models.profile import PROFILE_DIMENSIONS
from app.services.agents import profile as profile_agent

router = APIRouter()


class ProfileChatRequest(BaseModel):
    """一轮画像对话的请求体。"""

    message: str = Field(min_length=1, max_length=2000)


@router.post("/profile/chat", summary="画像对话（一轮）")
def profile_chat(
    payload: ProfileChatRequest,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """接收一条用户消息，抽取并合并六维画像，返回助手回复。

    无 LLM 时走规则抽取并标注 ``degraded``，画像仍会落库（置信度低）。
    """
    return profile_agent.run_profile_chat(session, user_id=int(user.id), message=payload.message)


@router.get("/profile", summary="读取学习画像")
def get_profile(
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """返回当前用户的六维画像；未采集时返回空维度占位，便于前端渲染。"""
    record = profile_agent.get_profile(session, int(user.id))
    if record is None:
        return {
            "exists": False,
            "dimensions": {
                dim: ([] if dim in ("weaknesses", "interests") else "")
                for dim in PROFILE_DIMENSIONS
            },
            "confidence": {dim: 0.0 for dim in PROFILE_DIMENSIONS},
            "updated_by_agent": "",
            "updated_at": None,
        }
    return {
        "exists": True,
        "id": record.id,
        "dimensions": record.dimensions or {},
        "confidence": record.confidence or {},
        "updated_by_agent": record.updated_by_agent,
        "updated_at": record.updated_at.isoformat() if record.updated_at else None,
    }


@router.get("/profile/messages", summary="画像对话历史")
def profile_messages(
    limit: int = Query(default=50, ge=1, le=200),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """返回最近的画像对话消息（正序）。"""
    rows = list(
        session.exec(
            select(ProfileMessage)
            .where(ProfileMessage.user_id == user.id)
            .order_by(ProfileMessage.id.desc())  # type: ignore[attr-defined]
            .limit(limit)
        ).all()
    )
    return {
        "count": len(rows),
        "messages": [
            {
                "id": row.id,
                "role": row.role,
                "content": row.content,
                "agent_run_id": row.agent_run_id,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in reversed(rows)
        ],
    }


__all__ = ["router"]

"""机理智枢：智能辅导接口。

- ``POST /tutor/ask``：同步答疑（无依据直接 ``refused``）
- ``POST /tutor/ask/stream``：SSE 流式答疑

两个接口共用同一套检索与拒答判定，保证"流式"不会绕开防幻觉逻辑。
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.core.deps import ensure_can_view, get_course_or_404
from app.core.security import get_current_user
from app.core.sse import SSE_HEADERS, sse_stream
from app.db import get_session
from app.models import AgentRun, User
from app.services.agents import tutor as tutor_agent

logger = logging.getLogger(__name__)

router = APIRouter()


class TutorAskRequest(BaseModel):
    """答疑请求。"""

    course_uuid: str = Field(min_length=1)
    question: str = Field(min_length=1, max_length=2000)


@router.post("/tutor/ask", summary="知识库问答（同步）")
def ask_tutor(
    body: TutorAskRequest,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """检索知识库后回答；检索无依据时 ``refused=true`` 并说明原因。"""
    course = get_course_or_404(session, body.course_uuid)
    ensure_can_view(user, course)
    return tutor_agent.run_tutor_ask(
        session,
        user_id=int(user.id),
        course_uuid=course.course_uuid,
        question=body.question,
    )


@router.post("/tutor/ask/stream", summary="知识库问答（SSE 流式）")
def ask_tutor_stream(
    body: TutorAskRequest,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> StreamingResponse:
    """SSE 流式答疑。

    事件：``trace``（执行轨迹）→ ``refused`` 或 ``delta``（增量文本）→
    ``citations``（引用）→ ``done``。
    """
    course = get_course_or_404(session, body.course_uuid)
    ensure_can_view(user, course)

    events = tutor_agent.stream_tutor_answer(
        session,
        user_id=int(user.id),
        course_uuid=course.course_uuid,
        question=body.question,
    )
    return StreamingResponse(
        sse_stream(events), media_type="text/event-stream", headers=SSE_HEADERS
    )


@router.get("/tutor/history", summary="最近答疑记录")
def tutor_history(
    course_uuid: Optional[str] = None,
    # 不设下限时 limit=-1 会命中 SQLite 的 LIMIT -1（= 不限制），一次拉全表
    limit: int = Query(default=20, ge=1, le=100),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """返回当前用户最近的 tutor 运行记录（含是否拒答）。"""
    statement = select(AgentRun).where(
        AgentRun.user_id == user.id, AgentRun.agent_type == "tutor"
    )
    if course_uuid:
        statement = statement.where(AgentRun.course_uuid == course_uuid)
    rows = list(
        session.exec(statement.order_by(AgentRun.id.desc()).limit(limit)).all()  # type: ignore[attr-defined]
    )
    return {
        "count": len(rows),
        "runs": [
            {
                "id": row.id,
                "status": row.status,
                "question": (row.input or {}).get("question", ""),
                "answer": (row.output or {}).get("answer", ""),
                "reasoning": (row.output or {}).get("reasoning", ""),
                "citations": row.citations,
                "created_at": row.started_at.isoformat() if row.started_at else None,
            }
            for row in rows
        ],
    }


__all__ = ["router"]

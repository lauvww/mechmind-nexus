"""章节学习进度服务（章节页与学习路径共用同一套状态机）。

为什么单独成服务：进度写入原先写在 ``app/api/learning.py``，``api/paths.py``
再反向导入 API 模块，脚本与 Agent 无法复用。这里只依赖模型与会话，API 层和
路径 Agent 都调用同一份实现，避免“章节页完成”和“路径步骤完成”两套口径。

状态机（与 :mod:`app.models.progress` 的约定一致）：

- 首次进入章节 → ``in_progress``；
- 重复进入只刷新 ``last_accessed_at``，不把 ``completed`` 打回；
- 只有明确的「完成本章」/路径步骤完成才写 ``completed``；
- ``completed_at`` 保留**首次**完成时间，重复完成不覆盖历史。

并发：``(user_id, knowledge_point_id)`` 有唯一约束。写入一律用 SQLite
``INSERT ... ON CONFLICT DO UPDATE`` 的**单条原子语句**：先 ``SELECT`` 再
``INSERT`` 的写法在双击/双标签页/并发请求下必现唯一约束异常（项目已记录过
这个事故），不能因为“放在服务层”就换回先查后插。
"""

from __future__ import annotations

from sqlalchemy import text
from sqlmodel import Session, select

from app.models import KnowledgePointProgress, LearningPath, LearningPathStep
from app.models.user import utcnow

_TOUCH_SQL = text(
    """
    INSERT INTO mm_knowledge_point_progress
        (user_id, knowledge_point_id, status, first_accessed_at, last_accessed_at,
         completed_at, created_at, updated_at)
    VALUES
        (:user_id, :point_id, 'in_progress', :now, :now, NULL, :now, :now)
    ON CONFLICT(user_id, knowledge_point_id) DO UPDATE SET
        last_accessed_at = excluded.last_accessed_at,
        updated_at = excluded.updated_at
    RETURNING id
    """
)

_COMPLETE_SQL = text(
    """
    INSERT INTO mm_knowledge_point_progress
        (user_id, knowledge_point_id, status, first_accessed_at, last_accessed_at,
         completed_at, created_at, updated_at)
    VALUES
        (:user_id, :point_id, 'completed', :now, :now, :now, :now, :now)
    ON CONFLICT(user_id, knowledge_point_id) DO UPDATE SET
        status = 'completed',
        last_accessed_at = excluded.last_accessed_at,
        updated_at = excluded.updated_at,
        completed_at = COALESCE(
            mm_knowledge_point_progress.completed_at, excluded.completed_at
        )
    RETURNING id
    """
)


def _run_upsert(
    session: Session,
    statement,
    *,
    user_id: int,
    point_id: int,
    commit: bool,
) -> KnowledgePointProgress:
    """执行原子 upsert，按需提交并返回 ORM 行。

    ``session.get`` 可能命中身份映射里的旧实例（同一会话先读过该行时状态是旧的），
    所以统一 ``refresh`` 一次再返回，调用方拿到的永远是刚写入的值。
    """
    row_id = session.execute(
        statement,
        {"user_id": user_id, "point_id": point_id, "now": utcnow()},
    ).scalar_one()
    row = session.get(KnowledgePointProgress, int(row_id))
    if row is None:  # pragma: no cover - 刚写入的行理论上必能取回
        raise RuntimeError("章节进度写入失败")
    if commit:
        session.commit()
    session.refresh(row)
    return row


def touch_progress(
    session: Session, *, user_id: int, point_id: int, commit: bool = True
) -> KnowledgePointProgress:
    """进入章节：首次建 ``in_progress``，重复进入只更新访问时间。"""
    return _run_upsert(
        session, _TOUCH_SQL, user_id=user_id, point_id=point_id, commit=commit
    )


def complete_progress(
    session: Session, *, user_id: int, point_id: int, commit: bool = True
) -> KnowledgePointProgress:
    """明确完成本章：写 ``completed`` 与 ``completed_at``（幂等）。"""
    return _run_upsert(
        session, _COMPLETE_SQL, user_id=user_id, point_id=point_id, commit=commit
    )


def mark_completed_by_path_step(
    session: Session, *, user_id: int, point_id: int, commit: bool = True
) -> None:
    """路径步骤完成时同步章节完成态（与「完成本章」同一个写入函数）。"""
    complete_progress(session, user_id=user_id, point_id=point_id, commit=commit)


def sync_path_steps_completed(
    session: Session, *, user_id: int, point_id: int, commit: bool = True
) -> None:
    """章节「完成本章」后，把当前 active 路径里对应章节的待学步骤标完成。

    只同步 ``status='active'`` 的路径：归档/已完成路径是历史记录，不能因为
    用户重新浏览章节就被改写。
    """
    now = utcnow()
    steps = list(
        session.exec(
            select(LearningPathStep)
            .join(LearningPath, LearningPath.id == LearningPathStep.path_id)
            .where(
                LearningPath.user_id == user_id,
                LearningPath.status == "active",
                LearningPathStep.kp_id == point_id,
                LearningPathStep.status != "completed",
            )
        ).all()
    )
    if not steps:
        return
    path_ids = {int(step.path_id) for step in steps}
    for step in steps:
        step.status = "completed"
        step.completed_at = step.completed_at or now
        session.add(step)
    for path_id in path_ids:
        pending = session.exec(
            select(LearningPathStep).where(
                LearningPathStep.path_id == path_id,
                LearningPathStep.status != "completed",
            )
        ).all()
        if not pending:
            path = session.get(LearningPath, path_id)
            if path is not None and path.status == "active":
                path.status = "completed"
                path.updated_at = now
                session.add(path)
    if commit:
        session.commit()


__all__ = [
    "complete_progress",
    "mark_completed_by_path_step",
    "sync_path_steps_completed",
    "touch_progress",
]

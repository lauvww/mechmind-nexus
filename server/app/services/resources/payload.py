"""学习资源的统一对外结构。

生成接口与详情/列表接口必须返回同一形状；此前两处各写一份，生成结果
少了审核字段，前端类型与真实响应漂移。所有读取点都走这里。
"""

from __future__ import annotations

from typing import Optional

from app.models import LearningResource, User, UserRole


def _strip_answers(content):
    """学生视角：抹掉测验参考答案与解析。"""
    if not isinstance(content, dict):
        return content
    questions = content.get("questions")
    if not isinstance(questions, list):
        return content
    cleaned = []
    for item in questions:
        if isinstance(item, dict):
            copy = dict(item)
            copy["answer"] = None
            copy["explanation"] = None
            # 主观题评分要点常含标准答案关键词，学生视角一并剥离。
            copy["rubric"] = None
            cleaned.append(copy)
        else:
            cleaned.append(item)
    return {**content, "questions": cleaned}


def resource_payload(resource: LearningResource, *, viewer: Optional[User] = None) -> dict:
    """资源的对外结构；学生不返回测验答案。"""
    content = resource.content
    if viewer is not None and viewer.role == UserRole.STUDENT:
        content = _strip_answers(content)
    return {
        "id": resource.id,
        "course_uuid": resource.course_uuid,
        "kp_id": resource.kp_id,
        "owner_user_id": resource.owner_user_id,
        "resource_type": resource.resource_type,
        "title": resource.title,
        "content": content,
        "citations": resource.citations,
        "status": resource.status,
        "degraded": resource.degraded,
        "validation_error": resource.validation_error,
        "reviewed_by": resource.reviewed_by,
        "review_note": resource.review_note,
        "reviewed_at": resource.reviewed_at.isoformat() if resource.reviewed_at else None,
        "agent_run_id": resource.agent_run_id,
        "created_at": resource.created_at.isoformat() if resource.created_at else None,
    }


__all__ = ["resource_payload"]

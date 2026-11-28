"""路由层公共依赖：课程归属校验与统一错误构造。

课程是几乎所有业务接口的入口，因此"这门课是否存在"与"当前用户能否编辑它"
收敛在这里：
- 任何登录用户都可以读已发布课程；草稿只有作者/教师/管理员可见；
- 写操作要求教师及以上，且教师只能改自己的课程（管理员不限）。
"""

from __future__ import annotations

from typing import Optional

from fastapi import Depends, HTTPException
from sqlmodel import Session, select

from app.core.security import get_current_user
from app.db import get_session
from app.models import Course, CourseStatus, KnowledgePoint, User, UserRole


def get_course_or_404(session: Session, course_uuid: str) -> Course:
    """按 uuid 取课程，不存在抛 404。"""
    course = session.exec(select(Course).where(Course.course_uuid == course_uuid)).first()
    if course is None:
        raise HTTPException(status_code=404, detail="课程不存在")
    return course


def can_view(user: Optional[User], course: Course) -> bool:
    """布尔版可见性判断（不抛异常），供"多个关联里有一个可见即可"的场景。"""
    if course.status == CourseStatus.PUBLISHED:
        return True
    if user is None:
        return False
    return user.role in (UserRole.TEACHER, UserRole.ADMIN) or course.owner_id == user.id


def ensure_can_view(user: User, course: Course) -> None:
    """可见性：已发布对所有人开放；草稿仅作者与教师/管理员可见。"""
    if can_view(user, course):
        return
    raise HTTPException(status_code=403, detail="该课程尚未发布")


def ensure_can_edit(user: User, course: Course) -> None:
    """编辑权：教师及以上；教师只能改自己创建的课程。"""
    if user.role == UserRole.ADMIN:
        return
    if user.role == UserRole.TEACHER and course.owner_id == user.id:
        return
    raise HTTPException(status_code=403, detail="只有课程创建者或管理员可以编辑")


def can_edit(user: Optional[User], course: Course) -> bool:
    """布尔版编辑权判断（不抛异常），用于"按查看者裁剪内容"的场景。

    例如 ``visible=false`` 的内容块只有编辑者能看到，学生/匿名都应过滤掉。
    """
    if user is None:
        return False
    if user.role == UserRole.ADMIN:
        return True
    return user.role == UserRole.TEACHER and course.owner_id == user.id


def ensure_can_teach(user: User) -> None:
    """需要教师及以上角色（用于创建课程）。"""
    if user.role == UserRole.STUDENT:
        raise HTTPException(status_code=403, detail="只有教师或管理员可以执行该操作")


def get_kp_or_404(
    session: Session, kp_id: int, course_uuid: Optional[str] = None
) -> KnowledgePoint:
    """按 id 取知识点，可选校验课程归属。"""
    point = session.get(KnowledgePoint, kp_id)
    if point is None:
        raise HTTPException(status_code=404, detail="知识点不存在")
    if course_uuid is not None:
        course = session.get(Course, point.course_id)
        if course is None or course.course_uuid != course_uuid:
            raise HTTPException(status_code=422, detail="知识点不属于该课程")
    return point




__all__ = [
    "can_edit",
    "can_view",
    "ensure_can_edit",
    "ensure_can_teach",
    "ensure_can_view",
    "get_course_or_404",
    "get_current_user",
    "get_kp_or_404",
]

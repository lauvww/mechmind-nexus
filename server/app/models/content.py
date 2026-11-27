"""内容块与媒体文件模型。

``ContentBlock`` 是"资源落地"的载体：无论资源来自 AI 生成、教师手写还是
3D 上传，最终都以有序的内容块挂在课程（可选绑定章级知识点）下，前端按
``type`` 渲染。``MediaFile`` 记录上传文件的元数据，二进制本体落在
``MECHMIND_UPLOAD_DIR``。
"""

from __future__ import annotations

import uuid as uuid_lib
from datetime import datetime
from typing import Optional

from sqlalchemy import JSON, Column, DateTime, ForeignKey, Index, Integer, String
from sqlmodel import Field, SQLModel

from app.models.user import utcnow


class BlockType:
    """内容块类型常量。

    只保留 markdown：image / asset3d / quiz_ref 三个类型曾经只被 API 接受、
    前端只渲染"后续接入"占位，库里也一直是 0 行。3D 已改为侧边栏全局入口，
    测验走资源库，需要时再加回来并同时实现渲染与 payload 校验。
    """

    MARKDOWN = "markdown"



class ContentBlock(SQLModel, table=True):
    """课程下的一个内容块（可选绑定章级知识点）。

    ``payload`` 的结构由 ``type`` 决定，目前只有 markdown：``{"text": "..."}``。
    """

    __tablename__ = "mm_content_block"
    __table_args__ = (
        Index("ix_mm_block_point_order", "kp_id", "order_index"),
        Index("ix_mm_block_course", "course_uuid"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    course_uuid: str = Field(default="", max_length=64, index=True)
    kp_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer, ForeignKey("mm_knowledge_point.id", ondelete="SET NULL"), nullable=True
        ),
    )
    block_type: str = Field(default=BlockType.MARKDOWN, max_length=32)
    title: str = Field(default="", max_length=255)
    payload: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    order_index: int = Field(default=0)
    # 来源标记：manual | agent:<run_id>
    origin: str = Field(default="manual", max_length=64)
    visible: bool = Field(default=True)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


class MediaFile(SQLModel, table=True):
    """上传的媒体文件元数据。"""

    __tablename__ = "mm_media_file"
    __table_args__ = (Index("ix_mm_media_uploader", "uploader_id"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    media_uuid: str = Field(
        default_factory=lambda: f"media_{uuid_lib.uuid4().hex[:20]}",
        sa_column=Column(String(64), unique=True, nullable=False, index=True),
    )
    filename: str = Field(max_length=500)
    # 相对 upload_dir 的存储路径，禁止包含 ".."
    stored_path: str = Field(max_length=1000)
    mime: str = Field(default="application/octet-stream", max_length=200)
    size: int = Field(default=0)
    uploader_id: Optional[int] = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("mm_user.id", ondelete="SET NULL"), nullable=True),
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime, nullable=False)
    )


__all__ = ["BlockType", "ContentBlock", "MediaFile"]

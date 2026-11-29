"""媒体文件模型。

早期 ``ContentBlock``（markdown 内容块）与 ``/courses/{uuid}/blocks`` 接口
已经被学习中心与资源库取代，端点和表一起删除；这里只保留上传媒体的元数据，
二进制本体落在 ``MECHMIND_UPLOAD_DIR``。
"""

from __future__ import annotations

import uuid as uuid_lib
from datetime import datetime
from typing import Optional

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String
from sqlmodel import Field, SQLModel

from app.models.user import utcnow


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


__all__ = ["MediaFile"]

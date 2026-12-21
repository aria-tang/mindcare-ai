"""文件对象元数据与访问审计模型（V2.3 §14 / 第十五部分）。

MySQL 只存元数据与对象键；文件本体在 MinIO（总文档 §2 存储职责）。
状态机（总文档 §5）：
  scan_status:      pending -> clean | rejected | quarantine
  lifecycle_status: active -> deleting -> deleted
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from sqlalchemy import Enum, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.dialects.mysql import BIGINT, CHAR, DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from mindcare.infrastructure.db.base import Base, IdMixin, TimestampMixin


class FileScanStatus(StrEnum):
    PENDING = "pending"
    CLEAN = "clean"
    REJECTED = "rejected"
    QUARANTINE = "quarantine"


class FileLifecycleStatus(StrEnum):
    ACTIVE = "active"
    DELETING = "deleting"
    DELETED = "deleted"


class FilePurpose(StrEnum):
    CHAT_ATTACHMENT = "chat_attachment"
    KNOWLEDGE_UPLOAD = "knowledge_upload"
    AVATAR = "avatar"


class FileVisibility(StrEnum):
    PRIVATE = "private"
    INTERNAL = "internal"


def _enum(py_enum: type, name: str) -> Enum:
    return Enum(
        py_enum,
        name=name,
        native_enum=True,
        values_callable=lambda e: [member.value for member in e],
    )


class FileObject(IdMixin, TimestampMixin, Base):
    __tablename__ = "file_objects"
    __table_args__ = (
        UniqueConstraint("bucket_name", "object_key", name="uq_file_objects_bucket_key"),
        Index("ix_file_objects_owner_created", "owner_user_id", "created_at"),
        Index("ix_file_objects_scan_created", "scan_status", "created_at"),
    )

    # 开发期允许为空（系统文件），业务上传一律带归属
    owner_user_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=True
    )
    bucket_name: Mapped[str] = mapped_column(String(63), nullable=False)
    object_key: Mapped[str] = mapped_column(String(512), nullable=False)
    object_version_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    original_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    content_type: Mapped[str] = mapped_column(String(127), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BIGINT(unsigned=True), nullable=False, default=0)
    sha256: Mapped[str | None] = mapped_column(CHAR(64), nullable=True)
    etag: Mapped[str | None] = mapped_column(String(128), nullable=True)
    purpose: Mapped[FilePurpose] = mapped_column(
        _enum(FilePurpose, "file_purpose"), nullable=False, default=FilePurpose.CHAT_ATTACHMENT
    )
    visibility: Mapped[FileVisibility] = mapped_column(
        _enum(FileVisibility, "file_visibility"), nullable=False, default=FileVisibility.PRIVATE
    )
    scan_status: Mapped[FileScanStatus] = mapped_column(
        _enum(FileScanStatus, "file_scan_status"), nullable=False, default=FileScanStatus.PENDING
    )
    lifecycle_status: Mapped[FileLifecycleStatus] = mapped_column(
        _enum(FileLifecycleStatus, "file_lifecycle_status"),
        nullable=False,
        default=FileLifecycleStatus.ACTIVE,
    )
    retention_until: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)


class FileAccessLog(IdMixin, TimestampMixin, Base):
    """文件访问审计（下载/删除/完成确认），只追加不修改。"""

    __tablename__ = "file_access_logs"
    __table_args__ = (Index("ix_file_access_logs_file_created", "file_object_id", "created_at"),)

    file_object_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("file_objects.id", ondelete="CASCADE"), nullable=False
    )
    actor_user_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    result: Mapped[str] = mapped_column(String(16), nullable=False, default="allowed")
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

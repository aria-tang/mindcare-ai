"""站内通知 ORM 模型（V2.3 §4.10 / §5.5 / §14.7.3 / 阶段 10）。

存储职责：
  - `notifications`：站内通知本体与已读状态，`(user_id, dedupe_key)` 唯一保证去重；
  - `notification_preferences`：站内/外部渠道开关与摘要频率（外部渠道阶段 10 未接入）。

约束：
  - 通知正文只能是隐私友好文案，不落用户原文与内部风险等级；
  - 本模块不判断「是否应该关怀」，只投递 Care 已批准的内容。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.mysql import BIGINT, CHAR, DATETIME, TEXT
from sqlalchemy.orm import Mapped, mapped_column

from mindcare.infrastructure.db.base import Base, IdMixin, TimestampMixin
from mindcare.modules.notification.domain.enums import (
    DigestFrequency,
    NotificationStatus,
    NotificationType,
)


def _enum(py_enum: type, name: str) -> Enum:
    return Enum(
        py_enum,
        name=name,
        native_enum=True,
        values_callable=lambda e: [member.value for member in e],
    )


class Notification(IdMixin, TimestampMixin, Base):
    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint("user_id", "dedupe_key", name="uq_notifications_user_dedupe"),
        Index("ix_notifications_user_status_created", "user_id", "status", "created_at"),
        Index("ix_notifications_expiry", "expires_at"),
    )

    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    notification_type: Mapped[NotificationType] = mapped_column(
        _enum(NotificationType, "notification_type"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    body: Mapped[str | None] = mapped_column(TEXT, nullable=True)
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    source_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source_public_id: Mapped[str | None] = mapped_column(CHAR(36), nullable=True)
    status: Mapped[NotificationStatus] = mapped_column(
        _enum(NotificationStatus, "notification_status"),
        nullable=False,
        default=NotificationStatus.UNREAD,
    )
    read_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    dedupe_key: Mapped[str | None] = mapped_column(String(64), nullable=True)


class NotificationPreference(IdMixin, TimestampMixin, Base):
    """渠道偏好：外部渠道未接入，启用外部投递需在阶段 12 完成渠道授权后开放。"""

    __tablename__ = "notification_preferences"
    __table_args__ = (UniqueConstraint("user_id", name="uq_notification_preferences_user"),)

    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    in_app_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    email_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    push_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    digest_frequency: Mapped[DigestFrequency] = mapped_column(
        _enum(DigestFrequency, "notification_digest_frequency"),
        nullable=False,
        default=DigestFrequency.OFF,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

"""站内通知应用服务（V2.3 §4.10 / §12.3.9 / 阶段 10）。

职责：
  - 去重创建通知（`(user_id, dedupe_key)` 唯一），重复调用返回既有记录；
  - 列表 / 详情 / 已读 / 全部已读 / 未读数，均以当前用户作用域查询；
  - 渠道偏好读写：外部渠道在阶段 10 未接入，启用即拒绝，避免「假开通」。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mindcare.core.logging import get_logger
from mindcare.modules.identity.infrastructure.repository import NotFoundError
from mindcare.modules.notification.domain.enums import (
    DigestFrequency,
    NotificationStatus,
    NotificationType,
)
from mindcare.modules.notification.infrastructure.models import (
    Notification,
    NotificationPreference,
)

log = get_logger("notification.service")

DEFAULT_EXPIRY_DAYS = 7


class NotificationError(ValueError):
    """通知域错误基类。"""

    code = "notification_error"


class NotificationPreferenceInvalid(NotificationError):
    code = "notification_preference_invalid"


class NotificationChannelUnavailable(NotificationError):
    code = "notification_channel_unavailable"


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def ensure_preferences(session: Session, user_id: int) -> NotificationPreference:
    row = session.scalar(
        select(NotificationPreference).where(NotificationPreference.user_id == user_id)
    )
    if row is None:
        row = NotificationPreference(
            user_id=user_id,
            in_app_enabled=True,
            email_enabled=False,
            push_enabled=False,
            digest_frequency=DigestFrequency.OFF,
            version=1,
        )
        session.add(row)
        session.flush()
    return row


def update_preferences(
    session: Session,
    user_id: int,
    *,
    in_app_enabled: bool | None = None,
    email_enabled: bool | None = None,
    push_enabled: bool | None = None,
    digest_frequency: DigestFrequency | str | None = None,
) -> NotificationPreference:
    row = ensure_preferences(session, user_id)
    # 外部渠道尚未接入，且需渠道授权与验证，不能仅在偏好里开启（§12.3.9）。
    if email_enabled:
        raise NotificationChannelUnavailable("邮件渠道尚未接入，暂不能开启外部投递")
    if push_enabled:
        raise NotificationChannelUnavailable("推送渠道尚未接入，暂不能开启外部投递")
    if in_app_enabled is not None:
        row.in_app_enabled = in_app_enabled
    if email_enabled is not None:
        row.email_enabled = False
    if push_enabled is not None:
        row.push_enabled = False
    if digest_frequency is not None:
        row.digest_frequency = DigestFrequency(digest_frequency)
    row.version += 1
    session.flush()
    return row


def create_or_get(
    session: Session,
    *,
    user_id: int,
    notification_type: NotificationType | str,
    title: str,
    body: str | None = None,
    payload: dict | None = None,
    source_type: str | None = None,
    source_public_id: str | None = None,
    dedupe_key: str | None = None,
    expires_at: datetime | None = None,
) -> tuple[Notification, bool]:
    """去重创建通知；返回 (记录, 是否新建)。"""
    if dedupe_key:
        existing = session.scalar(
            select(Notification).where(
                Notification.user_id == user_id,
                Notification.dedupe_key == dedupe_key,
            )
        )
        if existing is not None:
            return existing, False

    row = Notification(
        user_id=user_id,
        notification_type=NotificationType(notification_type),
        title=title,
        body=body,
        payload=payload,
        source_type=source_type,
        source_public_id=source_public_id,
        status=NotificationStatus.UNREAD,
        dedupe_key=dedupe_key,
        expires_at=expires_at or (utcnow() + timedelta(days=DEFAULT_EXPIRY_DAYS)),
    )
    session.add(row)
    session.flush()
    log.info(
        "notification.created",
        user_id=user_id,
        notification_id=row.public_id,
        notification_type=row.notification_type.value,
    )
    return row, True


def list_notifications(
    session: Session,
    user_id: int,
    *,
    notification_type: NotificationType | str | None = None,
    unread_only: bool = False,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[Notification], int]:
    conditions = [Notification.user_id == user_id]
    if notification_type is not None:
        conditions.append(Notification.notification_type == NotificationType(notification_type))
    if unread_only:
        conditions.append(Notification.status == NotificationStatus.UNREAD)

    total = session.scalar(select(func.count()).select_from(Notification).where(*conditions))
    rows = list(
        session.scalars(
            select(Notification)
            .where(*conditions)
            .order_by(Notification.created_at.desc(), Notification.id.desc())
            .limit(limit)
            .offset(offset)
        ).all()
    )
    return rows, int(total or 0)


def get_notification(session: Session, user_id: int, public_id: str) -> Notification:
    row = session.scalar(
        select(Notification).where(
            Notification.public_id == public_id,
            Notification.user_id == user_id,
        )
    )
    if row is None:
        # 不区分「不存在」与「不属于当前用户」，避免横向探测。
        raise NotFoundError("通知不存在")
    return row


def mark_read(session: Session, user_id: int, public_id: str) -> Notification:
    """标记已读；重复调用幂等（保留首次已读时间）。"""
    row = get_notification(session, user_id, public_id)
    if row.status != NotificationStatus.READ:
        row.status = NotificationStatus.READ
        row.read_at = utcnow()
        session.flush()
    return row


def mark_all_read(session: Session, user_id: int) -> int:
    rows = list(
        session.scalars(
            select(Notification).where(
                Notification.user_id == user_id,
                Notification.status == NotificationStatus.UNREAD,
            )
        ).all()
    )
    now = utcnow()
    for row in rows:
        row.status = NotificationStatus.READ
        row.read_at = now
    session.flush()
    return len(rows)


def unread_count(session: Session, user_id: int) -> int:
    value = session.scalar(
        select(func.count())
        .select_from(Notification)
        .where(
            Notification.user_id == user_id,
            Notification.status == NotificationStatus.UNREAD,
        )
    )
    return int(value or 0)

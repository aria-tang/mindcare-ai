"""站内通知域枚举（V2.3 §4.10 / §12.3.9 / 阶段 10）。

Notification 只负责「已获准内容」的投递与已读状态，不自行推断关怀需求。
"""

from __future__ import annotations

from enum import StrEnum


class NotificationType(StrEnum):
    CARE_REMINDER = "care_reminder"
    CARE_SAFETY_SUPPORT = "care_safety_support"
    SYSTEM = "system"


class NotificationStatus(StrEnum):
    UNREAD = "unread"
    READ = "read"


class NotificationChannel(StrEnum):
    """渠道：阶段 10 只落地站内；外部渠道需单独授权与验证。"""

    IN_APP = "in_app"
    EMAIL = "email"
    PUSH = "push"


class DigestFrequency(StrEnum):
    OFF = "off"
    DAILY = "daily"
    WEEKLY = "weekly"

"""身份模块枚举。

对齐总文档 §3.3：
  - 前台用户（users）与后台账号（admin_users）分表、分 token
  - 授权撤回保留历史记录，不物理删除
"""

from __future__ import annotations

from enum import StrEnum


class UserStatus(StrEnum):
    ACTIVE = "active"
    SUSPENDED = "suspended"
    DELETED = "deleted"


class IdentityType(StrEnum):
    PHONE = "phone"
    EMAIL = "email"
    WECHAT = "wechat"
    ANONYMOUS_DEVICE = "anonymous_device"


class AdminRole(StrEnum):
    SUPER_ADMIN = "super_admin"
    OPS = "ops"
    CONTENT_REVIEWER = "content_reviewer"
    SAFETY_REVIEWER = "safety_reviewer"
    AUDITOR = "auditor"
    READONLY = "readonly"


class AdminStatus(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"


class ConsentType(StrEnum):
    PRIVACY_POLICY = "privacy_policy"
    TERMS_OF_SERVICE = "terms_of_service"
    SENSITIVE_DATA_PROCESSING = "sensitive_data_processing"
    AI_DISCLAIMER = "ai_disclaimer"
    MARKETING = "marketing"
    RESEARCH_REUSE = "research_reuse"


class ConsentAction(StrEnum):
    GRANT = "grant"
    WITHDRAW = "withdraw"


class RevokeReason(StrEnum):
    LOGOUT = "logout"
    LOGOUT_ALL = "logout_all"
    ROTATED = "rotated"
    REUSE_DETECTED = "reuse_detected"
    PASSWORD_CHANGED = "password_changed"
    ADMIN_REVOKED = "admin_revoked"
    EXPIRED = "expired"


class SessionStatus(StrEnum):
    """auth_sessions.status（V2.3 §14.2.2）。"""

    ACTIVE = "active"
    REVOKED = "revoked"
    EXPIRED = "expired"

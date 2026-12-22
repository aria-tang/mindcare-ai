"""管理后台治理策略：高危操作、二次确认、脱敏与快照最小化。

依据 V2.3 §8.3（禁止把完整私密对话写入日志）、§17.18（管理员访问心理内容须有
明确理由与审计）、§18.1（审计日志不得复制完整心理对话）与阶段 11 验收：
  - 高危管理操作必须二次确认（一次性短时效令牌）；
  - 审计快照只保留元数据，敏感正文与凭据在写入前被剔除；
  - 后台列表中的登录标识统一脱敏。
"""

from __future__ import annotations

from typing import Any

# 需要二次确认的高危动作（其余管理写操作按普通审计处理）
CONFIRM_REQUIRED_ACTIONS: frozenset[str] = frozenset(
    {
        "user.disable",
        "admin.create",
        "admin.role_change",
        "admin.disable",
        "config.activate",
        "config.rollback",
    }
)

# 二次确认令牌有效期（秒）：足够完成一次人工核对，又不至于长期可重放
CONFIRM_TTL_SECONDS = 300

# 审计快照剔除键：正文、凭据与可直接识别个人的原始标识
_PRIVATE_KEYS: frozenset[str] = frozenset(
    {
        "access_token",
        "body",
        "content",
        "content_json",
        "content_text",
        "identifier",
        "message",
        "password",
        "password_hash",
        "prompt_template",
        "refresh_token",
        "summary",
        "text",
        "title",
        "token",
    }
)


class AdminDomainError(RuntimeError):
    """管理后台领域错误基类；路由按 code 映射 422。"""

    code = "admin_error"


class ConfirmationRequired(AdminDomainError):
    code = "confirmation_required"


class ConfirmationInvalid(AdminDomainError):
    code = "confirmation_invalid"


class ConfirmationExpired(AdminDomainError):
    code = "confirmation_expired"


class InvalidAdminOperation(AdminDomainError):
    code = "invalid_admin_operation"


class DuplicateConfigVersion(AdminDomainError):
    code = "config_version_exists"


class UnknownConfigKey(AdminDomainError):
    code = "unknown_config_key"


class ConfigVersionNotFound(AdminDomainError):
    code = "config_version_not_found"


def requires_confirmation(action: str) -> bool:
    return action in CONFIRM_REQUIRED_ACTIONS


def mask_identifier(identity_type: str, identifier: str) -> str:
    """登录标识脱敏：后台可见"是否同一账号"，但不应拿到完整联系方式。"""
    value = (identifier or "").strip()
    if not value:
        return ""
    if identity_type == "phone":
        if len(value) >= 7:
            return f"{value[:3]}****{value[-4:]}"
        return "****"
    if identity_type == "email" and "@" in value:
        local, _, domain = value.partition("@")
        head = local[:1] or "*"
        return f"{head}***@{domain}"
    if len(value) > 4:
        return f"{value[:2]}***{value[-2:]}"
    return "***"


def safe_snapshot(value: Any, *, max_string: int = 120) -> Any:
    """构造可写入审计的最小快照：剔除正文/凭据键并截断长字符串。"""
    if isinstance(value, dict):
        return {
            str(key): safe_snapshot(item, max_string=max_string)
            for key, item in value.items()
            if str(key).lower() not in _PRIVATE_KEYS
        }
    if isinstance(value, (list, tuple)):
        return [safe_snapshot(item, max_string=max_string) for item in value][:20]
    if isinstance(value, str):
        return value if len(value) <= max_string else value[:max_string] + "…"
    return value

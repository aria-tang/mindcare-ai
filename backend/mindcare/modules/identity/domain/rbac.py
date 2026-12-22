"""RBAC 权限矩阵。

总文档 §3.4：后台角色 6 类，权限点最小化；Safety/Consent/RBAC 不能被模型输出覆盖。
"""

from __future__ import annotations

from enum import StrEnum

from mindcare.modules.identity.domain.enums import AdminRole


class Permission(StrEnum):
    DASHBOARD_READ = "dashboard:read"
    USER_READ = "admin:user:read"
    USER_MANAGE = "admin:user:manage"
    CONVERSATION_READ = "admin:conversation:read"
    FEEDBACK_READ = "admin:feedback:read"
    KNOWLEDGE_READ = "admin:knowledge:read"
    KNOWLEDGE_WRITE = "admin:knowledge:write"
    TOOLS_READ = "admin:tools:read"
    TOOLS_WRITE = "admin:tools:write"
    SAFETY_READ = "admin:safety:read"
    SAFETY_WRITE = "admin:safety:write"
    AUDIT_READ = "admin:audit:read"
    SYSTEM_CONFIG_READ = "admin:system:read"
    SYSTEM_CONFIG_WRITE = "admin:system:write"


_READONLY: set[Permission] = {
    Permission.DASHBOARD_READ,
    Permission.USER_READ,
    Permission.CONVERSATION_READ,
    Permission.FEEDBACK_READ,
    Permission.KNOWLEDGE_READ,
    Permission.TOOLS_READ,
    Permission.SAFETY_READ,
    Permission.AUDIT_READ,
    Permission.SYSTEM_CONFIG_READ,
}

ROLE_PERMISSIONS: dict[AdminRole, set[Permission]] = {
    AdminRole.SUPER_ADMIN: set(Permission),
    AdminRole.OPS: _READONLY | {Permission.USER_MANAGE, Permission.SYSTEM_CONFIG_WRITE},
    AdminRole.CONTENT_REVIEWER: _READONLY | {
        Permission.KNOWLEDGE_WRITE,
        Permission.TOOLS_WRITE,
    },
    AdminRole.SAFETY_REVIEWER: _READONLY | {Permission.SAFETY_WRITE},
    AdminRole.AUDITOR: _READONLY,
    AdminRole.READONLY: {Permission.DASHBOARD_READ, Permission.USER_READ},
}


def permissions_for(role: AdminRole | str) -> set[Permission]:
    try:
        role_enum = AdminRole(role)
    except ValueError:
        return set()
    return ROLE_PERMISSIONS.get(role_enum, set())


def has_permission(role: AdminRole | str, permission: Permission) -> bool:
    return permission in permissions_for(role)

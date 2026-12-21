"""RBAC 权限矩阵测试。"""

from __future__ import annotations

from mindcare.modules.identity.domain.enums import AdminRole
from mindcare.modules.identity.domain.rbac import Permission, has_permission, permissions_for


def test_super_admin_has_all() -> None:
    assert permissions_for(AdminRole.SUPER_ADMIN) == set(Permission)


def test_ops_can_manage_users_but_not_safety_write() -> None:
    assert has_permission(AdminRole.OPS, Permission.USER_MANAGE)
    assert not has_permission(AdminRole.OPS, Permission.SAFETY_WRITE)


def test_content_reviewer_only_knowledge_write() -> None:
    assert has_permission(AdminRole.CONTENT_REVIEWER, Permission.KNOWLEDGE_WRITE)
    assert not has_permission(AdminRole.CONTENT_REVIEWER, Permission.USER_MANAGE)


def test_safety_reviewer_scope() -> None:
    assert has_permission(AdminRole.SAFETY_REVIEWER, Permission.SAFETY_WRITE)
    assert not has_permission(AdminRole.SAFETY_REVIEWER, Permission.KNOWLEDGE_WRITE)


def test_readonly_and_unknown_role() -> None:
    assert has_permission(AdminRole.READONLY, Permission.DASHBOARD_READ)
    assert not has_permission(AdminRole.READONLY, Permission.USER_MANAGE)
    assert permissions_for("not-a-role") == set()

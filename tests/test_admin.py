"""阶段 11 集成测试：管理后台（用户/权限、配置版本、审计、监控、隐私边界）。

覆盖验收点：
  - RBAC 在后端强制执行，权限拒绝写审计；
  - 高危操作（停用用户、账号变更、配置激活/回滚）需要二次确认，令牌一次性；
  - 管理员默认不能查看完整私密对话（正文端点固定拒绝并留痕）；
  - 配置版本可追踪、可回滚，并可与运行时生效值对账（drift）；
  - 任务状态与运行监控可查。

只需要 MySQL；服务不可用时整体跳过。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest
from apps.api.main import app
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text

from mindcare.infrastructure.db.session import SessionLocal, engine
from mindcare.modules.admin.application import users as users_service
from mindcare.modules.admin.domain.policy import InvalidAdminOperation
from mindcare.modules.admin.infrastructure.models import (
    AdminAuditLog,
    AdminConfigVersion,
    AdminConfirmation,
)
from mindcare.modules.conversation.domain.enums import MessageRole
from mindcare.modules.conversation.infrastructure.models import Conversation, Message
from mindcare.modules.identity.domain.enums import AdminRole, AdminStatus
from mindcare.modules.identity.domain.password import hash_password
from mindcare.modules.identity.infrastructure.models import (
    AdminRefreshToken,
    AdminUser,
    AuthSession,
    RefreshToken,
    User,
    UserIdentity,
)


def _db_ready() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001
        return False


pytestmark = pytest.mark.skipif(not _db_ready(), reason="MySQL 未就绪，跳过管理后台集成测试")

client = TestClient(app)
PASSWORD = "Str0ng!Passw0rd"


def _data(resp) -> dict:
    body = resp.json()
    assert "meta" in body, body
    return body.get("data")


def _error_code(resp) -> str:
    body = resp.json()
    return body["error"]["code"]


@dataclass
class AdminEnv:
    suffix: str
    super_headers: dict[str, str]
    readonly_headers: dict[str, str]
    ops_headers: dict[str, str]
    admin_ids: list[int] = field(default_factory=list)
    admin_public_ids: dict[str, str] = field(default_factory=dict)
    user_ids: list[int] = field(default_factory=list)
    config_versions: dict[str, str] = field(default_factory=dict)

    def confirm(
        self,
        action: str,
        resource_type: str,
        resource_public_id: str | None = None,
        payload: dict | None = None,
        *,
        headers: dict[str, str] | None = None,
    ) -> str:
        resp = client.post(
            "/api/v1/admin/confirmations",
            headers=headers or self.super_headers,
            json={
                "action": action,
                "resource_type": resource_type,
                "resource_public_id": resource_public_id,
                "payload": payload,
            },
        )
        assert resp.status_code == 201, resp.text
        return _data(resp)["token"]

    def register_user(self) -> tuple[dict[str, str], int]:
        identifier = f"139{self.suffix[:8]}{len(self.user_ids):02d}"
        resp = client.post(
            "/api/v1/auth/register",
            json={"identifier": identifier, "password": PASSWORD},
        )
        assert resp.status_code == 201, resp.text
        headers = {"Authorization": f"Bearer {_data(resp)['access_token']}"}
        with SessionLocal() as session:
            identity = session.scalar(
                select(UserIdentity).where(UserIdentity.identifier == identifier)
            )
            assert identity is not None
            user_id = identity.user_id
        self.user_ids.append(user_id)
        return headers, user_id


@pytest.fixture
def env():
    suffix = __import__("uuid").uuid4().hex[:10]
    rows = {
        "super": AdminRole.SUPER_ADMIN,
        "readonly": AdminRole.READONLY,
        "ops": AdminRole.OPS,
    }
    with SessionLocal() as session:
        created: dict[str, AdminUser] = {}
        for name, role in rows.items():
            row = AdminUser(
                username=f"admin_{name}_{suffix}",
                display_name=f"{name} 管理员",
                password_hash=hash_password(PASSWORD),
                role=role,
                status=AdminStatus.ACTIVE,
                must_change_password=False,
            )
            session.add(row)
            created[name] = row
        session.commit()
        admin_ids = [row.id for row in created.values()]
        public_ids = {name: row.public_id for name, row in created.items()}

    def _login(username: str) -> dict[str, str]:
        resp = client.post(
            "/api/v1/admin/auth/login", json={"username": username, "password": PASSWORD}
        )
        assert resp.status_code == 200, resp.text
        return {"Authorization": f"Bearer {_data(resp)['access_token']}"}

    state = AdminEnv(
        suffix=suffix,
        super_headers=_login(f"admin_super_{suffix}"),
        readonly_headers=_login(f"admin_readonly_{suffix}"),
        ops_headers=_login(f"admin_ops_{suffix}"),
        admin_ids=admin_ids,
        admin_public_ids=public_ids,
    )
    yield state

    with SessionLocal() as session:
        session.execute(
            delete(AdminAuditLog).where(
                (AdminAuditLog.actor_admin_id.in_(admin_ids))
                | (AdminAuditLog.subject_user_id.in_(state.user_ids or [0]))
            )
        )
        session.execute(
            delete(AdminConfirmation).where(AdminConfirmation.admin_user_id.in_(admin_ids))
        )
        session.execute(
            delete(AdminConfigVersion).where(
                AdminConfigVersion.created_by_admin_id.in_(admin_ids)
            )
        )
        if state.user_ids:
            identity_ids = select(UserIdentity.id).where(UserIdentity.user_id.in_(state.user_ids))
            session.execute(delete(RefreshToken).where(RefreshToken.identity_id.in_(identity_ids)))
            session.execute(delete(Conversation).where(Conversation.user_id.in_(state.user_ids)))
            session.execute(delete(AuthSession).where(AuthSession.user_id.in_(state.user_ids)))
            session.execute(delete(UserIdentity).where(UserIdentity.user_id.in_(state.user_ids)))
            session.execute(delete(User).where(User.id.in_(state.user_ids)))
        session.execute(delete(AdminRefreshToken).where(AdminRefreshToken.admin_user_id.in_(admin_ids)))
        session.execute(delete(AdminUser).where(AdminUser.id.in_(admin_ids)))
        session.commit()


def test_rbac_enforced_and_denial_audited(env: AdminEnv) -> None:
    denied = client.get("/api/v1/admin/configs", headers=env.readonly_headers)
    assert denied.status_code == 403, denied.text
    assert _error_code(denied) == "forbidden"

    denied_write = client.get("/api/v1/admin/users", headers={"Authorization": "Bearer none"})
    assert denied_write.status_code == 401

    logs = client.get(
        "/api/v1/admin/audit-logs",
        headers=env.super_headers,
        params={"action": "permission.denied", "limit": 20},
    )
    assert logs.status_code == 200, logs.text
    items = _data(logs)["items"]
    assert any(
        item["resource_id"] == "admin:system:read" and item["result"] == "denied"
        for item in items
    ), items


def test_user_disable_requires_confirmation_and_revokes_sessions(env: AdminEnv) -> None:
    user_headers, user_id = env.register_user()
    detail = client.get(
        f"/api/v1/admin/users/{_user_public_id(user_id)}", headers=env.super_headers
    )
    assert detail.status_code == 200, detail.text
    public_id = _data(detail)["user"]["id"]

    missing = client.post(
        f"/api/v1/admin/users/{public_id}/disable", headers=env.super_headers
    )
    assert missing.status_code == 422, missing.text
    assert _error_code(missing) == "confirmation_required"

    token = env.confirm("user.disable", "user", public_id, {"user_id": public_id})
    ok = client.post(
        f"/api/v1/admin/users/{public_id}/disable",
        headers={**env.super_headers, "X-Confirm-Token": token},
    )
    assert ok.status_code == 200, ok.text
    assert _data(ok)["status"] == "suspended"

    # 停用后该用户既有会话立即失效
    me = client.get("/api/v1/me", headers=user_headers)
    assert me.status_code == 401, me.text

    # 令牌一次性：重复使用被拒绝
    reuse = client.post(
        f"/api/v1/admin/users/{public_id}/disable",
        headers={**env.super_headers, "X-Confirm-Token": token},
    )
    assert reuse.status_code == 422, reuse.text
    assert _error_code(reuse) == "confirmation_invalid"

    enabled = client.post(
        f"/api/v1/admin/users/{public_id}/enable", headers=env.super_headers
    )
    assert enabled.status_code == 200, enabled.text
    assert _data(enabled)["status"] == "active"

    logs = client.get(
        "/api/v1/admin/audit-logs",
        headers=env.super_headers,
        params={"action": "user.disable", "limit": 20},
    )
    items = _data(logs)["items"]
    assert any(item["resource_id"] == public_id for item in items), items


def test_admin_account_guards_and_safety_config_permission(env: AdminEnv) -> None:
    username = f"new_admin_{env.suffix}"
    token = env.confirm(
        "admin.create",
        "admin_user",
        None,
        {"username": username, "role": "ops"},
    )
    created = client.post(
        "/api/v1/admin/admins",
        headers={**env.super_headers, "X-Confirm-Token": token},
        json={
            "username": username,
            "display_name": "新运营",
            "role": "ops",
            "password": "An0ther!Passw0rd",
        },
    )
    assert created.status_code == 201, created.text
    data = _data(created)
    assert data["role"] == "ops"
    assert data["must_change_password"] is True
    env.admin_ids.append(_admin_internal_id(data["id"]))

    self_token = env.confirm(
        "admin.role_change", "admin_user", env.admin_public_ids["super"], {"role": "ops"}
    )
    self_change = client.patch(
        f"/api/v1/admin/admins/{env.admin_public_ids['super']}",
        headers={**env.super_headers, "X-Confirm-Token": self_token},
        json={"role": "ops"},
    )
    assert self_change.status_code == 422, self_change.text
    assert _error_code(self_change) == "invalid_admin_operation"

    self_token = env.confirm(
        "admin.disable",
        "admin_user",
        env.admin_public_ids["super"],
        {"admin_id": env.admin_public_ids["super"]},
    )
    self_disable = client.post(
        f"/api/v1/admin/admins/{env.admin_public_ids['super']}/disable",
        headers={**env.super_headers, "X-Confirm-Token": self_token},
    )
    assert self_disable.status_code == 422, self_disable.text
    assert _error_code(self_disable) == "invalid_admin_operation"

    # 角色变更对非超管账号可用（审计留痕）
    change_token = env.confirm(
        "admin.role_change",
        "admin_user",
        data["id"],
        {"role": "readonly"},
    )
    changed = client.patch(
        f"/api/v1/admin/admins/{data['id']}",
        headers={**env.super_headers, "X-Confirm-Token": change_token},
        json={"role": "readonly"},
    )
    assert changed.status_code == 200, changed.text
    assert _data(changed)["role"] == "readonly"

    # Safety 规则版本需要 Safety 写权限：ops 有系统配置写权限但仍被拒绝
    safety = client.post(
        "/api/v1/admin/configs/safety_rules/mindcare-safety/versions",
        headers=env.ops_headers,
        json={"version": f"{env.suffix}-s1", "content": {"version": "v1"}},
    )
    assert safety.status_code == 403, safety.text
    assert _error_code(safety) == "forbidden"


def test_last_super_admin_cannot_be_demoted(env: AdminEnv) -> None:
    """服务层保护：不允许把最后一名启用中的超级管理员降级（事务内构造，不落库）。"""
    with SessionLocal() as session:
        actor = session.scalar(
            select(AdminUser).where(AdminUser.public_id == env.admin_public_ids["super"])
        )
        target = session.scalar(
            select(AdminUser).where(AdminUser.public_id == env.admin_public_ids["ops"])
        )
        assert actor is not None and target is not None
        for row in session.scalars(
            select(AdminUser).where(AdminUser.role == AdminRole.SUPER_ADMIN)
        ).all():
            row.role = AdminRole.OPS
        target.role = AdminRole.SUPER_ADMIN
        session.flush()
        with pytest.raises(InvalidAdminOperation):
            users_service.update_admin_role(
                session, actor=actor, target=target, role=AdminRole.READONLY
            )
        session.rollback()


def test_config_versions_traceable_and_rollback(env: AdminEnv) -> None:
    catalog = client.get("/api/v1/admin/configs", headers=env.super_headers)
    assert catalog.status_code == 200, catalog.text
    entries = _data(catalog)["items"]
    model = next(item for item in entries if item["config_type"] == "model_profile")
    assert model["runtime"]["provider"] == "stub"

    base = f"/api/v1/admin/configs/model_profile/{model['config_key']}"
    runtime = model["runtime"]
    v1 = f"{env.suffix}-v1"
    v2 = f"{env.suffix}-v2"
    match_runtime = {
        "provider": runtime["provider"],
        "model_name": runtime["model_name"],
        "model_version": runtime["model_version"],
    }
    for version, content in (
        (v1, dict(match_runtime)),
        (v2, {**match_runtime, "model_name": f"{runtime['model_name']}-next"}),
    ):
        resp = client.post(
            f"{base}/versions",
            headers=env.super_headers,
            json={"version": version, "content": content, "change_summary": "测试版本"},
        )
        assert resp.status_code == 201, resp.text
        assert _data(resp)["status"] == "draft"

    token = env.confirm(
        "config.activate", "config", f"model_profile:{model['config_key']}", {"version": v1}
    )
    activated = client.post(
        f"{base}/versions/{v1}/activate",
        headers={**env.super_headers, "X-Confirm-Token": token},
    )
    assert activated.status_code == 200, activated.text
    assert _data(activated)["status"] == "active"

    detail = client.get(base, headers=env.super_headers)
    assert _data(detail)["active_version"] == v1
    assert _data(detail)["drift"] is False

    token = env.confirm(
        "config.activate", "config", f"model_profile:{model['config_key']}", {"version": v2}
    )
    assert (
        client.post(
            f"{base}/versions/{v2}/activate",
            headers={**env.super_headers, "X-Confirm-Token": token},
        ).status_code
        == 200
    )
    drifted = client.get(base, headers=env.super_headers)
    assert _data(drifted)["drift"] is True

    rollback_token = env.confirm(
        "config.rollback",
        "config",
        f"model_profile:{model['config_key']}",
        {"target_version": None},
    )
    rolled = client.post(
        f"{base}/rollback",
        headers={**env.super_headers, "X-Confirm-Token": rollback_token},
        json={},
    )
    assert rolled.status_code == 200, rolled.text
    assert _data(rolled)["version"] == v1
    assert _data(rolled)["rollback_of_version"] == v2

    final = client.get(base, headers=env.super_headers)
    assert _data(final)["active_version"] == v1
    assert _data(final)["drift"] is False
    versions = {item["version"]: item for item in _data(final)["versions"]}
    assert versions[v2]["status"] == "archived"

    logs = client.get(
        "/api/v1/admin/audit-logs",
        headers=env.super_headers,
        params={"action": "config.rollback", "limit": 20},
    )
    assert any(
        item["after"] and item["after"].get("rollback_of_version") == v2
        for item in _data(logs)["items"]
    )


def test_admin_cannot_read_private_conversation(env: AdminEnv) -> None:
    _, user_id = env.register_user()
    with SessionLocal() as session:
        conversation = Conversation(user_id=user_id, title="工作压力")
        session.add(conversation)
        session.flush()
        session.add(
            Message(
                conversation_id=conversation.id,
                user_id=user_id,
                role=MessageRole.USER,
                content_text="我今天非常难过，觉得自己撑不下去了",
                sequence=1,
            )
        )
        session.commit()
        conversation_public_id = conversation.public_id

    listing = client.get("/api/v1/admin/conversations", headers=env.super_headers)
    assert listing.status_code == 200, listing.text
    assert any(item["id"] == conversation_public_id for item in _data(listing)["items"])

    detail = client.get(
        f"/api/v1/admin/conversations/{conversation_public_id}", headers=env.super_headers
    )
    assert detail.status_code == 200, detail.text
    assert _data(detail)["conversation"]["message_count"] == 1

    content = client.get(
        f"/api/v1/admin/conversations/{conversation_public_id}/messages",
        headers=env.super_headers,
    )
    assert content.status_code == 403, content.text
    assert _error_code(content) == "conversation_content_restricted"
    assert "非常难过" not in content.text

    logs = client.get(
        "/api/v1/admin/audit-logs",
        headers=env.super_headers,
        params={"action": "conversation.content_denied", "limit": 20},
    )
    items = _data(logs)["items"]
    assert any(item["resource_id"] == conversation_public_id for item in items), items
    assert all("非常难过" not in str(item) for item in items)


def test_monitoring_and_task_status(env: AdminEnv) -> None:
    overview = client.get("/api/v1/admin/monitoring/overview", headers=env.super_headers)
    assert overview.status_code == 200, overview.text
    data = _data(overview)
    for key in ("users", "admins", "conversations", "safety_events_24h", "model_calls_24h"):
        assert key in data
    assert data["users"]["total"] >= 1
    assert data["window_hours"] == 24

    tasks = client.get(
        "/api/v1/admin/tasks",
        headers=env.super_headers,
        params={"source": "outbox", "limit": 10},
    )
    assert tasks.status_code == 200, tasks.text
    assert isinstance(_data(tasks)["items"], list)

    summary = client.get("/api/v1/admin/tasks/summary", headers=env.super_headers)
    assert summary.status_code == 200, summary.text
    for key in ("outbox", "care", "knowledge"):
        assert key in _data(summary)


def _user_public_id(internal_id: int) -> str:
    with SessionLocal() as session:
        user = session.get(User, internal_id)
        assert user is not None
        return user.public_id


def _admin_internal_id(public_id: str) -> int:
    with SessionLocal() as session:
        row = session.scalar(select(AdminUser).where(AdminUser.public_id == public_id))
        assert row is not None
        return row.id

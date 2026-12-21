"""Step 5 端到端接口测试：注册/登录/会话/刷新轮换/复用检测/越权/文件上传。

覆盖：
  - 统一响应封装 {data, meta} / {error, meta}
  - auth_sessions 会话列表、单会话撤销、全部下线即刻生效
  - 文件上传意图 -> 直传 MinIO -> 完成确认 -> 下载 -> 删除

需要 MySQL 与 MinIO 可用，否则跳过。
"""

from __future__ import annotations

import httpx
import pytest
from apps.api.main import app
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from mindcare.infrastructure.db.session import SessionLocal, engine
from mindcare.modules.files.infrastructure.models import FileObject, FileScanStatus
from mindcare.modules.files.infrastructure.storage import get_client
from mindcare.modules.identity.domain.enums import AdminRole, AdminStatus
from mindcare.modules.identity.domain.password import hash_password
from mindcare.modules.identity.infrastructure.models import AdminUser, User, UserIdentity
from mindcare.shared.utils.ids import new_uuid

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def _infra_ready() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        get_client().bucket_exists("mindcare-uploads")
        return True
    except Exception:  # noqa: BLE001
        return False


pytestmark = pytest.mark.skipif(not _infra_ready(), reason="MySQL/MinIO 未就绪，跳过接口测试")

client = TestClient(app)


def _data(resp) -> object:
    body = resp.json()
    assert "meta" in body, body
    assert body["meta"]["request_id"], body
    return body.get("data")


def _error_code(resp) -> str:
    body = resp.json()
    assert "meta" in body, body
    return body["error"]["code"]


@pytest.fixture
def cleanup() -> dict[str, list[str]]:
    created: dict[str, list[str]] = {"identifiers": [], "admins": []}
    yield created
    with SessionLocal() as session:
        for identifier in created["identifiers"]:
            identity = session.scalar(
                select(UserIdentity).where(UserIdentity.identifier == identifier)
            )
            if identity is not None:
                user = session.get(User, identity.user_id)
                if user is not None:
                    session.delete(user)
        for username in created["admins"]:
            admin = session.scalar(select(AdminUser).where(AdminUser.username == username))
            if admin is not None:
                session.delete(admin)
        session.commit()


def _identifier() -> str:
    return f"138{new_uuid()[-12:].replace('-', '')[:8]}"


def _register(identifier: str, password: str = "Str0ng!Passw0rd") -> dict:
    resp = client.post(
        "/api/v1/auth/register", json={"identifier": identifier, "password": password}
    )
    assert resp.status_code == 201, resp.text
    return _data(resp)  # type: ignore[return-value]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_health_not_enveloped() -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"
    assert resp.headers["x-request-id"]


def test_register_login_me(cleanup: dict[str, list[str]]) -> None:
    identifier = _identifier()
    cleanup["identifiers"].append(identifier)
    tokens = _register(identifier)

    me = client.get("/api/v1/me", headers=_auth(tokens["access_token"]))
    assert me.status_code == 200
    assert _data(me)["status"] == "active"

    login = client.post(
        "/api/v1/auth/login", json={"identifier": identifier, "password": "Str0ng!Passw0rd"}
    )
    assert login.status_code == 200

    bad = client.post("/api/v1/auth/login", json={"identifier": identifier, "password": "wrong-pass"})
    assert bad.status_code == 401
    assert _error_code(bad) == "invalid_credentials"


def test_user_token_rejected_on_admin_api(cleanup: dict[str, list[str]]) -> None:
    identifier = _identifier()
    cleanup["identifiers"].append(identifier)
    tokens = _register(identifier)

    resp = client.get("/api/v1/admin/auth/me", headers=_auth(tokens["access_token"]))
    assert resp.status_code == 401
    assert _error_code(resp) == "unauthorized"


def test_refresh_rotation_and_reuse_detection(cleanup: dict[str, list[str]]) -> None:
    identifier = _identifier()
    cleanup["identifiers"].append(identifier)
    tokens = _register(identifier)

    first = client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert first.status_code == 200
    rotated = _data(first)
    assert rotated["refresh_token"] != tokens["refresh_token"]

    reuse = client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert reuse.status_code == 401
    assert _error_code(reuse) == "token_reuse"

    after = client.post("/api/v1/auth/refresh", json={"refresh_token": rotated["refresh_token"]})
    assert after.status_code == 401


def test_sessions_listing_and_logout_all(cleanup: dict[str, list[str]]) -> None:
    identifier = _identifier()
    cleanup["identifiers"].append(identifier)
    first = _register(identifier)
    second = client.post(
        "/api/v1/auth/login", json={"identifier": identifier, "password": "Str0ng!Passw0rd"}
    )
    assert second.status_code == 200

    sessions = client.get("/api/v1/auth/sessions", headers=_auth(first["access_token"]))
    assert sessions.status_code == 200
    items = _data(sessions)
    assert len(items) == 2
    assert sum(1 for item in items if item["current"]) == 1

    # 撤销另一个会话后，其访问令牌立即失效
    other = next(item for item in items if not item["current"])
    revoked = client.delete(
        f"/api/v1/auth/sessions/{other['public_id']}", headers=_auth(first["access_token"])
    )
    assert revoked.status_code == 204
    other_token = _data(second)["access_token"]
    assert client.get("/api/v1/me", headers=_auth(other_token)).status_code == 401

    # 全部下线后当前令牌同样失效
    assert client.post("/api/v1/auth/logout-all", headers=_auth(first["access_token"])).status_code == 204
    after = client.get("/api/v1/me", headers=_auth(first["access_token"]))
    assert after.status_code == 401
    assert _error_code(after) == "unauthorized"


def test_file_upload_intent_flow_and_isolation(cleanup: dict[str, list[str]]) -> None:
    owner_id = _identifier()
    other_id = _identifier()
    cleanup["identifiers"].extend([owner_id, other_id])
    owner = _register(owner_id)
    other = _register(other_id)
    headers = _auth(owner["access_token"])

    limits = client.get("/api/v1/files/limits")
    assert limits.status_code == 200
    limits_data = _data(limits)
    assert limits_data["allowed_extensions"] == ["jpg", "md", "pdf", "png"]
    assert limits_data["server_max_bytes"] == 20 * 1024 * 1024

    intent = client.post(
        "/api/v1/files/upload-intents",
        headers={**headers, "Idempotency-Key": str(new_uuid())},
        json={"filename": "note.png", "size_bytes": len(PNG), "content_type": "image/png"},
    )
    assert intent.status_code == 201, intent.text
    intent_data = _data(intent)
    file_id = intent_data["file"]["public_id"]
    assert intent_data["file"]["scan_status"] == "pending"

    # 未完成确认前不可下载
    not_ready = client.get(f"/api/v1/files/{file_id}/download-url", headers=headers)
    assert not_ready.status_code == 409
    assert _error_code(not_ready) == "file_not_ready"

    upload = intent_data["upload"]
    put = httpx.put(upload["url"], content=PNG, headers={"Content-Type": "image/png"})
    assert put.status_code == 200, put.text

    complete = client.post(f"/api/v1/files/{file_id}/complete", headers=headers)
    assert complete.status_code == 200, complete.text
    assert _data(complete)["scan_status"] == "clean"

    listed = client.get("/api/v1/files", headers=headers)
    assert listed.status_code == 200
    assert any(item["public_id"] == file_id for item in _data(listed))

    url = client.get(f"/api/v1/files/{file_id}/download-url", headers=headers)
    assert url.status_code == 200
    assert _data(url)["url"].startswith("http")

    forbidden = client.get(
        f"/api/v1/files/{file_id}/download-url", headers=_auth(other["access_token"])
    )
    assert forbidden.status_code == 403
    assert _error_code(forbidden) == "forbidden"

    rejected = client.post(
        "/api/v1/files/upload-intents",
        headers={**headers, "Idempotency-Key": str(new_uuid())},
        json={"filename": "bad.exe", "size_bytes": 2, "content_type": "application/octet-stream"},
    )
    assert rejected.status_code == 422
    assert _error_code(rejected) == "upload_rejected"

    removed = client.delete(f"/api/v1/files/{file_id}", headers=headers)
    assert removed.status_code == 204
    assert client.get(f"/api/v1/files/{file_id}/download-url", headers=headers).status_code == 404


def test_scan_rejects_magic_mismatch(cleanup: dict[str, list[str]]) -> None:
    identifier = _identifier()
    cleanup["identifiers"].append(identifier)
    owner = _register(identifier)
    headers = _auth(owner["access_token"])

    fake = b"not-a-png" + b"\x00" * 32
    intent = client.post(
        "/api/v1/files/upload-intents",
        headers={**headers, "Idempotency-Key": str(new_uuid())},
        json={"filename": "fake.png", "size_bytes": len(fake), "content_type": "image/png"},
    )
    assert intent.status_code == 201
    intent_data = _data(intent)
    httpx.put(
        intent_data["upload"]["url"], content=fake, headers={"Content-Type": "image/png"}
    )

    complete = client.post(
        f"/api/v1/files/{intent_data['file']['public_id']}/complete", headers=headers
    )
    assert complete.status_code == 422
    assert _error_code(complete) == "upload_rejected"
    # 扫描失败后记录被置为 rejected/deleted，不再出现在列表
    listed = client.get("/api/v1/files", headers=headers)
    assert all(item["public_id"] != intent_data["file"]["public_id"] for item in _data(listed))


def test_admin_login_and_rbac(cleanup: dict[str, list[str]]) -> None:
    username = f"ops_{new_uuid()[:8]}"
    cleanup["admins"].append(username)
    with SessionLocal() as session:
        session.add(
            AdminUser(
                username=username,
                display_name="运营测试",
                password_hash=hash_password("Adm1n!Secur3"),
                role=AdminRole.OPS,
                status=AdminStatus.ACTIVE,
            )
        )
        session.commit()

    resp = client.post(
        "/api/v1/admin/auth/login", json={"username": username, "password": "Adm1n!Secur3"}
    )
    assert resp.status_code == 200, resp.text
    tokens = _data(resp)

    me = client.get("/api/v1/admin/auth/me", headers=_auth(tokens["access_token"]))
    assert me.status_code == 200
    body = _data(me)
    assert body["role"] == "ops"
    assert "admin:user:manage" in body["permissions"]
    assert "admin:safety:write" not in body["permissions"]

    # 管理员令牌不能用于前台接口
    assert client.get("/api/v1/me", headers=_auth(tokens["access_token"])).status_code == 401


def test_upload_intent_idempotent(cleanup: dict[str, list[str]]) -> None:
    """上传意图幂等：同一 Key + 同一请求体复用 file_id，冲突/缺失/失败补偿各自可辨。"""
    identifier = _identifier()
    cleanup["identifiers"].append(identifier)
    owner = _register(identifier)
    headers = _auth(owner["access_token"])
    key = str(new_uuid())
    body = {"filename": "note.png", "size_bytes": len(PNG), "content_type": "image/png"}

    first = client.post(
        "/api/v1/files/upload-intents", headers={**headers, "Idempotency-Key": key}, json=body
    )
    assert first.status_code == 201, first.text
    first_data = _data(first)

    replay = client.post(
        "/api/v1/files/upload-intents", headers={**headers, "Idempotency-Key": key}, json=body
    )
    assert replay.status_code == 201, replay.text
    replay_data = _data(replay)
    assert replay_data["file"]["public_id"] == first_data["file"]["public_id"]
    assert replay_data["upload"]["url"].startswith("http")

    # 同一 Key 不同请求体 -> 409
    conflict = client.post(
        "/api/v1/files/upload-intents",
        headers={**headers, "Idempotency-Key": key},
        json={**body, "filename": "another.png"},
    )
    assert conflict.status_code == 409
    assert _error_code(conflict) == "idempotency_conflict"

    # 缺 Idempotency-Key -> 400
    missing = client.post("/api/v1/files/upload-intents", headers=headers, json=body)
    assert missing.status_code == 400
    assert _error_code(missing) == "idempotency_key_required"

    # 重放不会产生第二条 pending 记录
    with SessionLocal() as session:
        identity = session.scalar(
            select(UserIdentity).where(UserIdentity.identifier == identifier)
        )
        pending = session.scalar(
            select(func.count())
            .select_from(FileObject)
            .where(
                FileObject.owner_user_id == identity.user_id,
                FileObject.scan_status == FileScanStatus.PENDING,
            )
        )
    assert pending == 1

    # 失败补偿：校验失败释放幂等键，同一 Key 修正后可用
    retry_key = str(new_uuid())
    rejected = client.post(
        "/api/v1/files/upload-intents",
        headers={**headers, "Idempotency-Key": retry_key},
        json={"filename": "bad.exe", "size_bytes": 2, "content_type": "text/plain"},
    )
    assert rejected.status_code == 422
    recovered = client.post(
        "/api/v1/files/upload-intents",
        headers={**headers, "Idempotency-Key": retry_key},
        json=body,
    )
    assert recovered.status_code == 201, recovered.text


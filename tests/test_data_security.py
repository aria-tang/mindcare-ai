"""阶段 7 数据安全测试：日志脱敏、凭证不落明文、配置约束。

覆盖的范围与边界：
  - 日志脱敏：`mindcare.core.logging._redact_sensitive` 对敏感键的过滤（对齐总文档 §9）；
  - 凭证：注册后数据库中存储的是哈希，且不出现明文密码；
  - Checkpoint：TTL 配置必须为正，避免 Redis 中无限期保留对话状态。

删除传播已有覆盖：记忆删除（test_memory.py）、文件删除、知识文档下架（test_knowledge.py），
这里不重复。
"""

from __future__ import annotations

import pytest
from apps.api.main import app
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text

from mindcare.core.config import get_settings
from mindcare.core.logging import REDACTED, _redact_sensitive
from mindcare.infrastructure.db.session import SessionLocal, engine
from mindcare.modules.identity.infrastructure.models import User, UserIdentity
from mindcare.shared.utils.ids import new_uuid


def _db_ready() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001
        return False


client = TestClient(app)


# ------------------------------------------------------------------ 日志脱敏（离线）


def test_redact_sensitive_keys() -> None:
    event = {
        "password": "Str0ng!Passw0rd",
        "jwt_secret": "abc123",
        "access_token": "eyJhbGciOi",
        "authorization": "Bearer eyJhbGciOi",
        "cookie": "sid=xyz",
        "content_text": "完整对话正文",
        "message_text": "一条消息",
        "prompt": "系统提示词",
        "user_id": "u-1",
        "event": "api.startup",
    }
    redacted = _redact_sensitive(None, "info", dict(event))

    for key in (
        "password",
        "jwt_secret",
        "access_token",
        "authorization",
        "cookie",
        "content_text",
        "message_text",
        "prompt",
    ):
        assert redacted[key] == REDACTED, key
    # 非敏感字段保持原值，保证日志仍可排查问题
    assert redacted["user_id"] == "u-1"
    assert redacted["event"] == "api.startup"


def test_redact_is_case_insensitive_and_recursive_keys_only() -> None:
    redacted = _redact_sensitive(None, "info", {"Authorization": "Bearer x", "PASSWORD_HASH": "y"})
    assert redacted["Authorization"] == REDACTED
    assert redacted["PASSWORD_HASH"] == REDACTED


# ------------------------------------------------------------------ 配置约束（离线）


def test_checkpoint_ttl_is_positive() -> None:
    settings = get_settings()
    assert settings.checkpoint_ttl_minutes > 0, "Checkpoint TTL 必须为正，否则状态永不清理"


# ------------------------------------------------------------------ 凭证落库（需 MySQL）

requires_db = pytest.mark.skipif(not _db_ready(), reason="MySQL 未就绪，跳过凭证测试")


@requires_db
def test_registered_password_is_hashed_in_database() -> None:
    identifier = f"139{new_uuid()[-12:].replace('-', '')[:8]}"
    password = "Str0ng!Passw0rd"
    try:
        resp = client.post(
            "/api/v1/auth/register", json={"identifier": identifier, "password": password}
        )
        assert resp.status_code == 201, resp.text

        with SessionLocal() as session:
            identity = session.scalar(
                select(UserIdentity).where(UserIdentity.identifier == identifier)
            )
            assert identity is not None
            stored = identity.credential_hash or ""
            assert stored, "注册后必须写入凭证哈希"
            assert password not in stored, "数据库不得保存明文密码"
            # 常见哈希格式：算法$参数$盐$摘要，长度显著大于原密码
            assert len(stored) > len(password)
            assert "$" in stored
    finally:
        with SessionLocal() as session:
            identity = session.scalar(
                select(UserIdentity).where(UserIdentity.identifier == identifier)
            )
            if identity is not None:
                user = session.get(User, identity.user_id)
                if user is not None:
                    session.execute(delete(UserIdentity).where(UserIdentity.user_id == user.id))
                    session.delete(user)
            session.commit()

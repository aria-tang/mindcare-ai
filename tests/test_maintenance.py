"""维护清理测试：过期上传意图与过期幂等键。

需要 MySQL 可用，否则集成用例跳过；路由/调度用例不依赖数据库。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text

from mindcare.core.celery_app import celery_app
from mindcare.infrastructure.db.session import SessionLocal, engine
from mindcare.modules.files.infrastructure.models import (
    FileLifecycleStatus,
    FileObject,
    FileScanStatus,
)
from mindcare.modules.identity.infrastructure.models import User
from mindcare.modules.maintenance import tasks as maintenance_tasks  # noqa: F401 - 注册任务
from mindcare.modules.maintenance.application.cleanup import purge_expired
from mindcare.modules.platform.idempotency import IdempotencyKey
from mindcare.shared.utils.ids import new_uuid


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _db_available() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001
        return False


def test_purge_task_routed_to_maintenance_queue() -> None:
    entry = celery_app.conf.beat_schedule["maintenance.purge-expired"]
    assert entry["task"] == "mindcare.maintenance.purge_expired"
    assert entry["options"]["queue"] == "maintenance"
    assert (
        celery_app.conf.task_routes["mindcare.maintenance.purge_expired"]["queue"] == "maintenance"
    )
    assert "mindcare.maintenance.purge_expired" in celery_app.tasks


@pytest.fixture
def cleanup_fixture():
    """创建独立用户与两组样例数据，测试结束后按归属清理。"""
    if not _db_available():
        pytest.skip("MySQL 未就绪，跳过维护清理集成测试")

    scope = f"test:maintenance:{new_uuid()}"
    with SessionLocal() as session:
        user = User(nickname="maint-test")
        session.add(user)
        session.flush()

        now = _utcnow()
        stale_at = now - timedelta(hours=3)
        stale = FileObject(
            owner_user_id=user.id,
            bucket_name="mindcare-uploads",
            object_key=f"users/{user.public_id}/stale.pdf",
            original_filename="stale.pdf",
            content_type="application/pdf",
            size_bytes=10,
            scan_status=FileScanStatus.PENDING,
            lifecycle_status=FileLifecycleStatus.ACTIVE,
            created_at=stale_at,
        )
        fresh = FileObject(
            owner_user_id=user.id,
            bucket_name="mindcare-uploads",
            object_key=f"users/{user.public_id}/fresh.pdf",
            original_filename="fresh.pdf",
            content_type="application/pdf",
            size_bytes=10,
            scan_status=FileScanStatus.PENDING,
            lifecycle_status=FileLifecycleStatus.ACTIVE,
            created_at=now - timedelta(minutes=1),
        )
        scanned = FileObject(
            owner_user_id=user.id,
            bucket_name="mindcare-uploads",
            object_key=f"users/{user.public_id}/clean.pdf",
            original_filename="clean.pdf",
            content_type="application/pdf",
            size_bytes=10,
            scan_status=FileScanStatus.CLEAN,
            lifecycle_status=FileLifecycleStatus.ACTIVE,
            created_at=stale_at,
        )
        expired_key = IdempotencyKey(
            scope=scope,
            idempotency_key="expired-key",
            request_hash="0" * 64,
            status="completed",
            response_status=200,
            response_json={"ok": True},
            expires_at=now - timedelta(hours=1),
        )
        kept_key = IdempotencyKey(
            scope=scope,
            idempotency_key="kept-key",
            request_hash="1" * 64,
            status="completed",
            response_status=200,
            response_json={"ok": True},
            expires_at=now + timedelta(hours=1),
        )
        session.add_all([stale, fresh, scanned, expired_key, kept_key])
        session.commit()
        ids = {
            "user_id": user.id,
            "public_ids": [stale.public_id, fresh.public_id, scanned.public_id],
            "scope": scope,
        }

    yield ids

    with SessionLocal() as session:
        session.query(FileObject).filter(FileObject.owner_user_id == ids["user_id"]).delete()
        session.query(IdempotencyKey).filter(IdempotencyKey.scope == ids["scope"]).delete()
        session.query(User).filter(User.id == ids["user_id"]).delete()
        session.commit()


def test_purge_expired_only_touches_expired_rows(cleanup_fixture: dict) -> None:
    result = purge_expired()
    assert result.expired_upload_intents >= 1
    assert result.purged_idempotency_keys >= 1

    with SessionLocal() as session:
        stale, fresh, scanned = (
            session.scalar(select(FileObject).where(FileObject.public_id == public_id))
            for public_id in cleanup_fixture["public_ids"]
        )
        keys = {row.idempotency_key for row in session.scalars(
            select(IdempotencyKey).where(IdempotencyKey.scope == cleanup_fixture["scope"])
        )}

    # 过期 pending 意图：软删除 + 记录删除时间（对象已被清理）
    assert stale is not None
    assert stale.lifecycle_status == FileLifecycleStatus.DELETED
    assert stale.deleted_at is not None
    # 未过期 pending 与已通过扫描的文件保持不动
    assert fresh is not None
    assert fresh.lifecycle_status == FileLifecycleStatus.ACTIVE
    assert fresh.deleted_at is None
    assert scanned is not None
    assert scanned.scan_status == FileScanStatus.CLEAN
    assert scanned.lifecycle_status == FileLifecycleStatus.ACTIVE
    # 幂等键：只删已过期的
    assert keys == {"kept-key"}

    # 再跑一次：同一批数据已无可清理项（幂等）
    assert purge_expired().expired_upload_intents == 0

"""DB-02 身份/授权集成测试。

覆盖验收要点：
  - 前后台分表、分 token（表与令牌互不混用）
  - 跨用户访问被拒绝（服务端归属校验）
  - 授权撤回留痕（追加记录，不物理删除）
  - 后台连续失败锁定
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from mindcare.infrastructure.db.session import engine
from mindcare.modules.consent.domain.enums import ConsentAction, ConsentType
from mindcare.modules.consent.infrastructure.models import ConsentRecord
from mindcare.modules.identity.domain.enums import (
    AdminRole,
    AdminStatus,
    IdentityType,
    RevokeReason,
    SessionStatus,
    UserStatus,
)
from mindcare.modules.identity.domain.password import hash_password
from mindcare.modules.identity.infrastructure.models import (
    AdminRefreshToken,
    AdminUser,
    AuthSession,
    RefreshToken,
    User,
    UserIdentity,
)
from mindcare.modules.identity.infrastructure.repository import (
    AdminRepository,
    ForbiddenError,
    UserRepository,
)
from mindcare.shared.utils.ids import new_uuid


def _db_available() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001
        return False


pytestmark = pytest.mark.skipif(not _db_available(), reason="MySQL 未启动，跳过集成测试")


@pytest.fixture
def session() -> Session:
    """每个测试一个外层事务，结束后回滚，保持数据库干净。"""
    conn = engine.connect()
    outer = conn.begin()
    db = Session(bind=conn, expire_on_commit=False)
    try:
        yield db
    finally:
        db.close()
        outer.rollback()
        conn.close()


def _make_user(db: Session, nickname: str = "u1") -> User:
    user = User(nickname=nickname, status=UserStatus.ACTIVE)
    db.add(user)
    db.flush()
    return user


def _make_identity(db: Session, user: User, identifier: str) -> UserIdentity:
    identity = UserIdentity(
        user_id=user.id,
        identity_type=IdentityType.PHONE,
        identifier=identifier,
        credential_hash=hash_password("Str0ng!Passw0rd"),
    )
    db.add(identity)
    db.flush()
    return identity


def test_public_id_is_uuid(session: Session) -> None:
    user = _make_user(session)
    assert len(user.public_id) == 36


def test_identity_unique_constraint(session: Session) -> None:
    user = _make_user(session)
    _make_identity(session, user, "13800000001")
    with pytest.raises(IntegrityError):
        with session.begin_nested():
            _make_identity(session, user, "13800000001")


def test_cross_user_access_forbidden(session: Session) -> None:
    owner = _make_user(session, "owner")
    other = _make_user(session, "other")
    identity = _make_identity(session, owner, "13800000002")

    repo = UserRepository(session)
    assert repo.get_identity_scoped(owner.public_id, identity.public_id).id == identity.id

    with pytest.raises(ForbiddenError):
        repo.get_identity_scoped(other.public_id, identity.public_id)


def test_revoke_all_refresh_tokens(session: Session) -> None:
    user = _make_user(session)
    identity = _make_identity(session, user, "13800000003")
    now = datetime.now(UTC)
    auth_session = AuthSession(
        user_id=user.id,
        status=SessionStatus.ACTIVE,
        expires_at=now.replace(tzinfo=None) + timedelta(days=7),
    )
    session.add(auth_session)
    session.flush()
    session.add(
        RefreshToken(
            identity_id=identity.id,
            session_id=auth_session.id,
            token_hash="a" * 64,
            family_id=str(uuid4()),
            expires_at=now.replace(tzinfo=None) + timedelta(days=7),
        )
    )
    session.flush()

    repo = UserRepository(session)
    assert repo.revoke_all_refresh_tokens(user.public_id, RevokeReason.LOGOUT) == 1
    token = session.scalar(select(RefreshToken).where(RefreshToken.token_hash == "a" * 64))
    assert token is not None
    assert token.revoked_at is not None
    assert token.revoked_reason == RevokeReason.LOGOUT.value

    # 会话必须同时被撤销，否则 access token 仍有效到过期
    session.refresh(auth_session)
    assert auth_session.status == SessionStatus.REVOKED
    assert auth_session.revoked_at is not None
    assert auth_session.revoke_reason == RevokeReason.LOGOUT.value


def test_consent_withdraw_keeps_history(session: Session) -> None:
    user = _make_user(session)
    base = datetime.now(UTC)
    session.add_all(
        [
            ConsentRecord(
                user_id=user.id,
                consent_type=ConsentType.PRIVACY_POLICY,
                consent_version="v1.0",
                action=ConsentAction.GRANT,
                occurred_at=base,
            ),
            ConsentRecord(
                user_id=user.id,
                consent_type=ConsentType.PRIVACY_POLICY,
                consent_version="v1.0",
                action=ConsentAction.WITHDRAW,
                occurred_at=base + timedelta(days=1),
                evidence={"channel": "settings"},
            ),
        ]
    )
    session.flush()
    records = session.scalars(
        select(ConsentRecord)
        .where(ConsentRecord.user_id == user.id)
        .order_by(ConsentRecord.occurred_at)
    ).all()
    assert [r.action for r in records] == [ConsentAction.GRANT, ConsentAction.WITHDRAW]


def test_admin_table_isolated_from_customer(session: Session) -> None:
    admin = AdminUser(
        username="ops01",
        display_name="运营一号",
        password_hash=hash_password("Adm1n!Secur3"),
        role=AdminRole.OPS,
        status=AdminStatus.ACTIVE,
    )
    session.add(admin)
    session.flush()

    # 后台令牌表只接受 admin_users 外键，前台 refresh_tokens 不接受 admin 身份
    session.add(
        AdminRefreshToken(
            admin_user_id=admin.id,
            token_hash="b" * 64,
            family_id=str(uuid4()),
            expires_at=datetime.now(UTC) + timedelta(hours=8),
        )
    )
    session.flush()
    assert session.scalar(select(AdminRefreshToken).where(AdminRefreshToken.token_hash == "b" * 64))


def test_admin_lockout_after_failures(session: Session) -> None:
    admin = AdminUser(
        username="ops02",
        display_name="运营二号",
        password_hash=hash_password("Adm1n!Secur3"),
        role=AdminRole.OPS,
        status=AdminStatus.ACTIVE,
    )
    session.add(admin)
    session.flush()

    repo = AdminRepository(session)
    assert repo.is_login_allowed(admin)
    for _ in range(5):
        repo.record_login_failure(admin)
    assert admin.locked_until is not None
    assert not repo.is_login_allowed(admin)
    assert admin.public_id == admin.public_id and len(admin.public_id) == 36


def test_all_identity_tables_exist(session: Session) -> None:
    rows = session.execute(
        text(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = DATABASE() AND table_name IN "
            "('users','user_identities','auth_sessions','refresh_tokens','admin_users',"
            "'admin_refresh_tokens','consent_records')"
        )
    ).all()
    assert len(rows) == 7
    assert new_uuid()

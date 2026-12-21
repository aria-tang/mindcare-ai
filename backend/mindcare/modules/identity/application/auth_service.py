"""身份认证应用服务（Step 5）。

覆盖：前台用户注册/登录、会话（auth_sessions）签发与撤销、全部下线、
后台管理员登录、刷新令牌轮换与复用检测、连续失败锁定。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from mindcare.core.security import (
    Audience,
    hash_token,
    new_refresh_token,
    refresh_expiry,
)
from mindcare.modules.identity.domain.enums import (
    AdminStatus,
    IdentityType,
    RevokeReason,
    SessionStatus,
    UserStatus,
)
from mindcare.modules.identity.domain.password import hash_password, verify_password
from mindcare.modules.identity.infrastructure.models import (
    AdminRefreshToken,
    AdminUser,
    AuthSession,
    RefreshToken,
    User,
    UserIdentity,
)

LOCKOUT_THRESHOLD = 5
LOCKOUT_DURATION = timedelta(minutes=15)


class AuthError(Exception):
    """认证失败基类。"""


class InvalidCredentials(AuthError):
    pass


class AccountLocked(AuthError):
    pass


class AccountDisabled(AuthError):
    pass


class TokenReuseDetected(AuthError):
    pass


class InvalidRefreshToken(AuthError):
    pass


class SessionRevoked(AuthError):
    pass


@dataclass(frozen=True)
class TokenPair:
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class UserAuthService:
    """前台用户认证。"""

    def __init__(self, session: Session) -> None:
        self.session = session

    def register(
        self,
        identifier: str,
        password: str,
        *,
        identity_type: IdentityType = IdentityType.PHONE,
        nickname: str | None = None,
        device_name: str | None = None,
    ) -> tuple[User, TokenPair]:
        exists = self.session.scalar(
            select(UserIdentity).where(
                UserIdentity.identity_type == identity_type,
                UserIdentity.identifier == identifier,
            )
        )
        if exists is not None:
            raise AuthError("该账号已注册")

        user = User(nickname=nickname, status=UserStatus.ACTIVE)
        self.session.add(user)
        self.session.flush()

        identity = UserIdentity(
            user_id=user.id,
            identity_type=identity_type,
            identifier=identifier,
            credential_hash=hash_password(password),
        )
        self.session.add(identity)
        self.session.flush()
        auth_session = self._open_session(user, device_name=device_name)
        return user, self._issue(user, identity, auth_session)

    def login(
        self,
        identifier: str,
        password: str,
        *,
        device_name: str | None = None,
    ) -> tuple[User, TokenPair]:
        identity = self.session.scalar(
            select(UserIdentity).where(UserIdentity.identifier == identifier)
        )
        if identity is None:
            raise InvalidCredentials("账号或密码错误")

        now = _utcnow()
        if identity.locked_until is not None and identity.locked_until > now:
            raise AccountLocked("尝试次数过多，账号已临时锁定")

        if not identity.credential_hash or not verify_password(password, identity.credential_hash):
            identity.failed_attempts += 1
            if identity.failed_attempts >= LOCKOUT_THRESHOLD:
                identity.locked_until = now + LOCKOUT_DURATION
            self.session.flush()
            raise InvalidCredentials("账号或密码错误")

        user = self.session.get(User, identity.user_id)
        if user is None or user.status != UserStatus.ACTIVE:
            raise AccountDisabled("账号状态不可用")

        identity.failed_attempts = 0
        identity.locked_until = None
        identity.last_login_at = now
        user.last_active_at = now
        self.session.flush()
        auth_session = self._open_session(user, device_name=device_name)
        return user, self._issue(user, identity, auth_session)

    def refresh(self, raw_refresh: str) -> TokenPair:
        token = self.session.scalar(
            select(RefreshToken).where(RefreshToken.token_hash == hash_token(raw_refresh))
        )
        if token is None:
            raise InvalidRefreshToken("刷新令牌无效")
        if token.revoked_at is not None:
            # 复用检测：整族撤销
            self._revoke_family(token.family_id, RevokeReason.REUSE_DETECTED.value)
            raise TokenReuseDetected("检测到刷新令牌复用，已撤销该会话")
        if token.expires_at <= _utcnow():
            raise InvalidRefreshToken("刷新令牌已过期")

        auth_session = self.session.get(AuthSession, token.session_id)
        if auth_session is None or auth_session.status != SessionStatus.ACTIVE:
            raise SessionRevoked("会话已失效，请重新登录")
        if auth_session.expires_at <= _utcnow():
            auth_session.status = SessionStatus.EXPIRED
            self.session.flush()
            raise InvalidRefreshToken("会话已过期")

        identity = self.session.get(UserIdentity, token.identity_id)
        if identity is None:
            raise InvalidRefreshToken("身份不存在")
        user = self.session.get(User, identity.user_id)
        if user is None or user.status != UserStatus.ACTIVE:
            raise AccountDisabled("账号状态不可用")

        token.revoked_at = _utcnow()
        token.revoked_reason = RevokeReason.ROTATED.value
        auth_session.last_seen_at = _utcnow()
        pair = self._issue(user, identity, auth_session, family_id=token.family_id)
        token.replaced_by_hash = hash_token(pair.refresh_token)
        self.session.flush()
        return pair

    def logout(self, raw_refresh: str) -> None:
        """登出当前会话：撤销该 refresh token 及其所属会话。"""
        token = self.session.scalar(
            select(RefreshToken).where(RefreshToken.token_hash == hash_token(raw_refresh))
        )
        if token is None:
            return
        now = _utcnow()
        if token.revoked_at is None:
            token.revoked_at = now
            token.revoked_reason = RevokeReason.LOGOUT.value
        auth_session = self.session.get(AuthSession, token.session_id)
        if auth_session is not None and auth_session.status == SessionStatus.ACTIVE:
            auth_session.status = SessionStatus.REVOKED
            auth_session.revoked_at = now
            auth_session.revoke_reason = RevokeReason.LOGOUT.value
        self.session.flush()

    def logout_all(self, user: User) -> int:
        """全部下线：撤销该用户所有活跃会话与其 refresh token。"""
        now = _utcnow()
        sessions = self.session.scalars(
            select(AuthSession).where(
                AuthSession.user_id == user.id, AuthSession.status == SessionStatus.ACTIVE
            )
        ).all()
        if not sessions:
            return 0
        session_ids = [item.id for item in sessions]
        tokens = self.session.scalars(
            select(RefreshToken).where(
                RefreshToken.session_id.in_(session_ids), RefreshToken.revoked_at.is_(None)
            )
        ).all()
        for token in tokens:
            token.revoked_at = now
            token.revoked_reason = RevokeReason.LOGOUT_ALL.value
        for item in sessions:
            item.status = SessionStatus.REVOKED
            item.revoked_at = now
            item.revoke_reason = RevokeReason.LOGOUT_ALL.value
        self.session.flush()
        return len(sessions)

    def list_sessions(self, user: User) -> list[AuthSession]:
        return list(
            self.session.scalars(
                select(AuthSession)
                .where(AuthSession.user_id == user.id, AuthSession.status == SessionStatus.ACTIVE)
                .order_by(AuthSession.created_at.desc())
            ).all()
        )

    def revoke_session(self, user: User, session_public_id: str) -> bool:
        """按归属撤销单个会话；跨用户或不存在返回 False。"""
        target = self.session.scalar(
            select(AuthSession).where(AuthSession.public_id == session_public_id)
        )
        if target is None or target.user_id != user.id:
            return False
        now = _utcnow()
        if target.status == SessionStatus.ACTIVE:
            target.status = SessionStatus.REVOKED
            target.revoked_at = now
            target.revoke_reason = RevokeReason.LOGOUT.value
        tokens = self.session.scalars(
            select(RefreshToken).where(
                RefreshToken.session_id == target.id, RefreshToken.revoked_at.is_(None)
            )
        ).all()
        for token in tokens:
            token.revoked_at = now
            token.revoked_reason = RevokeReason.LOGOUT.value
        self.session.flush()
        return True

    def _open_session(self, user: User, *, device_name: str | None = None) -> AuthSession:
        now = _utcnow()
        auth_session = AuthSession(
            user_id=user.id,
            status=SessionStatus.ACTIVE,
            device_name=device_name,
            last_seen_at=now,
            expires_at=refresh_expiry(Audience.USER).replace(tzinfo=None),
        )
        self.session.add(auth_session)
        self.session.flush()
        return auth_session

    def _revoke_family(self, family_id: str, reason: str) -> None:
        tokens = self.session.scalars(
            select(RefreshToken).where(
                RefreshToken.family_id == family_id, RefreshToken.revoked_at.is_(None)
            )
        ).all()
        now = _utcnow()
        for token in tokens:
            token.revoked_at = now
            token.revoked_reason = reason
        self.session.flush()

    def _issue(
        self,
        user: User,
        identity: UserIdentity,
        auth_session: AuthSession,
        *,
        family_id: str | None = None,
    ) -> TokenPair:
        from mindcare.core.security import create_access_token

        raw = new_refresh_token()
        self.session.add(
            RefreshToken(
                identity_id=identity.id,
                session_id=auth_session.id,
                token_hash=hash_token(raw),
                family_id=family_id or str(uuid4()),
                issued_at=_utcnow(),
                expires_at=refresh_expiry(Audience.USER).replace(tzinfo=None),
            )
        )
        self.session.flush()
        return TokenPair(
            access_token=create_access_token(
                user.public_id, Audience.USER, session_id=auth_session.public_id
            ),
            refresh_token=raw,
        )


class AdminAuthService:
    """后台管理员认证（独立令牌体系）。"""

    def __init__(self, session: Session) -> None:
        self.session = session

    def login(self, username: str, password: str) -> tuple[AdminUser, TokenPair]:
        admin = self.session.scalar(select(AdminUser).where(AdminUser.username == username))
        if admin is None:
            raise InvalidCredentials("用户名或密码错误")

        now = _utcnow()
        if admin.locked_until is not None and admin.locked_until > now:
            raise AccountLocked("尝试次数过多，账号已临时锁定")
        if admin.status != AdminStatus.ACTIVE:
            raise AccountDisabled("账号已停用")

        if not verify_password(password, admin.password_hash):
            admin.failed_attempts += 1
            if admin.failed_attempts >= LOCKOUT_THRESHOLD:
                admin.locked_until = now + LOCKOUT_DURATION
            self.session.flush()
            raise InvalidCredentials("用户名或密码错误")

        admin.failed_attempts = 0
        admin.locked_until = None
        admin.last_login_at = now
        self.session.flush()
        return admin, self._issue(admin)

    def refresh(self, raw_refresh: str) -> TokenPair:
        token = self.session.scalar(
            select(AdminRefreshToken).where(
                AdminRefreshToken.token_hash == hash_token(raw_refresh)
            )
        )
        if token is None:
            raise InvalidRefreshToken("刷新令牌无效")
        if token.revoked_at is not None:
            raise TokenReuseDetected("检测到刷新令牌复用")
        if token.expires_at <= _utcnow():
            raise InvalidRefreshToken("刷新令牌已过期")

        admin = self.session.get(AdminUser, token.admin_user_id)
        if admin is None or admin.status != AdminStatus.ACTIVE:
            raise AccountDisabled("账号已停用")

        token.revoked_at = _utcnow()
        token.revoked_reason = RevokeReason.ROTATED.value
        pair = self._issue(admin, family_id=token.family_id)
        self.session.flush()
        return pair

    def logout(self, raw_refresh: str) -> None:
        token = self.session.scalar(
            select(AdminRefreshToken).where(
                AdminRefreshToken.token_hash == hash_token(raw_refresh)
            )
        )
        if token is None or token.revoked_at is not None:
            return
        token.revoked_at = _utcnow()
        token.revoked_reason = RevokeReason.LOGOUT.value
        self.session.flush()

    def _issue(self, admin: AdminUser, *, family_id: str | None = None) -> TokenPair:
        from mindcare.core.security import create_access_token

        raw = new_refresh_token()
        self.session.add(
            AdminRefreshToken(
                admin_user_id=admin.id,
                token_hash=hash_token(raw),
                family_id=family_id or str(uuid4()),
                issued_at=_utcnow(),
                expires_at=refresh_expiry(Audience.ADMIN).replace(tzinfo=None),
            )
        )
        self.session.flush()
        return TokenPair(
            access_token=create_access_token(
                admin.public_id, Audience.ADMIN, role=admin.role.value
            ),
            refresh_token=raw,
        )

"""身份仓储。

强制资源归属校验（总文档 §9 安全基线）：所有按 public_id 读取的动作都必须
经过 "以当前用户为作用域" 的查询，禁止绕过作用域直接按 id 取数据。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from mindcare.modules.identity.domain.enums import AdminStatus, RevokeReason, SessionStatus
from mindcare.modules.identity.infrastructure.models import (
    AdminUser,
    AuthSession,
    RefreshToken,
    User,
    UserIdentity,
)

LOCKOUT_THRESHOLD = 5
LOCKOUT_DURATION = timedelta(minutes=15)


class NotFoundError(LookupError):
    pass


class ForbiddenError(PermissionError):
    pass


class UserRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get_by_public_id(self, public_id: str) -> User | None:
        return self.session.scalar(select(User).where(User.public_id == public_id))

    def require_by_public_id(self, public_id: str) -> User:
        user = self.get_by_public_id(public_id)
        if user is None:
            raise NotFoundError(f"用户不存在: {public_id}")
        return user

    def list_identities(self, user_public_id: str) -> list[UserIdentity]:
        user = self.require_by_public_id(user_public_id)
        return list(
            self.session.scalars(
                select(UserIdentity).where(UserIdentity.user_id == user.id)
            ).all()
        )

    def get_identity_scoped(self, user_public_id: str, identity_public_id: str) -> UserIdentity:
        """按"当前用户"作用域读取身份；越权访问抛 ForbiddenError。"""
        user = self.require_by_public_id(user_public_id)
        identity = self.session.scalar(
            select(UserIdentity).where(UserIdentity.public_id == identity_public_id)
        )
        if identity is None:
            raise NotFoundError(f"身份不存在: {identity_public_id}")
        if identity.user_id != user.id:
            raise ForbiddenError("禁止访问其他用户的身份数据")
        return identity

    def revoke_all_refresh_tokens(self, user_public_id: str, reason: RevokeReason) -> int:
        """撤销该用户全部 refresh token，并同步撤销其活跃会话。

        refresh token 与 access token 是两条通道：只撤 token 时 access token
        仍会有效到过期，因此必须同时把 auth_sessions 置为 revoked
        （语义与 UserAuthService.logout_all 一致）。返回被撤销的 token 数。
        """
        user = self.require_by_public_id(user_public_id)
        identities = self.list_identities(user_public_id)
        now = datetime.now(UTC).replace(tzinfo=None)
        tokens: list[RefreshToken] = []
        if identities:
            tokens = list(
                self.session.scalars(
                    select(RefreshToken).where(
                        RefreshToken.identity_id.in_([i.id for i in identities]),
                        RefreshToken.revoked_at.is_(None),
                    )
                ).all()
            )
        for token in tokens:
            token.revoked_at = now
            token.revoked_reason = reason.value

        sessions = self.session.scalars(
            select(AuthSession).where(
                AuthSession.user_id == user.id, AuthSession.status == SessionStatus.ACTIVE
            )
        ).all()
        for auth_session in sessions:
            auth_session.status = SessionStatus.REVOKED
            auth_session.revoked_at = now
            auth_session.revoke_reason = reason.value
        self.session.flush()
        return len(tokens)


class AdminRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get_by_username(self, username: str) -> AdminUser | None:
        return self.session.scalar(select(AdminUser).where(AdminUser.username == username))

    def record_login_failure(self, admin: AdminUser) -> AdminUser:
        """连续失败达到阈值则锁定，返回更新后的实体。"""
        admin.failed_attempts += 1
        if admin.failed_attempts >= LOCKOUT_THRESHOLD:
            admin.locked_until = datetime.now(UTC) + LOCKOUT_DURATION
        self.session.flush()
        return admin

    def is_login_allowed(self, admin: AdminUser, *, now: datetime | None = None) -> bool:
        if admin.status != AdminStatus.ACTIVE:
            return False
        moment = now or datetime.now(UTC)
        return not (admin.locked_until is not None and admin.locked_until > moment)

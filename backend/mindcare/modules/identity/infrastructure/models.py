"""身份模块 ORM 模型（DB-02）。

分表方案：
  - users / user_identities / auth_sessions / refresh_tokens → 前台 C 端用户
  - admin_users / admin_refresh_tokens                      → 后台管理账号（独立表、独立 token）
对齐总文档 §3.3：后台账号与前台用户分表、分 token，禁止共用登录态。
会话体系对齐 V2.3 §14.2.2：一个设备/浏览器会话一行 auth_sessions，Access JWT 的 sid 指向它。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Enum, ForeignKey, Index, Integer, String, UniqueConstraint, func
from sqlalchemy.dialects.mysql import BIGINT, CHAR, DATETIME, VARBINARY
from sqlalchemy.orm import Mapped, mapped_column

from mindcare.infrastructure.db.base import Base, IdMixin, TimestampMixin
from mindcare.modules.identity.domain.enums import (
    AdminRole,
    AdminStatus,
    IdentityType,
    SessionStatus,
    UserStatus,
)


def _enum(py_enum: type, name: str) -> Enum:
    return Enum(
        py_enum,
        name=name,
        native_enum=True,
        values_callable=lambda e: [member.value for member in e],
    )


class User(IdMixin, TimestampMixin, Base):
    """前台用户。"""

    __tablename__ = "users"

    nickname: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[UserStatus] = mapped_column(
        _enum(UserStatus, "user_status"), nullable=False, default=UserStatus.ACTIVE
    )
    last_active_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    deletion_requested_at: Mapped[datetime | None] = mapped_column(
        DATETIME(fsp=3), nullable=True
    )


class UserIdentity(IdMixin, TimestampMixin, Base):
    """用户登录身份（手机号 / 邮箱 / 微信 / 匿名设备）。"""

    __tablename__ = "user_identities"
    __table_args__ = (
        UniqueConstraint("identity_type", "identifier", name="uq_user_identity_type_identifier"),
    )

    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    identity_type: Mapped[IdentityType] = mapped_column(
        _enum(IdentityType, "identity_type"), nullable=False
    )
    identifier: Mapped[str] = mapped_column(String(128), nullable=False)
    credential_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    failed_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)


class AuthSession(IdMixin, TimestampMixin, Base):
    """已认证会话（一个设备/浏览器会话一行，JWT sid 指向此表 public_id）。"""

    __tablename__ = "auth_sessions"
    __table_args__ = (
        Index("ix_auth_sessions_user_status", "user_id", "status", "last_seen_at"),
        Index("ix_auth_sessions_expiry", "status", "expires_at"),
    )

    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[SessionStatus] = mapped_column(
        _enum(SessionStatus, "session_status"), nullable=False, default=SessionStatus.ACTIVE
    )
    device_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    user_agent_hash: Mapped[str | None] = mapped_column(CHAR(64), nullable=True)
    # 未采集 IP（待隐私评审），列保留以对齐文档 DDL
    ip_prefix: Mapped[bytes | None] = mapped_column(VARBINARY(16), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DATETIME(fsp=3), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    revoke_reason: Mapped[str | None] = mapped_column(String(40), nullable=True)


class RefreshToken(IdMixin, TimestampMixin, Base):
    """前台刷新令牌（只存哈希，支持轮换与复用检测）。"""

    __tablename__ = "refresh_tokens"
    __table_args__ = (Index("ix_refresh_tokens_session", "session_id"),)

    identity_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("user_identities.id", ondelete="CASCADE"),
        nullable=False,
    )
    session_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("auth_sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    family_id: Mapped[str] = mapped_column(String(36), nullable=False)
    issued_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=3), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DATETIME(fsp=3), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    revoked_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    replaced_by_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    client_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)


class AdminUser(IdMixin, TimestampMixin, Base):
    """后台管理账号（与前台用户分表）。"""

    __tablename__ = "admin_users"

    username: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(String(64), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[AdminRole] = mapped_column(
        _enum(AdminRole, "admin_role"), nullable=False, default=AdminRole.READONLY
    )
    status: Mapped[AdminStatus] = mapped_column(
        _enum(AdminStatus, "admin_status"), nullable=False, default=AdminStatus.ACTIVE
    )
    must_change_password: Mapped[bool] = mapped_column(nullable=False, default=True)
    failed_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    password_changed_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)


class AdminRefreshToken(IdMixin, TimestampMixin, Base):
    """后台刷新令牌（与前台 refresh_tokens 完全隔离）。"""

    __tablename__ = "admin_refresh_tokens"

    admin_user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("admin_users.id", ondelete="CASCADE"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    family_id: Mapped[str] = mapped_column(String(36), nullable=False)
    issued_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=3), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DATETIME(fsp=3), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    revoked_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)

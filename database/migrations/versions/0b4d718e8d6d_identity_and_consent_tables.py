"""identity / session / consent tables

ADR-005：公共 ID 统一 UUIDv4 -> CHAR(36)。
ADR-006：新增 auth_sessions，refresh_tokens.session_id 关联会话。
ADR-010：开发空库场景下直接改写历史迁移并重建库。

Revision ID: 0b4d718e8d6d
Revises: 0001_baseline
Create Date: 2026-12-21 16:15:58.398952
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = '0b4d718e8d6d'
down_revision: str | None = '0001_baseline'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PUBLIC_ID = mysql.CHAR(length=36)


def upgrade() -> None:
    op.create_table('admin_users',
    sa.Column('username', sa.String(length=64), nullable=False),
    sa.Column('display_name', sa.String(length=64), nullable=False),
    sa.Column('password_hash', sa.String(length=255), nullable=False),
    sa.Column('role', sa.Enum('super_admin', 'ops', 'content_reviewer', 'safety_reviewer', 'auditor', 'readonly', name='admin_role'), nullable=False),
    sa.Column('status', sa.Enum('active', 'disabled', name='admin_status'), nullable=False),
    sa.Column('must_change_password', sa.Boolean(), nullable=False),
    sa.Column('failed_attempts', sa.Integer(), nullable=False),
    sa.Column('locked_until', mysql.DATETIME(fsp=3), nullable=True),
    sa.Column('last_login_at', mysql.DATETIME(fsp=3), nullable=True),
    sa.Column('password_changed_at', mysql.DATETIME(fsp=3), nullable=True),
    sa.Column('id', mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
    sa.Column('public_id', _PUBLIC_ID, nullable=False),
    sa.Column('created_at', mysql.DATETIME(fsp=3), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', mysql.DATETIME(fsp=3), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_admin_users')),
    sa.UniqueConstraint('public_id', name=op.f('uq_admin_users_public_id')),
    sa.UniqueConstraint('username', name=op.f('uq_admin_users_username'))
    )
    op.create_table('users',
    sa.Column('nickname', sa.String(length=64), nullable=True),
    sa.Column('status', sa.Enum('active', 'suspended', 'deleted', name='user_status'), nullable=False),
    sa.Column('last_active_at', mysql.DATETIME(fsp=3), nullable=True),
    sa.Column('deletion_requested_at', mysql.DATETIME(fsp=3), nullable=True),
    sa.Column('id', mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
    sa.Column('public_id', _PUBLIC_ID, nullable=False),
    sa.Column('created_at', mysql.DATETIME(fsp=3), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', mysql.DATETIME(fsp=3), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_users')),
    sa.UniqueConstraint('public_id', name=op.f('uq_users_public_id'))
    )
    op.create_table('admin_refresh_tokens',
    sa.Column('admin_user_id', mysql.BIGINT(unsigned=True), nullable=False),
    sa.Column('token_hash', sa.String(length=64), nullable=False),
    sa.Column('family_id', sa.String(length=36), nullable=False),
    sa.Column('issued_at', mysql.DATETIME(fsp=3), server_default=sa.text('now()'), nullable=False),
    sa.Column('expires_at', mysql.DATETIME(fsp=3), nullable=False),
    sa.Column('revoked_at', mysql.DATETIME(fsp=3), nullable=True),
    sa.Column('revoked_reason', sa.String(length=64), nullable=True),
    sa.Column('id', mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
    sa.Column('public_id', _PUBLIC_ID, nullable=False),
    sa.Column('created_at', mysql.DATETIME(fsp=3), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', mysql.DATETIME(fsp=3), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['admin_user_id'], ['admin_users.id'], name=op.f('fk_admin_refresh_tokens_admin_user_id_admin_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_admin_refresh_tokens')),
    sa.UniqueConstraint('public_id', name=op.f('uq_admin_refresh_tokens_public_id')),
    sa.UniqueConstraint('token_hash', name=op.f('uq_admin_refresh_tokens_token_hash'))
    )
    op.create_table('auth_sessions',
    sa.Column('user_id', mysql.BIGINT(unsigned=True), nullable=False),
    sa.Column('status', sa.Enum('active', 'revoked', 'expired', name='session_status'), nullable=False),
    sa.Column('device_name', sa.String(length=160), nullable=True),
    sa.Column('user_agent_hash', mysql.CHAR(length=64), nullable=True),
    sa.Column('ip_prefix', mysql.VARBINARY(length=16), nullable=True),
    sa.Column('last_seen_at', mysql.DATETIME(fsp=3), nullable=True),
    sa.Column('expires_at', mysql.DATETIME(fsp=3), nullable=False),
    sa.Column('revoked_at', mysql.DATETIME(fsp=3), nullable=True),
    sa.Column('revoke_reason', sa.String(length=40), nullable=True),
    sa.Column('id', mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
    sa.Column('public_id', _PUBLIC_ID, nullable=False),
    sa.Column('created_at', mysql.DATETIME(fsp=3), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', mysql.DATETIME(fsp=3), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_auth_sessions_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_auth_sessions')),
    sa.UniqueConstraint('public_id', name=op.f('uq_auth_sessions_public_id'))
    )
    op.create_index('ix_auth_sessions_user_status', 'auth_sessions', ['user_id', 'status', 'last_seen_at'], unique=False)
    op.create_index('ix_auth_sessions_expiry', 'auth_sessions', ['status', 'expires_at'], unique=False)
    op.create_table('consent_records',
    sa.Column('user_id', mysql.BIGINT(unsigned=True), nullable=False),
    sa.Column('consent_type', sa.Enum('privacy_policy', 'terms_of_service', 'sensitive_data_processing', 'ai_disclaimer', 'marketing', 'research_reuse', name='consent_type'), nullable=False),
    sa.Column('consent_version', sa.String(length=32), nullable=False),
    sa.Column('action', sa.Enum('grant', 'withdraw', name='consent_action'), nullable=False),
    sa.Column('occurred_at', mysql.DATETIME(fsp=3), nullable=False),
    sa.Column('evidence', sa.JSON(), nullable=True),
    sa.Column('id', mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
    sa.Column('public_id', _PUBLIC_ID, nullable=False),
    sa.Column('created_at', mysql.DATETIME(fsp=3), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', mysql.DATETIME(fsp=3), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_consent_records_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_consent_records')),
    sa.UniqueConstraint('public_id', name=op.f('uq_consent_records_public_id'))
    )
    op.create_index('ix_consent_user_type_time', 'consent_records', ['user_id', 'consent_type', 'occurred_at'], unique=False)
    op.create_table('user_identities',
    sa.Column('user_id', mysql.BIGINT(unsigned=True), nullable=False),
    sa.Column('identity_type', sa.Enum('phone', 'email', 'wechat', 'anonymous_device', name='identity_type'), nullable=False),
    sa.Column('identifier', sa.String(length=128), nullable=False),
    sa.Column('credential_hash', sa.String(length=255), nullable=True),
    sa.Column('verified_at', mysql.DATETIME(fsp=3), nullable=True),
    sa.Column('last_login_at', mysql.DATETIME(fsp=3), nullable=True),
    sa.Column('failed_attempts', sa.Integer(), nullable=False),
    sa.Column('locked_until', mysql.DATETIME(fsp=3), nullable=True),
    sa.Column('id', mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
    sa.Column('public_id', _PUBLIC_ID, nullable=False),
    sa.Column('created_at', mysql.DATETIME(fsp=3), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', mysql.DATETIME(fsp=3), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_user_identities_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_user_identities')),
    sa.UniqueConstraint('identity_type', 'identifier', name='uq_user_identity_type_identifier'),
    sa.UniqueConstraint('public_id', name=op.f('uq_user_identities_public_id'))
    )
    op.create_table('refresh_tokens',
    sa.Column('identity_id', mysql.BIGINT(unsigned=True), nullable=False),
    sa.Column('session_id', mysql.BIGINT(unsigned=True), nullable=False),
    sa.Column('token_hash', sa.String(length=64), nullable=False),
    sa.Column('family_id', sa.String(length=36), nullable=False),
    sa.Column('issued_at', mysql.DATETIME(fsp=3), server_default=sa.text('now()'), nullable=False),
    sa.Column('expires_at', mysql.DATETIME(fsp=3), nullable=False),
    sa.Column('revoked_at', mysql.DATETIME(fsp=3), nullable=True),
    sa.Column('revoked_reason', sa.String(length=64), nullable=True),
    sa.Column('replaced_by_hash', sa.String(length=64), nullable=True),
    sa.Column('client_fingerprint', sa.String(length=64), nullable=True),
    sa.Column('id', mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
    sa.Column('public_id', _PUBLIC_ID, nullable=False),
    sa.Column('created_at', mysql.DATETIME(fsp=3), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', mysql.DATETIME(fsp=3), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['identity_id'], ['user_identities.id'], name=op.f('fk_refresh_tokens_identity_id_user_identities'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['session_id'], ['auth_sessions.id'], name=op.f('fk_refresh_tokens_session_id_auth_sessions'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_refresh_tokens')),
    sa.UniqueConstraint('public_id', name=op.f('uq_refresh_tokens_public_id')),
    sa.UniqueConstraint('token_hash', name=op.f('uq_refresh_tokens_token_hash'))
    )
    op.create_index('ix_refresh_tokens_session', 'refresh_tokens', ['session_id'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_refresh_tokens_session', table_name='refresh_tokens')
    op.drop_table('refresh_tokens')
    op.drop_table('user_identities')
    op.drop_index('ix_consent_user_type_time', table_name='consent_records')
    op.drop_table('consent_records')
    op.drop_index('ix_auth_sessions_expiry', table_name='auth_sessions')
    op.drop_index('ix_auth_sessions_user_status', table_name='auth_sessions')
    op.drop_table('auth_sessions')
    op.drop_table('admin_refresh_tokens')
    op.drop_table('users')
    op.drop_table('admin_users')

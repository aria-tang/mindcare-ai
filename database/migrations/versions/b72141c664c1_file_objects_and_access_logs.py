"""file_objects and file_access_logs tables

对齐 V2.3 §14 / 第十五部分：
  - file_objects：对象元数据 + scan_status/lifecycle_status 状态机
  - file_access_logs：文件访问审计（只追加）

Revision ID: b72141c664c1
Revises: 0b4d718e8d6d
Create Date: 2026-12-21 16:30:31.002928
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = 'b72141c664c1'
down_revision: str | None = '0b4d718e8d6d'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('file_objects',
    sa.Column('owner_user_id', mysql.BIGINT(unsigned=True), nullable=True),
    sa.Column('bucket_name', sa.String(length=63), nullable=False),
    sa.Column('object_key', sa.String(length=512), nullable=False),
    sa.Column('object_version_id', sa.String(length=255), nullable=True),
    sa.Column('original_filename', sa.String(length=255), nullable=True),
    sa.Column('content_type', sa.String(length=127), nullable=False),
    sa.Column('size_bytes', mysql.BIGINT(unsigned=True), nullable=False),
    sa.Column('sha256', mysql.CHAR(length=64), nullable=True),
    sa.Column('etag', sa.String(length=128), nullable=True),
    sa.Column('purpose', sa.Enum('chat_attachment', 'knowledge_upload', 'avatar', name='file_purpose'), nullable=False),
    sa.Column('visibility', sa.Enum('private', 'internal', name='file_visibility'), nullable=False),
    sa.Column('scan_status', sa.Enum('pending', 'clean', 'rejected', 'quarantine', name='file_scan_status'), nullable=False),
    sa.Column('lifecycle_status', sa.Enum('active', 'deleting', 'deleted', name='file_lifecycle_status'), nullable=False),
    sa.Column('retention_until', mysql.DATETIME(fsp=3), nullable=True),
    sa.Column('deleted_at', mysql.DATETIME(fsp=3), nullable=True),
    sa.Column('id', mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
    sa.Column('public_id', mysql.CHAR(length=36), nullable=False),
    sa.Column('created_at', mysql.DATETIME(fsp=3), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', mysql.DATETIME(fsp=3), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['owner_user_id'], ['users.id'], name=op.f('fk_file_objects_owner_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_file_objects')),
    sa.UniqueConstraint('bucket_name', 'object_key', name='uq_file_objects_bucket_key'),
    sa.UniqueConstraint('public_id', name=op.f('uq_file_objects_public_id'))
    )
    op.create_index('ix_file_objects_owner_created', 'file_objects', ['owner_user_id', 'created_at'], unique=False)
    op.create_index('ix_file_objects_scan_created', 'file_objects', ['scan_status', 'created_at'], unique=False)
    op.create_table('file_access_logs',
    sa.Column('file_object_id', mysql.BIGINT(unsigned=True), nullable=False),
    sa.Column('actor_user_id', mysql.BIGINT(unsigned=True), nullable=True),
    sa.Column('action', sa.String(length=32), nullable=False),
    sa.Column('result', sa.String(length=16), nullable=False),
    sa.Column('request_id', sa.String(length=64), nullable=True),
    sa.Column('id', mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
    sa.Column('public_id', mysql.CHAR(length=36), nullable=False),
    sa.Column('created_at', mysql.DATETIME(fsp=3), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', mysql.DATETIME(fsp=3), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['actor_user_id'], ['users.id'], name=op.f('fk_file_access_logs_actor_user_id_users'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['file_object_id'], ['file_objects.id'], name=op.f('fk_file_access_logs_file_object_id_file_objects'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_file_access_logs')),
    sa.UniqueConstraint('public_id', name=op.f('uq_file_access_logs_public_id'))
    )
    op.create_index('ix_file_access_logs_file_created', 'file_access_logs', ['file_object_id', 'created_at'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_file_access_logs_file_created', table_name='file_access_logs')
    op.drop_table('file_access_logs')
    op.drop_index('ix_file_objects_scan_created', table_name='file_objects')
    op.drop_index('ix_file_objects_owner_created', table_name='file_objects')
    op.drop_table('file_objects')

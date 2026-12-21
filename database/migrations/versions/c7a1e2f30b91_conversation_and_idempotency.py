"""conversations / messages / executions / events / idempotency

DB-03：会话与消息（V2.3 §14.4）
  - conversations / messages / message_sources / message_attachments
  - agent_executions / agent_execution_events（SSE 断线恢复依据）
  - idempotency_keys（§14.5）

ADR-011：暂不引入 LangGraph，agent_executions 不建 thread_id/checkpoint 列。

Revision ID: c7a1e2f30b91
Revises: b72141c664c1
Create Date: 2026-12-21 18:05:12.004311
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = 'c7a1e2f30b91'
down_revision: str | None = 'b72141c664c1'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PUBLIC_ID = mysql.CHAR(length=36)
_TS = mysql.DATETIME(fsp=3)


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column('created_at', _TS, server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', _TS, server_default=sa.text('now()'), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        'conversations',
        sa.Column('user_id', mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column('title', sa.String(length=200), nullable=True),
        sa.Column(
            'status',
            sa.Enum('active', 'archived', 'deleted', name='conversation_status'),
            nullable=False,
        ),
        sa.Column('last_message_at', _TS, nullable=True),
        sa.Column('deleted_at', _TS, nullable=True),
        sa.Column('id', mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column('public_id', _PUBLIC_ID, nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ['user_id'], ['users.id'],
            name=op.f('fk_conversations_user_id_users'), ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_conversations')),
        sa.UniqueConstraint('public_id', name=op.f('uq_conversations_public_id')),
    )
    op.create_index(
        'ix_conversations_user_last', 'conversations', ['user_id', 'last_message_at'], unique=False
    )

    op.create_table(
        'agent_executions',
        sa.Column('user_id', mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column('conversation_id', mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column('input_message_id', mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column('output_message_id', mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column('graph_name', sa.String(length=80), nullable=False),
        sa.Column('graph_version', sa.String(length=40), nullable=False),
        sa.Column(
            'status',
            sa.Enum(
                'queued', 'running', 'succeeded', 'failed', 'cancelled',
                name='execution_status',
            ),
            nullable=False,
        ),
        sa.Column('started_at', _TS, nullable=True),
        sa.Column('finished_at', _TS, nullable=True),
        sa.Column('error_code', sa.String(length=64), nullable=True),
        sa.Column('trace_id', mysql.CHAR(length=32), nullable=False),
        sa.Column('id', mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column('public_id', _PUBLIC_ID, nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ['conversation_id'], ['conversations.id'],
            name=op.f('fk_agent_executions_conversation_id_conversations'), ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(
            ['user_id'], ['users.id'],
            name=op.f('fk_agent_executions_user_id_users'), ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_agent_executions')),
        sa.UniqueConstraint('public_id', name=op.f('uq_agent_executions_public_id')),
    )
    op.create_index(
        'ix_agent_executions_user_created', 'agent_executions', ['user_id', 'created_at'],
        unique=False,
    )
    op.create_index(
        'ix_agent_executions_status_created', 'agent_executions', ['status', 'created_at'],
        unique=False,
    )
    op.create_index(
        'ix_agent_executions_conversation', 'agent_executions', ['conversation_id', 'created_at'],
        unique=False,
    )

    op.create_table(
        'messages',
        sa.Column('conversation_id', mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column('user_id', mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column('agent_execution_id', mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column(
            'role',
            sa.Enum('user', 'assistant', 'system', name='message_role'),
            nullable=False,
        ),
        sa.Column('content_text', mysql.MEDIUMTEXT(), nullable=True),
        sa.Column('content_json', mysql.JSON(), nullable=True),
        sa.Column(
            'status',
            sa.Enum('streaming', 'completed', 'failed', 'cancelled', name='message_status'),
            nullable=False,
        ),
        sa.Column('model_provider', sa.String(length=64), nullable=True),
        sa.Column('model_name', sa.String(length=128), nullable=True),
        sa.Column('prompt_version', sa.String(length=64), nullable=True),
        sa.Column('token_input', sa.Integer(), nullable=True),
        sa.Column('token_output', sa.Integer(), nullable=True),
        sa.Column('latency_ms', sa.Integer(), nullable=True),
        sa.Column('sequence', sa.Integer(), nullable=False),
        sa.Column('id', mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column('public_id', _PUBLIC_ID, nullable=False),
        sa.Column('created_at', _TS, server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(
            ['agent_execution_id'], ['agent_executions.id'],
            name=op.f('fk_messages_agent_execution_id_agent_executions'), ondelete='SET NULL',
        ),
        sa.ForeignKeyConstraint(
            ['conversation_id'], ['conversations.id'],
            name=op.f('fk_messages_conversation_id_conversations'), ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(
            ['user_id'], ['users.id'],
            name=op.f('fk_messages_user_id_users'), ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_messages')),
        sa.UniqueConstraint(
            'conversation_id', 'sequence', name='uq_messages_conversation_sequence'
        ),
        sa.UniqueConstraint('public_id', name=op.f('uq_messages_public_id')),
    )
    op.create_index('ix_messages_conversation_id', 'messages', ['conversation_id', 'id'], unique=False)
    op.create_index('ix_messages_user_created', 'messages', ['user_id', 'created_at'], unique=False)
    op.create_index('ix_messages_agent_execution', 'messages', ['agent_execution_id'], unique=False)

    # 循环外键：agent_executions <-> messages，建表后补齐
    op.create_foreign_key(
        'fk_agent_executions_input_message_id_messages', 'agent_executions', 'messages',
        ['input_message_id'], ['id'], ondelete='SET NULL',
    )
    op.create_foreign_key(
        'fk_agent_executions_output_message_id_messages', 'agent_executions', 'messages',
        ['output_message_id'], ['id'], ondelete='SET NULL',
    )

    op.create_table(
        'message_sources',
        sa.Column('message_id', mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column('source_type', sa.String(length=32), nullable=False),
        sa.Column('source_ref', sa.String(length=128), nullable=True),
        sa.Column('title', sa.String(length=200), nullable=False),
        sa.Column('snippet', sa.String(length=500), nullable=True),
        sa.Column('source_url', sa.String(length=512), nullable=True),
        sa.Column('rank', sa.Integer(), nullable=False),
        sa.Column('id', mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column('public_id', _PUBLIC_ID, nullable=False),
        sa.Column('created_at', _TS, server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(
            ['message_id'], ['messages.id'],
            name=op.f('fk_message_sources_message_id_messages'), ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_message_sources')),
        sa.UniqueConstraint('public_id', name=op.f('uq_message_sources_public_id')),
    )
    op.create_index('ix_message_sources_message', 'message_sources', ['message_id', 'rank'], unique=False)

    op.create_table(
        'message_attachments',
        sa.Column('message_id', mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column('file_object_id', mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column('attachment_role', sa.String(length=24), nullable=False),
        sa.Column('id', mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column('public_id', _PUBLIC_ID, nullable=False),
        sa.Column('created_at', _TS, server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(
            ['file_object_id'], ['file_objects.id'],
            name=op.f('fk_message_attachments_file_object_id_file_objects'), ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(
            ['message_id'], ['messages.id'],
            name=op.f('fk_message_attachments_message_id_messages'), ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_message_attachments')),
        sa.UniqueConstraint(
            'message_id', 'file_object_id', name='uq_message_attachments_message_file'
        ),
        sa.UniqueConstraint('public_id', name=op.f('uq_message_attachments_public_id')),
    )
    op.create_index(
        'ix_message_attachments_file', 'message_attachments', ['file_object_id'], unique=False
    )

    op.create_table(
        'agent_execution_events',
        sa.Column('execution_id', mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column('sequence', sa.Integer(), nullable=False),
        sa.Column('event_type', sa.String(length=32), nullable=False),
        sa.Column('payload', mysql.JSON(), nullable=True),
        sa.Column('id', mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column('public_id', _PUBLIC_ID, nullable=False),
        sa.Column('created_at', _TS, server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(
            ['execution_id'], ['agent_executions.id'],
            name=op.f('fk_agent_execution_events_execution_id_agent_executions'),
            ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_agent_execution_events')),
        sa.UniqueConstraint('execution_id', 'sequence', name='uq_agent_execution_events_seq'),
        sa.UniqueConstraint('public_id', name=op.f('uq_agent_execution_events_public_id')),
    )

    op.create_table(
        'idempotency_keys',
        sa.Column('id', mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column('scope', sa.String(length=160), nullable=False),
        sa.Column('idempotency_key', sa.String(length=128), nullable=False),
        sa.Column('request_hash', mysql.CHAR(length=64), nullable=False),
        sa.Column('response_status', sa.SmallInteger(), nullable=True),
        sa.Column('response_json', mysql.JSON(), nullable=True),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('expires_at', _TS, nullable=False),
        sa.Column('created_at', _TS, server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_idempotency_keys')),
        sa.UniqueConstraint('scope', 'idempotency_key', name='uq_idempotency_scope_key'),
    )
    op.create_index('ix_idempotency_expiry', 'idempotency_keys', ['expires_at'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_idempotency_expiry', table_name='idempotency_keys')
    op.drop_table('idempotency_keys')
    op.drop_table('agent_execution_events')
    op.drop_index('ix_message_attachments_file', table_name='message_attachments')
    op.drop_table('message_attachments')
    op.drop_index('ix_message_sources_message', table_name='message_sources')
    op.drop_table('message_sources')
    op.drop_index('ix_messages_agent_execution', table_name='messages')
    op.drop_index('ix_messages_user_created', table_name='messages')
    op.drop_index('ix_messages_conversation_id', table_name='messages')
    op.drop_constraint(
        'fk_agent_executions_output_message_id_messages', 'agent_executions', type_='foreignkey'
    )
    op.drop_constraint(
        'fk_agent_executions_input_message_id_messages', 'agent_executions', type_='foreignkey'
    )
    op.drop_table('messages')
    op.drop_index('ix_agent_executions_conversation', table_name='agent_executions')
    op.drop_index('ix_agent_executions_status_created', table_name='agent_executions')
    op.drop_index('ix_agent_executions_user_created', table_name='agent_executions')
    op.drop_table('agent_executions')
    op.drop_index('ix_conversations_user_last', table_name='conversations')
    op.drop_table('conversations')

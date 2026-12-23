"""agent_pending_actions（阶段 5：HITL 待确认动作）

Revision ID: 3f9a1c72d4be
Revises: 126637c4d790
Create Date: 2026-12-23 10:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "3f9a1c72d4be"
down_revision: str | None = "126637c4d790"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "agent_pending_actions",
        sa.Column("user_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("conversation_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("execution_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("thread_id", sa.String(length=36), nullable=False),
        sa.Column("capability", sa.String(length=32), nullable=False),
        sa.Column("action_type", sa.String(length=64), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=True),
        sa.Column("prompt_text", sa.String(length=500), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "approved",
                "rejected",
                "expired",
                "executed",
                "failed",
                name="pending_action_status",
            ),
            nullable=False,
        ),
        sa.Column("expires_at", mysql.DATETIME(fsp=3), nullable=False),
        sa.Column("decided_at", mysql.DATETIME(fsp=3), nullable=True),
        sa.Column("decided_source", sa.String(length=20), nullable=True),
        sa.Column("result_json", sa.JSON(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("idempotency_key", sa.String(length=160), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("public_id", mysql.CHAR(length=36), nullable=False),
        sa.Column(
            "created_at", mysql.DATETIME(fsp=3), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column(
            "updated_at", mysql.DATETIME(fsp=3), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["conversations.id"],
            name=op.f("fk_agent_pending_actions_conversation_id_conversations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["execution_id"],
            ["agent_executions.id"],
            name=op.f("fk_agent_pending_actions_execution_id_agent_executions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_agent_pending_actions_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_pending_actions")),
        sa.UniqueConstraint("public_id", name=op.f("uq_agent_pending_actions_public_id")),
        sa.UniqueConstraint(
            "idempotency_key", name="uq_agent_pending_actions_idem"
        ),
    )
    op.create_index(
        "ix_agent_pending_actions_user_status",
        "agent_pending_actions",
        ["user_id", "status"],
        unique=False,
    )
    op.create_index(
        "ix_agent_pending_actions_execution",
        "agent_pending_actions",
        ["execution_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_agent_pending_actions_execution", table_name="agent_pending_actions")
    op.drop_index("ix_agent_pending_actions_user_status", table_name="agent_pending_actions")
    op.drop_table("agent_pending_actions")

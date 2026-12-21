"""safety_assessments / model_call_logs

Step 7（阶段 5 Model Gateway 与 Safety 基础链路）：
  - safety_assessments：输入/输出安全检查的评估记录（DB-05 的 Safety 子集）
  - model_call_logs：模型调用元数据（Provider、模型版本、Prompt 版本、Token、延迟）

约定：
  - 评估只存规则编码，不存原始敏感文本；
  - 模型调用日志不存 Prompt 正文与用户消息；
  - 日志表与业务表的关联列不建外键，业务记录删除后仍可对账。

ADR-019：阶段 5 仅启用本地 stub 适配器，未接入外部模型；
Safety 策略为开发期规则基线（v0），生产启用前须完成专业评审（DEC-005）。

Revision ID: e5c3d9a71b24
Revises: c7a1e2f30b91
Create Date: 2026-12-21 20:10:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "e5c3d9a71b24"
down_revision: str | None = "c7a1e2f30b91"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PUBLIC_ID = mysql.CHAR(length=36)
_TS = mysql.DATETIME(fsp=3)


def upgrade() -> None:
    op.create_table(
        "model_call_logs",
        sa.Column("user_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("conversation_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("agent_execution_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model_name", sa.String(length=128), nullable=False),
        sa.Column("model_version", sa.String(length=64), nullable=False),
        sa.Column("model_profile", sa.String(length=64), nullable=False),
        sa.Column("prompt_code", sa.String(length=64), nullable=False),
        sa.Column("prompt_version", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("token_input", sa.Integer(), nullable=True),
        sa.Column("token_output", sa.Integer(), nullable=True),
        sa.Column("trace_id", mysql.CHAR(length=32), nullable=True),
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("public_id", _PUBLIC_ID, nullable=False),
        sa.Column("created_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_model_call_logs")),
        sa.UniqueConstraint("public_id", name=op.f("uq_model_call_logs_public_id")),
    )
    op.create_index(
        "ix_model_call_logs_status_created",
        "model_call_logs",
        ["status", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_model_call_logs_execution",
        "model_call_logs",
        ["agent_execution_id"],
        unique=False,
    )

    op.create_table(
        "safety_assessments",
        sa.Column("user_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("conversation_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("message_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("source_type", sa.String(length=30), nullable=False),
        sa.Column("policy_version", sa.String(length=64), nullable=False),
        sa.Column("assessment_result", sa.String(length=24), nullable=False),
        sa.Column("risk_level", sa.String(length=8), nullable=False),
        sa.Column("confidence", sa.Numeric(precision=6, scale=5), nullable=True),
        sa.Column("reason_codes", sa.JSON(), nullable=True),
        sa.Column("decision_source", sa.String(length=24), nullable=False),
        sa.Column("trace_id", mysql.CHAR(length=32), nullable=True),
        sa.Column("assessed_at", _TS, nullable=False),
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("public_id", _PUBLIC_ID, nullable=False),
        sa.Column("created_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_safety_assessments_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["conversations.id"],
            name=op.f("fk_safety_assessments_conversation_id_conversations"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["messages.id"],
            name=op.f("fk_safety_assessments_message_id_messages"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_safety_assessments")),
        sa.UniqueConstraint("public_id", name=op.f("uq_safety_assessments_public_id")),
    )
    op.create_index(
        "ix_safety_assessments_user_created",
        "safety_assessments",
        ["user_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_safety_assessments_risk_created",
        "safety_assessments",
        ["risk_level", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_safety_assessments_message",
        "safety_assessments",
        ["message_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_safety_assessments_message", table_name="safety_assessments")
    op.drop_index("ix_safety_assessments_risk_created", table_name="safety_assessments")
    op.drop_index("ix_safety_assessments_user_created", table_name="safety_assessments")
    op.drop_table("safety_assessments")

    op.drop_index("ix_model_call_logs_execution", table_name="model_call_logs")
    op.drop_index("ix_model_call_logs_status_created", table_name="model_call_logs")
    op.drop_table("model_call_logs")

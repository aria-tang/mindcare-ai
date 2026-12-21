"""conversation memory、outbox_events 与记忆授权范围

Step 8（阶段 6 Conversation Memory）：
  - memories / memory_versions / memory_sources / memory_events：原子记忆事实、版本与来源；
  - memory_summaries / memory_summary_sources：阶段摘要与可追溯来源；
  - memory_settings：用户记忆开关（默认关闭）；
  - memory_access_logs：记忆访问留痕；
  - outbox_events：Transactional Outbox，供阶段 7 的 Milvus 索引同步消费；
  - consent_records.consent_type 增加 long_term_memory / sensitive_memory（§21.5.1）。

约定：
  - MySQL 是记忆事实唯一权威源，索引状态只表示"待同步"，不伪造已同步；
  - 删除为逻辑删除，检索入口先按 status 阻断，再由 Outbox 清理派生索引。

ADR-021：阶段 6 采用本地规则式提取 + MySQL 关键词检索；向量检索与 Outbox
发布器在阶段 7（Knowledge/RAG）接入。

Revision ID: a7b8c9d0e1f2
Revises: e5c3d9a71b24
Create Date: 2026-12-21 21:40:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "a7b8c9d0e1f2"
down_revision: str | None = "e5c3d9a71b24"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PUBLIC_ID = mysql.CHAR(length=36)
_TS = mysql.DATETIME(fsp=3)
_BIGINT = mysql.BIGINT(unsigned=True)


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column("created_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", _TS, server_default=sa.text("now()"), nullable=False),
    ]


def upgrade() -> None:
    op.execute(
        "ALTER TABLE consent_records MODIFY consent_type "
        "ENUM('privacy_policy','terms_of_service','sensitive_data_processing',"
        "'ai_disclaimer','marketing','research_reuse',"
        "'long_term_memory','sensitive_memory') NOT NULL"
    )

    op.create_table(
        "memory_settings",
        sa.Column("user_id", _BIGINT, nullable=False),
        sa.Column("extraction_enabled", sa.Boolean(), nullable=False),
        sa.Column("retrieval_enabled", sa.Boolean(), nullable=False),
        sa.Column("id", _BIGINT, autoincrement=True, nullable=False),
        sa.Column("public_id", _PUBLIC_ID, nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_memory_settings_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_memory_settings")),
        sa.UniqueConstraint("user_id", name=op.f("uq_memory_settings_user_id")),
        sa.UniqueConstraint("public_id", name=op.f("uq_memory_settings_public_id")),
    )

    op.create_table(
        "memories",
        sa.Column("user_id", _BIGINT, nullable=False),
        sa.Column(
            "memory_type",
            sa.Enum(
                "preference", "goal", "context", "relationship", name="memory_type"
            ),
            nullable=False,
        ),
        sa.Column("content", sa.String(length=200), nullable=False),
        sa.Column("summary", sa.String(length=200), nullable=True),
        sa.Column("confidence", sa.Numeric(precision=5, scale=4), nullable=True),
        sa.Column(
            "source_type",
            sa.Enum(
                "user_confirmed",
                "user_stated",
                "model_inferred",
                "system",
                name="memory_source_type",
            ),
            nullable=False,
        ),
        sa.Column("source_conversation_id", _BIGINT, nullable=True),
        sa.Column("source_message_id", _BIGINT, nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "candidate",
                "pending_confirmation",
                "active",
                "superseded",
                "expired",
                "rejected",
                "deleted",
                name="memory_status",
            ),
            nullable=False,
        ),
        sa.Column(
            "sensitivity_level",
            sa.Enum("normal", "sensitive", "restricted", name="memory_sensitivity"),
            nullable=False,
        ),
        sa.Column(
            "index_status",
            sa.Enum(
                "pending_sync",
                "synced",
                "delete_pending",
                "deleted",
                name="memory_index_status",
            ),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("valid_from", _TS, nullable=True),
        sa.Column("valid_until", _TS, nullable=True),
        sa.Column("last_confirmed_at", _TS, nullable=True),
        sa.Column("deleted_at", _TS, nullable=True),
        sa.Column("id", _BIGINT, autoincrement=True, nullable=False),
        sa.Column("public_id", _PUBLIC_ID, nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["source_conversation_id"],
            ["conversations.id"],
            name=op.f("fk_memories_source_conversation_id_conversations"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["source_message_id"],
            ["messages.id"],
            name=op.f("fk_memories_source_message_id_messages"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_memories_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_memories")),
        sa.UniqueConstraint("public_id", name=op.f("uq_memories_public_id")),
    )
    op.create_index(
        "ix_memories_user_status_type",
        "memories",
        ["user_id", "status", "memory_type"],
        unique=False,
    )
    op.create_index(
        "ix_memories_user_updated", "memories", ["user_id", "updated_at"], unique=False
    )

    op.create_table(
        "memory_versions",
        sa.Column("memory_id", _BIGINT, nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("content", sa.String(length=200), nullable=False),
        sa.Column("memory_type", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("change_type", sa.String(length=24), nullable=False),
        sa.Column("actor_type", sa.String(length=16), nullable=False),
        sa.Column("actor_id", sa.String(length=64), nullable=True),
        sa.Column("reason", sa.String(length=200), nullable=True),
        sa.Column("id", _BIGINT, autoincrement=True, nullable=False),
        sa.Column("public_id", _PUBLIC_ID, nullable=False),
        sa.Column("created_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["memory_id"],
            ["memories.id"],
            name=op.f("fk_memory_versions_memory_id_memories"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_memory_versions")),
        sa.UniqueConstraint(
            "memory_id", "version", name=op.f("uq_memory_versions_memory_version")
        ),
        sa.UniqueConstraint("public_id", name=op.f("uq_memory_versions_public_id")),
    )
    op.create_index(
        "ix_memory_versions_memory_created",
        "memory_versions",
        ["memory_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "memory_sources",
        sa.Column("memory_id", _BIGINT, nullable=False),
        sa.Column("source_type", sa.String(length=24), nullable=False),
        sa.Column("conversation_id", _BIGINT, nullable=True),
        sa.Column("message_id", _BIGINT, nullable=True),
        sa.Column("evidence_excerpt", sa.String(length=200), nullable=True),
        sa.Column("id", _BIGINT, autoincrement=True, nullable=False),
        sa.Column("public_id", _PUBLIC_ID, nullable=False),
        sa.Column("created_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["conversations.id"],
            name=op.f("fk_memory_sources_conversation_id_conversations"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["memory_id"],
            ["memories.id"],
            name=op.f("fk_memory_sources_memory_id_memories"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["messages.id"],
            name=op.f("fk_memory_sources_message_id_messages"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_memory_sources")),
        sa.UniqueConstraint("public_id", name=op.f("uq_memory_sources_public_id")),
    )
    op.create_index("ix_memory_sources_memory", "memory_sources", ["memory_id"], unique=False)

    op.create_table(
        "memory_events",
        sa.Column("memory_id", _BIGINT, nullable=True),
        sa.Column("user_id", _BIGINT, nullable=False),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("before_json", sa.JSON(), nullable=True),
        sa.Column("after_json", sa.JSON(), nullable=True),
        sa.Column("actor_type", sa.String(length=16), nullable=False),
        sa.Column("actor_id", sa.String(length=64), nullable=True),
        sa.Column("reason", sa.String(length=200), nullable=True),
        sa.Column("id", _BIGINT, autoincrement=True, nullable=False),
        sa.Column("public_id", _PUBLIC_ID, nullable=False),
        sa.Column("created_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["memory_id"],
            ["memories.id"],
            name=op.f("fk_memory_events_memory_id_memories"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_memory_events_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_memory_events")),
        sa.UniqueConstraint("public_id", name=op.f("uq_memory_events_public_id")),
    )
    op.create_index(
        "ix_memory_events_memory_created",
        "memory_events",
        ["memory_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_memory_events_user_created", "memory_events", ["user_id", "created_at"], unique=False
    )

    op.create_table(
        "memory_summaries",
        sa.Column("user_id", _BIGINT, nullable=False),
        sa.Column("conversation_id", _BIGINT, nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("summary_text", mysql.TEXT(), nullable=False),
        sa.Column("message_count", sa.Integer(), nullable=False),
        sa.Column("period_start", _TS, nullable=True),
        sa.Column("period_end", _TS, nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("id", _BIGINT, autoincrement=True, nullable=False),
        sa.Column("public_id", _PUBLIC_ID, nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["conversations.id"],
            name=op.f("fk_memory_summaries_conversation_id_conversations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_memory_summaries_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_memory_summaries")),
        sa.UniqueConstraint(
            "conversation_id",
            "version",
            name=op.f("uq_memory_summaries_conversation_version"),
        ),
        sa.UniqueConstraint("public_id", name=op.f("uq_memory_summaries_public_id")),
    )
    op.create_index(
        "ix_memory_summaries_user_created",
        "memory_summaries",
        ["user_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "memory_summary_sources",
        sa.Column("summary_id", _BIGINT, nullable=False),
        sa.Column("message_id", _BIGINT, nullable=True),
        sa.Column("message_sequence", sa.Integer(), nullable=True),
        sa.Column("id", _BIGINT, autoincrement=True, nullable=False),
        sa.Column("created_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["messages.id"],
            name=op.f("fk_memory_summary_sources_message_id_messages"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["summary_id"],
            ["memory_summaries.id"],
            name=op.f("fk_memory_summary_sources_summary_id_memory_summaries"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_memory_summary_sources")),
    )
    op.create_index(
        "ix_memory_summary_sources_summary",
        "memory_summary_sources",
        ["summary_id"],
        unique=False,
    )

    op.create_table(
        "memory_access_logs",
        sa.Column("memory_id", _BIGINT, nullable=True),
        sa.Column("user_id", _BIGINT, nullable=False),
        sa.Column("conversation_id", _BIGINT, nullable=True),
        sa.Column("access_type", sa.String(length=24), nullable=False),
        sa.Column("trace_id", mysql.CHAR(length=32), nullable=True),
        sa.Column("id", _BIGINT, autoincrement=True, nullable=False),
        sa.Column("public_id", _PUBLIC_ID, nullable=False),
        sa.Column("created_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["conversations.id"],
            name=op.f("fk_memory_access_logs_conversation_id_conversations"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["memory_id"],
            ["memories.id"],
            name=op.f("fk_memory_access_logs_memory_id_memories"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_memory_access_logs_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_memory_access_logs")),
        sa.UniqueConstraint("public_id", name=op.f("uq_memory_access_logs_public_id")),
    )
    op.create_index(
        "ix_memory_access_logs_user_created",
        "memory_access_logs",
        ["user_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_memory_access_logs_memory", "memory_access_logs", ["memory_id"], unique=False
    )

    op.create_table(
        "outbox_events",
        sa.Column("aggregate_type", sa.String(length=40), nullable=False),
        sa.Column("aggregate_id", sa.String(length=64), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("available_at", _TS, nullable=False),
        sa.Column("published_at", _TS, nullable=True),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column("id", _BIGINT, autoincrement=True, nullable=False),
        sa.Column("event_id", mysql.CHAR(length=36), nullable=False),
        sa.Column("created_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_outbox_events")),
        sa.UniqueConstraint("event_id", name=op.f("uq_outbox_events_event_id")),
    )
    op.create_index(
        "ix_outbox_events_status_available",
        "outbox_events",
        ["status", "available_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_outbox_events_status_available", table_name="outbox_events")
    op.drop_table("outbox_events")

    op.drop_index("ix_memory_access_logs_memory", table_name="memory_access_logs")
    op.drop_index("ix_memory_access_logs_user_created", table_name="memory_access_logs")
    op.drop_table("memory_access_logs")

    op.drop_index("ix_memory_summary_sources_summary", table_name="memory_summary_sources")
    op.drop_table("memory_summary_sources")

    op.drop_index("ix_memory_summaries_user_created", table_name="memory_summaries")
    op.drop_table("memory_summaries")

    op.drop_index("ix_memory_events_user_created", table_name="memory_events")
    op.drop_index("ix_memory_events_memory_created", table_name="memory_events")
    op.drop_table("memory_events")

    op.drop_index("ix_memory_sources_memory", table_name="memory_sources")
    op.drop_table("memory_sources")

    op.drop_index("ix_memory_versions_memory_created", table_name="memory_versions")
    op.drop_table("memory_versions")

    op.drop_index("ix_memories_user_updated", table_name="memories")
    op.drop_index("ix_memories_user_status_type", table_name="memories")
    op.drop_table("memories")

    op.drop_table("memory_settings")

    op.execute(
        "ALTER TABLE consent_records MODIFY consent_type "
        "ENUM('privacy_policy','terms_of_service','sensitive_data_processing',"
        "'ai_disclaimer','marketing','research_reuse') NOT NULL"
    )

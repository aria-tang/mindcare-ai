"""knowledge content source & review（阶段 6：内容来源与审核门禁）

Revision ID: 5c1e7b2a9d43
Revises: 3f9a1c72d4be
Create Date: 2026-12-23 11:00:00.000000

变更说明：
  - `knowledge_documents` 增加来源（标题/机构/链接/发布日期）、适用范围、版权说明；
  - 增加 `review_status` 与审核人/审核时间：只有 approved 且 active 的文档可被检索；
  - 新增 `knowledge_document_reviews` 追加式审核记录表。

存量数据：默认 review_status=draft（不会立即进入检索），需按流程重新审核后上线。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "5c1e7b2a9d43"
down_revision: str | None = "3f9a1c72d4be"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "knowledge_documents", sa.Column("source_title", sa.String(length=300), nullable=True)
    )
    op.add_column(
        "knowledge_documents", sa.Column("source_publisher", sa.String(length=200), nullable=True)
    )
    op.add_column(
        "knowledge_documents", sa.Column("source_url", sa.String(length=500), nullable=True)
    )
    op.add_column(
        "knowledge_documents", sa.Column("source_published_on", sa.Date(), nullable=True)
    )
    op.add_column(
        "knowledge_documents", sa.Column("applicable_scope", sa.String(length=300), nullable=True)
    )
    op.add_column(
        "knowledge_documents", sa.Column("copyright_note", sa.String(length=300), nullable=True)
    )
    op.add_column(
        "knowledge_documents",
        sa.Column(
            "review_status",
            sa.Enum(
                "draft",
                "pending",
                "approved",
                "rejected",
                name="knowledge_review_status",
            ),
            nullable=False,
            server_default="draft",
        ),
    )
    # 存量行统一落到 draft；随后去掉 server_default，保持与模型定义一致
    op.execute("UPDATE knowledge_documents SET review_status = 'draft' WHERE review_status = ''")
    op.alter_column(
        "knowledge_documents",
        "review_status",
        existing_type=sa.Enum(
            "draft",
            "pending",
            "approved",
            "rejected",
            name="knowledge_review_status",
        ),
        existing_nullable=False,
        server_default=None,
    )
    op.add_column(
        "knowledge_documents",
        sa.Column("reviewed_by_admin_id", mysql.BIGINT(unsigned=True), nullable=True),
    )
    op.add_column(
        "knowledge_documents",
        sa.Column("reviewed_at", mysql.DATETIME(fsp=3), nullable=True),
    )
    op.create_foreign_key(
        op.f("fk_knowledge_documents_reviewed_by_admin_id_admin_users"),
        "knowledge_documents",
        "admin_users",
        ["reviewed_by_admin_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_knowledge_documents_review_status",
        "knowledge_documents",
        ["review_status"],
        unique=False,
    )

    op.create_table(
        "knowledge_document_reviews",
        sa.Column("document_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("document_version", sa.Integer(), nullable=True),
        sa.Column("reviewer_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column(
            "decision",
            sa.Enum(
                "draft",
                "pending",
                "approved",
                "rejected",
                name="knowledge_review_decision",
            ),
            nullable=False,
        ),
        sa.Column("comment", sa.String(length=500), nullable=True),
        sa.Column("reviewed_at", mysql.DATETIME(fsp=3), nullable=False),
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("public_id", mysql.CHAR(length=36), nullable=False),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=3),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            mysql.DATETIME(fsp=3),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["knowledge_documents.id"],
            name=op.f(
                "fk_knowledge_document_reviews_document_id_knowledge_documents"
            ),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["reviewer_id"],
            ["admin_users.id"],
            name=op.f("fk_knowledge_document_reviews_reviewer_id_admin_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_knowledge_document_reviews")),
        sa.UniqueConstraint(
            "public_id", name=op.f("uq_knowledge_document_reviews_public_id")
        ),
    )
    op.create_index(
        "ix_knowledge_document_reviews_document",
        "knowledge_document_reviews",
        ["document_id", "reviewed_at"],
        unique=False,
    )
    op.create_index(
        "ix_knowledge_document_reviews_decision",
        "knowledge_document_reviews",
        ["decision", "reviewed_at"],
        unique=False,
    )


def downgrade() -> None:
    # 索引随表一起删除（MySQL 不允许先删被外键依赖的索引）
    op.drop_table("knowledge_document_reviews")

    op.drop_index("ix_knowledge_documents_review_status", table_name="knowledge_documents")
    op.drop_constraint(
        op.f("fk_knowledge_documents_reviewed_by_admin_id_admin_users"),
        "knowledge_documents",
        type_="foreignkey",
    )
    op.drop_column("knowledge_documents", "reviewed_at")
    op.drop_column("knowledge_documents", "reviewed_by_admin_id")
    op.drop_column("knowledge_documents", "review_status")
    op.drop_column("knowledge_documents", "copyright_note")
    op.drop_column("knowledge_documents", "applicable_scope")
    op.drop_column("knowledge_documents", "source_published_on")
    op.drop_column("knowledge_documents", "source_url")
    op.drop_column("knowledge_documents", "source_publisher")
    op.drop_column("knowledge_documents", "source_title")

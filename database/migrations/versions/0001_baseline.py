"""baseline：DB-01 基础设施基线。

本版本不创建业务表，仅建立 Alembic 版本基线。
验收：空库 upgrade 成功、字符集正确、重复 upgrade 无异常。

Revision ID: 0001_baseline
Revises:
Create Date: 2026-12-21
"""

from __future__ import annotations

from collections.abc import Sequence

revision: str = "0001_baseline"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass

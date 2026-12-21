"""DB-01 验收测试：连接、字符集、Alembic 版本、命名规范。

MySQL 不可用时自动跳过（例如仅跑单元测试）。
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from mindcare.infrastructure.db.base import NAMING_CONVENTION, Base, IdMixin, TimestampMixin
from mindcare.infrastructure.db.session import engine


def _db_available() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001
        return False


pytestmark = pytest.mark.skipif(not _db_available(), reason="MySQL 未启动，跳过集成测试")


def test_mysql_version_and_charset() -> None:
    with engine.connect() as conn:
        version = conn.execute(text("SELECT VERSION()")).scalar_one()
        charset = conn.execute(text("SELECT @@character_set_database")).scalar_one()
        collation = conn.execute(text("SELECT @@collation_database")).scalar_one()
    assert str(version).startswith("8.")
    assert charset == "utf8mb4"
    assert collation == "utf8mb4_0900_ai_ci"


def test_alembic_version_at_head() -> None:
    from pathlib import Path

    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    heads = set(ScriptDirectory.from_config(cfg).get_heads())

    with engine.connect() as conn:
        revision = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    assert revision in heads, f"数据库版本 {revision} 不在迁移 head {heads} 中"


def test_base_has_naming_convention() -> None:
    assert Base.metadata.naming_convention == NAMING_CONVENTION
    assert IdMixin.__annotations__["public_id"]
    assert TimestampMixin.__annotations__["created_at"]

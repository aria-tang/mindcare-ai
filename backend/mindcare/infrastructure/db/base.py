"""SQLAlchemy 声明基类与通用列 Mixin。

对齐总文档第三部分 §2 通用规范（ADR-005 修订）：
  - 主键 BIGINT UNSIGNED 自增，对外 CHAR(36) UUIDv4
  - 时间统一 UTC，DATETIME(3)
  - 核心表包含 created_at / updated_at
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import MetaData, func
from sqlalchemy.dialects.mysql import BIGINT, CHAR, DATETIME
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from mindcare.shared.utils.ids import new_uuid

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class IdMixin:
    """自增主键 + 对外 UUIDv4 公共 ID。"""

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    public_id: Mapped[str] = mapped_column(
        CHAR(36), nullable=False, unique=True, default=new_uuid
    )


class TimestampMixin:
    """创建 / 更新时间（UTC，毫秒精度）。"""

    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=3), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=3), nullable=False, server_default=func.now(), onupdate=func.now()
    )

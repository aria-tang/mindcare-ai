"""授权与知情同意记录（DB-02）。

对齐总文档：授权撤回必须留痕（追加式记录，不物理删除），可追溯版本与时间。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Enum, ForeignKey, Index, String
from sqlalchemy.dialects.mysql import BIGINT, DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from mindcare.infrastructure.db.base import Base, IdMixin, TimestampMixin
from mindcare.modules.consent.domain.enums import ConsentAction, ConsentType


class ConsentRecord(IdMixin, TimestampMixin, Base):
    __tablename__ = "consent_records"
    __table_args__ = (
        Index("ix_consent_user_type_time", "user_id", "consent_type", "occurred_at"),
    )

    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    consent_type: Mapped[ConsentType] = mapped_column(
        Enum(
            ConsentType,
            name="consent_type",
            native_enum=True,
            values_callable=lambda e: [m.value for m in e],
        ),
        nullable=False,
    )
    consent_version: Mapped[str] = mapped_column(String(32), nullable=False)
    action: Mapped[ConsentAction] = mapped_column(
        Enum(
            ConsentAction,
            name="consent_action",
            native_enum=True,
            values_callable=lambda e: [m.value for m in e],
        ),
        nullable=False,
    )
    occurred_at: Mapped[datetime] = mapped_column(DATETIME(fsp=3), nullable=False)
    evidence: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

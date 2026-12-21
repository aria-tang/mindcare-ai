"""Safety 评估记录 ORM（DB-05 的 Safety 基础子集）。

阶段 5 只落评估记录；事件、干预、资源核验与人工升级在后续阶段补充。
`reason_codes` 只存规则编码，不存原始敏感文本。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ForeignKey, Index, Numeric, String
from sqlalchemy.dialects.mysql import BIGINT, CHAR, DATETIME, JSON
from sqlalchemy.orm import Mapped, mapped_column

from mindcare.infrastructure.db.base import Base, IdMixin, TimestampMixin


class SafetyAssessment(IdMixin, TimestampMixin, Base):
    __tablename__ = "safety_assessments"
    __table_args__ = (
        Index("ix_safety_assessments_user_created", "user_id", "created_at"),
        Index("ix_safety_assessments_risk_created", "risk_level", "created_at"),
        Index("ix_safety_assessments_message", "message_id"),
    )

    user_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    conversation_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("conversations.id", ondelete="SET NULL"),
        nullable=True,
    )
    message_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("messages.id", ondelete="SET NULL"),
        nullable=True,
    )
    source_type: Mapped[str] = mapped_column(String(30), nullable=False)
    policy_version: Mapped[str] = mapped_column(String(64), nullable=False)
    assessment_result: Mapped[str] = mapped_column(String(24), nullable=False)
    risk_level: Mapped[str] = mapped_column(String(8), nullable=False)
    confidence: Mapped[float | None] = mapped_column(Numeric(6, 5), nullable=True)
    reason_codes: Mapped[list | None] = mapped_column(JSON, nullable=True)
    decision_source: Mapped[str] = mapped_column(String(24), nullable=False)
    trace_id: Mapped[str | None] = mapped_column(CHAR(32), nullable=True)
    assessed_at: Mapped[datetime] = mapped_column(DATETIME(fsp=3), nullable=False)

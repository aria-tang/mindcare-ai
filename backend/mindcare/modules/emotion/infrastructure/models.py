"""情绪记录 ORM 模型（V2.3 §4.3 / §5.4 / 阶段 3）。

存储职责：
  - `emotion_records`：一条情绪记录（分值、标签、短摘要、来源与状态）；
  - `emotion_record_events`：生命周期事件（提取/确认/拒绝/纠正/删除），只追加。

约束：
  - 候选不写入历史与趋势：只有 status=active 的记录参与查询与统计；
  - `(user_id, idempotency_key)` 唯一，重复提交同一键不产生重复记录；
  - 删除为逻辑删除，保留事件链以便追溯。
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.mysql import BIGINT, CHAR, DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from mindcare.infrastructure.db.base import Base, IdMixin, TimestampMixin
from mindcare.modules.emotion.domain.enums import (
    EmotionSourceType,
    EmotionStatus,
)


def _enum(py_enum: type, name: str) -> Enum:
    return Enum(
        py_enum,
        name=name,
        native_enum=True,
        values_callable=lambda e: [member.value for member in e],
    )


class EmotionRecord(IdMixin, TimestampMixin, Base):
    """情绪记录：候选 -> active ->（可选）deleted。"""

    __tablename__ = "emotion_records"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "idempotency_key", name="uq_emotion_records_user_idempotency"
        ),
        Index("ix_emotion_records_user_status_time", "user_id", "status", "occurred_at"),
        Index("ix_emotion_records_source_conversation", "source_conversation_id"),
    )

    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    occurred_at: Mapped[datetime] = mapped_column(DATETIME(fsp=3), nullable=False)
    mood_score: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    energy_score: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    emotion_tags: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    summary: Mapped[str] = mapped_column(String(200), nullable=False)
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4), nullable=True)
    source_type: Mapped[EmotionSourceType] = mapped_column(
        _enum(EmotionSourceType, "emotion_source_type"), nullable=False
    )
    source_conversation_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("conversations.id", ondelete="SET NULL"),
        nullable=True,
    )
    source_message_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("messages.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[EmotionStatus] = mapped_column(
        _enum(EmotionStatus, "emotion_status"), nullable=False
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    confirmed_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)


class EmotionRecordEvent(IdMixin, Base):
    """情绪记录事件（追加写，保证每一步可追溯）。"""

    __tablename__ = "emotion_record_events"
    __table_args__ = (
        UniqueConstraint(
            "record_id", "idempotency_key", name="uq_emotion_record_events_record_key"
        ),
        Index("ix_emotion_record_events_record_created", "record_id", "created_at"),
        Index("ix_emotion_record_events_user_created", "user_id", "created_at"),
    )

    record_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("emotion_records.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    before_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    after_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(CHAR(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=3), nullable=False, server_default=func.now()
    )

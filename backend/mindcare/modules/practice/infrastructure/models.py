"""Practice ORM 模型（V2.3 §5.9 / §5.12 / §14.6 / 阶段 9）。

存储职责：
  - `practice_sessions`：一次练习的会话状态、时间、时长与完成比例；
  - `practice_session_events`：过程事件（开始/暂停/继续/步骤/完成/跳过/放弃），追加写；
  - `practice_feedback`：练习后主观反馈与前后自评。

约束：
  - 会话只关联「已发布工具 + 已审核发布版本」，且只能由本人访问；
  - 事件通过 `(session_id, event_key)` 唯一约束保证重放幂等；
  - 自评量表范围与方向由领域层统一校验，自评不构成临床疗效结论。
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.mysql import BIGINT, CHAR, DATETIME, TEXT
from sqlalchemy.orm import Mapped, mapped_column

from mindcare.infrastructure.db.base import Base, IdMixin, TimestampMixin
from mindcare.modules.practice.domain.enums import (
    PracticeEventType,
    PracticeSessionStatus,
)


def _enum(py_enum: type, name: str) -> Enum:
    return Enum(
        py_enum,
        name=name,
        native_enum=True,
        values_callable=lambda e: [member.value for member in e],
    )


class PracticeSession(IdMixin, TimestampMixin, Base):
    """练习会话：状态机 + 时间/时长 + 关联工具版本与来源推荐。"""

    __tablename__ = "practice_sessions"
    __table_args__ = (
        Index("ix_practice_sessions_user_status", "user_id", "status", "created_at"),
        Index("ix_practice_sessions_tool", "tool_version_id", "created_at"),
    )

    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    # 成长目标/计划在后续阶段落地，这里只保留可空引用。
    goal_id: Mapped[int | None] = mapped_column(BIGINT(unsigned=True), nullable=True)
    plan_id: Mapped[int | None] = mapped_column(BIGINT(unsigned=True), nullable=True)
    tool_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("tools.id", ondelete="RESTRICT"), nullable=False
    )
    tool_version_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("tool_versions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    recommendation_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("tool_recommendations.id", ondelete="SET NULL"),
        nullable=True,
    )
    status: Mapped[PracticeSessionStatus] = mapped_column(
        _enum(PracticeSessionStatus, "practice_session_status"),
        nullable=False,
        default=PracticeSessionStatus.PENDING,
    )
    started_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_percent: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), nullable=False, default=Decimal("0.00")
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class PracticeSessionEvent(IdMixin, Base):
    """会话过程事件：只追加，不更新或删除，保证过程可追溯。"""

    __tablename__ = "practice_session_events"
    __table_args__ = (
        UniqueConstraint("session_id", "event_key", name="uq_practice_session_events_key"),
        Index("ix_practice_session_events_session_time", "session_id", "occurred_at"),
    )

    session_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("practice_sessions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    event_key: Mapped[str] = mapped_column(CHAR(36), nullable=False)
    event_type: Mapped[PracticeEventType] = mapped_column(
        _enum(PracticeEventType, "practice_event_type"), nullable=False
    )
    event_payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DATETIME(fsp=3), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=3), nullable=False, server_default=func.now()
    )


class PracticeFeedback(IdMixin, TimestampMixin, Base):
    """练习反馈：有用性/难度/前后自评与补充文字；每个会话一份（可更新）。"""

    __tablename__ = "practice_feedback"
    __table_args__ = (
        UniqueConstraint("session_id", name="uq_practice_feedback_session"),
        Index("ix_practice_feedback_user_created", "user_id", "created_at"),
    )

    session_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("practice_sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    usefulness_score: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    difficulty_score: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    mood_before: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    mood_after: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    feedback_text: Mapped[str | None] = mapped_column(TEXT, nullable=True)
    would_repeat: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

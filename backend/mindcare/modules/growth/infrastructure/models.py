"""成长目标 ORM 模型（V2.3 §5.13 / 阶段 3）。

存储职责：
  - `growth_goals`：目标的标题、状态、进度与来源；
  - `growth_goal_actions`：目标下的行动项，可关联已发布工具（可空）；
  - `growth_goal_events`：状态与行动项事件，只追加，保证可追溯。

约束：
  - 对话产生的目标只能是 draft，用户确认后才进入 active；
  - 行动项若关联工具，必须是「已发布工具 + 已审核版本」，禁止凭空编造；
  - `(user_id, idempotency_key)` 唯一，避免重复创建同一目标。
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Date,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.mysql import BIGINT, DATETIME, TEXT
from sqlalchemy.orm import Mapped, mapped_column

from mindcare.infrastructure.db.base import Base, IdMixin, TimestampMixin
from mindcare.modules.growth.domain.enums import (
    GrowthActionStatus,
    GrowthGoalStatus,
    GrowthSourceType,
)


def _enum(py_enum: type, name: str) -> Enum:
    return Enum(
        py_enum,
        name=name,
        native_enum=True,
        values_callable=lambda e: [member.value for member in e],
    )


class GrowthGoal(IdMixin, TimestampMixin, Base):
    """成长目标：draft -> active ->（暂停/完成/放弃）。"""

    __tablename__ = "growth_goals"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "idempotency_key", name="uq_growth_goals_user_idempotency"
        ),
        Index("ix_growth_goals_user_status_updated", "user_id", "status", "updated_at"),
    )

    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)
    status: Mapped[GrowthGoalStatus] = mapped_column(
        _enum(GrowthGoalStatus, "growth_goal_status"), nullable=False
    )
    progress_percent: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), nullable=False, default=Decimal("0.00")
    )
    target_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    source_type: Mapped[GrowthSourceType] = mapped_column(
        _enum(GrowthSourceType, "growth_source_type"), nullable=False
    )
    source_conversation_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("conversations.id", ondelete="SET NULL"),
        nullable=True,
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    confirmed_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)


class GrowthGoalAction(IdMixin, TimestampMixin, Base):
    """行动项：可关联「已发布工具 + 已审核版本」，也可只是自定义步骤。"""

    __tablename__ = "growth_goal_actions"
    __table_args__ = (
        Index("ix_growth_goal_actions_goal_order", "goal_id", "order_index"),
        Index("ix_growth_goal_actions_tool", "tool_id"),
    )

    goal_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("growth_goals.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(TEXT, nullable=True)
    tool_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("tools.id", ondelete="SET NULL"), nullable=True
    )
    tool_version_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("tool_versions.id", ondelete="SET NULL"),
        nullable=True,
    )
    practice_session_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("practice_sessions.id", ondelete="SET NULL"),
        nullable=True,
    )
    order_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[GrowthActionStatus] = mapped_column(
        _enum(GrowthActionStatus, "growth_action_status"),
        nullable=False,
        default=GrowthActionStatus.PENDING,
    )
    completed_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)


class GrowthGoalEvent(IdMixin, Base):
    """目标事件：状态迁移、行动项新增/完成等，只追加。"""

    __tablename__ = "growth_goal_events"
    __table_args__ = (
        Index("ix_growth_goal_events_goal_created", "goal_id", "created_at"),
        Index("ix_growth_goal_events_user_created", "user_id", "created_at"),
    )

    goal_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("growth_goals.id", ondelete="CASCADE"),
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
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=3), nullable=False, server_default=func.now()
    )

"""主动关怀 ORM 模型（V2.3 §5.8 / §12.3.8 / §14.7 / 阶段 10）。

存储职责：
  - `care_preferences`：用户启停、时区、静默时段与频控上限；
  - `care_plans`：定时或情境触发的关怀计划（含暂停/取消状态）；
  - `care_tasks`：调度任务，`dedupe_key` 唯一保证「同一事件/同一时段」不重复；
  - `care_interactions`：排期、顺延、投递、抑制、失败的追加式互动历史；
  - `care_feedback`：用户对某次关怀的反馈（有用/忽略/稍后/退订）。

约束：
  - 授权权威仍是 `consent_records`（ADR-021），本模块不复制可独立生效的授权状态；
  - 任务在投递前由应用层重新复核授权、计划状态、频控、静默时段与 Safety；
  - 通知正文不落任何用户原文，隐私口径见 `domain/policy.py`。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Enum,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.mysql import BIGINT, CHAR, DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from mindcare.infrastructure.db.base import Base, IdMixin, TimestampMixin
from mindcare.modules.care.domain.enums import (
    CareFeedbackAction,
    CareInteractionType,
    CarePlanStatus,
    CareTaskSource,
    CareTaskStatus,
    CareTriggerType,
)
from mindcare.modules.care.domain.policy import (
    DEFAULT_DAILY_LIMIT,
    DEFAULT_MIN_INTERVAL_HOURS,
    DEFAULT_QUIET_HOURS_END,
    DEFAULT_QUIET_HOURS_START,
    DEFAULT_TIMEZONE,
    DEFAULT_WEEKLY_LIMIT,
)


def _enum(py_enum: type, name: str) -> Enum:
    return Enum(
        py_enum,
        name=name,
        native_enum=True,
        values_callable=lambda e: [member.value for member in e],
    )


class CarePreference(IdMixin, TimestampMixin, Base):
    """用户关怀偏好：启停开关不是授权本身，授权以 `consent_records` 为准。"""

    __tablename__ = "care_preferences"
    __table_args__ = (UniqueConstraint("user_id", name="uq_care_preferences_user"),)

    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default=DEFAULT_TIMEZONE)
    quiet_hours_start: Mapped[str] = mapped_column(
        String(5), nullable=False, default=DEFAULT_QUIET_HOURS_START
    )
    quiet_hours_end: Mapped[str] = mapped_column(
        String(5), nullable=False, default=DEFAULT_QUIET_HOURS_END
    )
    daily_limit: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=DEFAULT_DAILY_LIMIT
    )
    weekly_limit: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=DEFAULT_WEEKLY_LIMIT
    )
    min_interval_hours: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=DEFAULT_MIN_INTERVAL_HOURS
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class CarePlan(IdMixin, TimestampMixin, Base):
    """关怀计划：定时窗口或情境事件触发，暂停后不再产生/发送任务。"""

    __tablename__ = "care_plans"
    __table_args__ = (
        Index("ix_care_plans_user_status", "user_id", "status"),
        Index("ix_care_plans_status_trigger", "status", "trigger_type"),
    )

    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    trigger_type: Mapped[CareTriggerType] = mapped_column(
        _enum(CareTriggerType, "care_trigger_type"), nullable=False
    )
    # 定时计划：{"times": ["09:00"], "weekdays": [1,2,3,4,5,6,7]}
    schedule_config: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # 情境计划：{"event": "practice_missed", "cooldown_hours": 24}
    context_config: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    status: Mapped[CarePlanStatus] = mapped_column(
        _enum(CarePlanStatus, "care_plan_status"),
        nullable=False,
        default=CarePlanStatus.ACTIVE,
    )
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default=DEFAULT_TIMEZONE)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    paused_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)


class CareTask(IdMixin, TimestampMixin, Base):
    """关怀任务：调度器幂等认领，投递前复核授权/计划/频控/Safety。"""

    __tablename__ = "care_tasks"
    __table_args__ = (
        UniqueConstraint("dedupe_key", name="uq_care_tasks_dedupe"),
        Index("ix_care_tasks_due", "status", "scheduled_at_utc"),
        Index("ix_care_tasks_user_created", "user_id", "created_at"),
        Index("ix_care_tasks_plan_status", "plan_id", "status"),
    )

    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    plan_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("care_plans.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[CareTaskStatus] = mapped_column(
        _enum(CareTaskStatus, "care_task_status"),
        nullable=False,
        default=CareTaskStatus.SCHEDULED,
    )
    source: Mapped[CareTaskSource] = mapped_column(
        _enum(CareTaskSource, "care_task_source"), nullable=False
    )
    scheduled_at_utc: Mapped[datetime] = mapped_column(DATETIME(fsp=3), nullable=False)
    timezone_snapshot: Mapped[str] = mapped_column(String(64), nullable=False)
    dedupe_key: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    event_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attempt_count: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    suppression_reason: Mapped[str | None] = mapped_column(String(40), nullable=True)
    notification_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("notifications.id", ondelete="SET NULL"),
        nullable=True,
    )
    started_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)


class CareInteraction(IdMixin, Base):
    """互动历史：只追加，不更新删除，便于追溯与运营统计。"""

    __tablename__ = "care_interactions"
    __table_args__ = (
        Index("ix_care_interactions_user_time", "user_id", "occurred_at"),
        Index("ix_care_interactions_task", "task_id"),
    )

    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    plan_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("care_plans.id", ondelete="SET NULL"),
        nullable=True,
    )
    task_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("care_tasks.id", ondelete="SET NULL"),
        nullable=True,
    )
    interaction_type: Mapped[CareInteractionType] = mapped_column(
        _enum(CareInteractionType, "care_interaction_type"), nullable=False
    )
    reason_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DATETIME(fsp=3), nullable=False)


class CareFeedback(IdMixin, TimestampMixin, Base):
    """用户反馈：每个任务一份（可更新），退订会撤回授权并阻断排队任务。"""

    __tablename__ = "care_feedback"
    __table_args__ = (
        UniqueConstraint("task_id", name="uq_care_feedback_task"),
        Index("ix_care_feedback_user_created", "user_id", "created_at"),
    )

    task_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("care_tasks.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    action: Mapped[CareFeedbackAction] = mapped_column(
        _enum(CareFeedbackAction, "care_feedback_action"), nullable=False
    )
    reason_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    free_text: Mapped[str | None] = mapped_column(String(500), nullable=True)

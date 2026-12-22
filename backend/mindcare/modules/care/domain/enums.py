"""主动关怀域枚举（V2.3 §4.8 / §5.8 / §12.3.8 / 阶段 10）。

计划状态机（服务端唯一权威）：

    active ──pause──▶ paused ──resume──▶ active
      │                 │
      └──────cancel─────┴──▶ cancelled（终态，不可复活）

任务状态机（幂等调度 + 投递前复核）：

    scheduled ──claim──▶ running ──投递成功──▶ sent（终态）
        │                  │
        │                  ├──可重试失败──▶ scheduled（退避重排）
        │                  └──超过重试上限──▶ failed
        ├──暂停/限频/静默超限/安全抑制──▶ suppressed（终态，留抑制原因）
        └──计划取消/授权撤销──────────▶ cancelled（终态）

`suppressed / cancelled / sent / failed` 均为终态；只有 `scheduled` 会被调度器认领。
"""

from __future__ import annotations

from enum import StrEnum


class CarePlanStatus(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"
    CANCELLED = "cancelled"


class CareTriggerType(StrEnum):
    """计划触发方式：定时窗口或情境事件。"""

    SCHEDULED = "scheduled"
    CONTEXTUAL = "contextual"


class CareContextEvent(StrEnum):
    """可触发关怀的情境事件（由业务模块上报，不在关怀模块内部推断）。"""

    PRACTICE_MISSED = "practice_missed"
    PRACTICE_COMPLETED = "practice_completed"
    LOW_MOOD_REPORTED = "low_mood_reported"
    GOAL_AT_RISK = "goal_at_risk"


class CareTaskStatus(StrEnum):
    SCHEDULED = "scheduled"
    RUNNING = "running"
    SENT = "sent"
    SUPPRESSED = "suppressed"
    CANCELLED = "cancelled"
    FAILED = "failed"


class CareTaskSource(StrEnum):
    SCHEDULED = "scheduled"
    CONTEXTUAL = "contextual"


class CareSuppressionReason(StrEnum):
    """抑制原因：稳定错误码，供运营统计与用户可见解释使用。"""

    NOT_AUTHORIZED = "not_authorized"
    CONSENT_REVOKED = "consent_revoked"
    PLAN_PAUSED = "plan_paused"
    PLAN_CANCELLED = "plan_cancelled"
    PREFERENCES_DISABLED = "preferences_disabled"
    NOTIFICATIONS_MUTED = "notifications_muted"
    QUIET_HOURS = "quiet_hours"
    RATE_LIMITED = "rate_limited"
    EVENT_COOLDOWN = "event_cooldown"
    SAFETY_PRIORITY = "safety_priority"


class CareInteractionType(StrEnum):
    """互动历史：计划任务从排期到投递/抑制/反馈的全链路留痕。"""

    TASK_SCHEDULED = "task_scheduled"
    TASK_DEFERRED = "task_deferred"
    CARE_SENT = "care_sent"
    CARE_SUPPRESSED = "care_suppressed"
    CARE_FAILED = "care_failed"
    USER_FEEDBACK = "user_feedback"


class CareFeedbackAction(StrEnum):
    HELPFUL = "helpful"
    DISMISS = "dismiss"
    SNOOZE = "snooze"
    # 退订即撤回主动关怀授权，并立即阻断待执行任务。
    UNSUBSCRIBE = "unsubscribe"


class CareChannel(StrEnum):
    """投递渠道：阶段 10 只启用站内，外部渠道需单独授权与渠道验证。"""

    IN_APP = "in_app"
    EMAIL = "email"
    PUSH = "push"


TERMINAL_TASK_STATUSES: frozenset[CareTaskStatus] = frozenset(
    {
        CareTaskStatus.SENT,
        CareTaskStatus.SUPPRESSED,
        CareTaskStatus.CANCELLED,
        CareTaskStatus.FAILED,
    }
)

TERMINAL_PLAN_STATUSES: frozenset[CarePlanStatus] = frozenset({CarePlanStatus.CANCELLED})

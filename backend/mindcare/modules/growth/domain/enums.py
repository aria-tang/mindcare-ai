"""成长目标域枚举（V2.3 §5.13 / 阶段 3）。

状态机：
  draft -> active（用户确认）
  draft -> abandoned
  active <-> paused
  active -> completed / abandoned
  completed / abandoned 为终态。
行动项：pending -> in_progress -> completed，或直接 skipped。
"""

from __future__ import annotations

from enum import StrEnum


class GrowthGoalStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    PAUSED = "paused"
    COMPLETED = "completed"
    ABANDONED = "abandoned"


class GrowthSourceType(StrEnum):
    """目标来源：对话生成的候选、用户手动创建。"""

    CONVERSATION = "conversation"
    MANUAL = "manual"


class GrowthActionStatus(StrEnum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    SKIPPED = "skipped"


class GrowthEventType(StrEnum):
    CAPTURED = "captured"
    CREATED = "created"
    CONFIRMED = "confirmed"
    UPDATED = "updated"
    STATUS_CHANGED = "status_changed"
    ACTION_ADDED = "action_added"
    ACTION_UPDATED = "action_updated"
    ACTION_DELETED = "action_deleted"
    ACTION_COMPLETED = "action_completed"
    ACTION_SKIPPED = "action_skipped"


class ActorType(StrEnum):
    USER = "user"
    SYSTEM = "system"


ALLOWED_TRANSITIONS: dict[GrowthGoalStatus, tuple[GrowthGoalStatus, ...]] = {
    GrowthGoalStatus.DRAFT: (
        GrowthGoalStatus.ACTIVE,
        GrowthGoalStatus.ABANDONED,
    ),
    GrowthGoalStatus.ACTIVE: (
        GrowthGoalStatus.PAUSED,
        GrowthGoalStatus.COMPLETED,
        GrowthGoalStatus.ABANDONED,
    ),
    GrowthGoalStatus.PAUSED: (
        GrowthGoalStatus.ACTIVE,
        GrowthGoalStatus.ABANDONED,
    ),
    # 结束态目标允许「重新开启」，否则误操作结束后计划将永久不可调整。
    GrowthGoalStatus.COMPLETED: (GrowthGoalStatus.ACTIVE,),
    GrowthGoalStatus.ABANDONED: (GrowthGoalStatus.ACTIVE,),
}

TERMINAL_STATUSES = (GrowthGoalStatus.COMPLETED, GrowthGoalStatus.ABANDONED)

# 只有进行中的目标可以登记新的行动项与完成动作。
OPEN_STATUSES = (GrowthGoalStatus.ACTIVE, GrowthGoalStatus.PAUSED)

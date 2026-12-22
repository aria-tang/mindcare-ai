"""实践域枚举（V2.3 §5.9 / §5.12 / 阶段 9）。

会话状态机（服务端唯一权威，客户端与 LLM 不得任意改状态）：

    pending ──start──▶ in_progress ──pause──▶ paused
       │                   │  ▲                 │
       │                   │  └─────resume───────┘
       │                   │
       ├──skip─────────────┤
       ├──abandon──────────┤
       │                   ├──complete──▶ completed（终态）
       │                   ├──skip──────▶ skipped（终态）
       │                   └──abandon───▶ abandoned（终态）

终态：completed / skipped / abandoned。重复 complete 幂等返回既有终态，
其余非法迁移一律拒绝（422），避免改写已发生的练习事实。
"""

from __future__ import annotations

from enum import StrEnum


class PracticeSessionStatus(StrEnum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    PAUSED = "paused"
    COMPLETED = "completed"
    SKIPPED = "skipped"
    ABANDONED = "abandoned"


class PracticeEventType(StrEnum):
    """会话过程事件：追加写，不覆盖历史。"""

    SESSION_STARTED = "SESSION_STARTED"
    STEP_STARTED = "STEP_STARTED"
    STEP_COMPLETED = "STEP_COMPLETED"
    SESSION_PAUSED = "SESSION_PAUSED"
    SESSION_RESUMED = "SESSION_RESUMED"
    SESSION_SKIPPED = "SESSION_SKIPPED"
    SESSION_ABANDONED = "SESSION_ABANDONED"
    SESSION_COMPLETED = "SESSION_COMPLETED"


# 允许的状态迁移：来源状态 -> 目标状态集合。终态不在键中（无出边）。
ALLOWED_TRANSITIONS: dict[PracticeSessionStatus, frozenset[PracticeSessionStatus]] = {
    PracticeSessionStatus.PENDING: frozenset(
        {
            PracticeSessionStatus.IN_PROGRESS,
            PracticeSessionStatus.SKIPPED,
            PracticeSessionStatus.ABANDONED,
        }
    ),
    PracticeSessionStatus.IN_PROGRESS: frozenset(
        {
            PracticeSessionStatus.PAUSED,
            PracticeSessionStatus.COMPLETED,
            PracticeSessionStatus.SKIPPED,
            PracticeSessionStatus.ABANDONED,
        }
    ),
    PracticeSessionStatus.PAUSED: frozenset(
        {
            PracticeSessionStatus.IN_PROGRESS,
            PracticeSessionStatus.COMPLETED,
            PracticeSessionStatus.SKIPPED,
            PracticeSessionStatus.ABANDONED,
        }
    ),
    PracticeSessionStatus.COMPLETED: frozenset(),
    PracticeSessionStatus.SKIPPED: frozenset(),
    PracticeSessionStatus.ABANDONED: frozenset(),
}

TERMINAL_STATUSES: frozenset[PracticeSessionStatus] = frozenset(
    {
        PracticeSessionStatus.COMPLETED,
        PracticeSessionStatus.SKIPPED,
        PracticeSessionStatus.ABANDONED,
    }
)

# 动作 -> 目标状态：API 动作名与状态机解耦，避免前端自行推导。
ACTION_TARGETS: dict[str, PracticeSessionStatus] = {
    "start": PracticeSessionStatus.IN_PROGRESS,
    "pause": PracticeSessionStatus.PAUSED,
    "resume": PracticeSessionStatus.IN_PROGRESS,
    "complete": PracticeSessionStatus.COMPLETED,
    "skip": PracticeSessionStatus.SKIPPED,
    "abandon": PracticeSessionStatus.ABANDONED,
}

# 动作 -> 合法来源状态集合：动作语义绑定来源，避免「resume 等同 start」之类的越权迁移。
ACTION_SOURCES: dict[str, frozenset[PracticeSessionStatus]] = {
    "start": frozenset({PracticeSessionStatus.PENDING}),
    "pause": frozenset({PracticeSessionStatus.IN_PROGRESS}),
    "resume": frozenset({PracticeSessionStatus.PAUSED}),
    "complete": frozenset(
        {PracticeSessionStatus.IN_PROGRESS, PracticeSessionStatus.PAUSED}
    ),
    "skip": frozenset(
        {
            PracticeSessionStatus.PENDING,
            PracticeSessionStatus.IN_PROGRESS,
            PracticeSessionStatus.PAUSED,
        }
    ),
    "abandon": frozenset(
        {
            PracticeSessionStatus.PENDING,
            PracticeSessionStatus.IN_PROGRESS,
            PracticeSessionStatus.PAUSED,
        }
    ),
}

# 动作 -> 落库事件类型。
ACTION_EVENTS: dict[str, PracticeEventType] = {
    "start": PracticeEventType.SESSION_STARTED,
    "pause": PracticeEventType.SESSION_PAUSED,
    "resume": PracticeEventType.SESSION_RESUMED,
    "complete": PracticeEventType.SESSION_COMPLETED,
    "skip": PracticeEventType.SESSION_SKIPPED,
    "abandon": PracticeEventType.SESSION_ABANDONED,
}

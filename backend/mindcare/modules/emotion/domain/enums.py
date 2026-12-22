"""情绪记录域枚举（V2.3 §4.3 / §5.4 / 阶段 3）。

状态机：
  candidate -> active（用户确认）
  candidate -> rejected（用户拒绝）
  active -> deleted（用户删除，逻辑删除）
确认之前一律不算「记录」，不得出现在历史、趋势或任何派生结论中。
"""

from __future__ import annotations

from enum import StrEnum


class EmotionStatus(StrEnum):
    CANDIDATE = "candidate"
    ACTIVE = "active"
    REJECTED = "rejected"
    DELETED = "deleted"


class EmotionSourceType(StrEnum):
    """记录来源：对话候选、用户确认后的对话记录、用户手动补录。"""

    CONVERSATION = "conversation"
    USER_CONFIRMED = "user_confirmed"
    MANUAL = "manual"


class EmotionEventType(StrEnum):
    EXTRACTED = "extracted"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    CORRECTED = "corrected"
    DELETED = "deleted"


class ActorType(StrEnum):
    USER = "user"
    SYSTEM = "system"


class EmotionTag(StrEnum):
    """情绪标签（面向用户的展示口径，不等同临床诊断分类）。"""

    ANXIOUS = "焦虑"
    DOWN = "低落"
    TIRED = "疲惫"
    ANGRY = "愤怒"
    STRESSED = "压力"
    LONELY = "孤独"
    CALM = "平静"
    HAPPY = "开心"


NEGATIVE_TAGS = (
    EmotionTag.ANXIOUS,
    EmotionTag.DOWN,
    EmotionTag.TIRED,
    EmotionTag.ANGRY,
    EmotionTag.STRESSED,
    EmotionTag.LONELY,
)

POSITIVE_TAGS = (EmotionTag.CALM, EmotionTag.HAPPY)

# 只有处于待确认状态的记录可以被确认或拒绝。
PENDING_STATUSES = (EmotionStatus.CANDIDATE,)

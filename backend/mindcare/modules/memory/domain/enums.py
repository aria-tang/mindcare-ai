"""Conversation Memory 域枚举（V2.3 §4.4 / §4.6 / §5.3）。

状态机（总文档第三部分 §5）：
  candidate -> pending_confirmation / active
  pending_confirmation -> active（用户确认）/ rejected
  active -> superseded / expired / deleted
所有迁移由领域服务控制，API 不允许任意改状态。
"""

from __future__ import annotations

from enum import StrEnum


class MemoryType(StrEnum):
    """原子记忆分类（API 枚举白名单）。"""

    PREFERENCE = "preference"
    GOAL = "goal"
    CONTEXT = "context"
    RELATIONSHIP = "relationship"


class MemoryStatus(StrEnum):
    CANDIDATE = "candidate"
    PENDING_CONFIRMATION = "pending_confirmation"
    ACTIVE = "active"
    SUPERSEDED = "superseded"
    EXPIRED = "expired"
    REJECTED = "rejected"
    DELETED = "deleted"


class MemorySensitivity(StrEnum):
    """敏感级别：normal 可自动保存；sensitive 逐条确认；restricted 禁止自动保存。"""

    NORMAL = "normal"
    SENSITIVE = "sensitive"
    RESTRICTED = "restricted"


class MemorySourceType(StrEnum):
    USER_CONFIRMED = "user_confirmed"
    USER_STATED = "user_stated"
    MODEL_INFERRED = "model_inferred"
    SYSTEM = "system"


class CandidateOperation(StrEnum):
    """Extractor 只产出候选操作，不直接覆盖正式记忆（§4.6）。"""

    CREATE = "create"
    UPDATE = "update"
    MERGE = "merge"
    EXPIRE = "expire"
    NO_ACTION = "no_action"


class MemoryEventType(StrEnum):
    EXTRACTED = "extracted"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    CORRECTED = "corrected"
    SUPERSEDED = "superseded"
    EXPIRED = "expired"
    DELETED = "deleted"
    MERGED = "merged"


class MemoryChangeType(StrEnum):
    CREATE = "create"
    UPDATE = "update"
    CONFIRM = "confirm"
    REJECT = "reject"
    EXPIRE = "expire"
    MERGE = "merge"
    SUPERSEDE = "supersede"
    DELETE = "delete"


class ActorType(StrEnum):
    USER = "user"
    SYSTEM = "system"
    ADMIN = "admin"


class MemoryIndexStatus(StrEnum):
    """向量索引状态：MySQL 是事实源，索引可重建（Milvus 消费在阶段 7 接入）。"""

    PENDING_SYNC = "pending_sync"
    SYNCED = "synced"
    DELETE_PENDING = "delete_pending"
    DELETED = "deleted"


class MemoryAccessType(StrEnum):
    RETRIEVAL = "retrieval"


PENDING_STATUSES = (MemoryStatus.CANDIDATE, MemoryStatus.PENDING_CONFIRMATION)
TERMINAL_STATUSES = (
    MemoryStatus.REJECTED,
    MemoryStatus.EXPIRED,
    MemoryStatus.SUPERSEDED,
    MemoryStatus.DELETED,
)


def is_retrievable(status: MemoryStatus) -> bool:
    """只有正式生效的记忆可进入检索；候选/删除态一律不可检索（§4.4）。"""
    return status == MemoryStatus.ACTIVE


def requires_confirmation(sensitivity: MemorySensitivity) -> bool:
    """敏感与受限类别必须用户逐条确认后才可生效。"""
    return sensitivity != MemorySensitivity.NORMAL


def allows_auto_save(sensitivity: MemorySensitivity) -> bool:
    """自动保存白名单：仅普通且来自用户明确陈述的记忆。"""
    return sensitivity == MemorySensitivity.NORMAL

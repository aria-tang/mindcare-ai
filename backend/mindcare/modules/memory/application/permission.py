"""长期记忆检索权限统一校验（V2.3 §4.4 / §13.6）。

检索链路的唯一权限入口：关键词候选与向量候选都必须通过这里才能进入 Prompt。
规则：
  - 未授予长期记忆授权或检索开关关闭：整轮不检索（撤销授权立即生效）；
  - 只有 active、未删除、未过期的记忆可注入；
  - 敏感/受限记忆必须额外具备敏感记忆授权；
  - 用户之间严格隔离：向量结果里的 user_id 不可信，必须按当前用户回查 MySQL。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from mindcare.modules.consent.application import service as consent_service
from mindcare.modules.consent.domain.enums import ConsentType
from mindcare.modules.memory.domain.enums import MemorySensitivity, MemoryStatus
from mindcare.modules.memory.infrastructure.models import Memory, MemorySetting

REASON_ALLOWED = "allowed"
REASON_CONSENT_MISSING = "consent_missing"
REASON_RETRIEVAL_DISABLED = "retrieval_disabled"
REASON_CROSS_USER = "cross_user"
REASON_EXPIRED = "expired"
REASON_DELETED = "deleted"
REASON_SENSITIVE_CONSENT_MISSING = "sensitive_consent_missing"


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@dataclass(frozen=True)
class RetrievalPermission:
    """一轮检索的授权快照（一次查询只算一次，避免逐条重复查授权表）。"""

    user_id: int
    retrieval_enabled: bool
    consent_granted: bool
    sensitive_consent_granted: bool
    allowed: bool
    reason: str


def evaluate(session: Session, user_id: int) -> RetrievalPermission:
    """读取长期记忆授权、检索开关与敏感记忆授权。"""
    row = session.scalar(select(MemorySetting).where(MemorySetting.user_id == user_id))
    retrieval_enabled = bool(row and row.retrieval_enabled)
    consent_granted = consent_service.is_granted(
        session, user_id, ConsentType.LONG_TERM_MEMORY
    )
    sensitive_consent_granted = consent_service.is_granted(
        session, user_id, ConsentType.SENSITIVE_MEMORY
    )
    if not consent_granted:
        allowed, reason = False, REASON_CONSENT_MISSING
    elif not retrieval_enabled:
        allowed, reason = False, REASON_RETRIEVAL_DISABLED
    else:
        allowed, reason = True, REASON_ALLOWED
    return RetrievalPermission(
        user_id=user_id,
        retrieval_enabled=retrieval_enabled,
        consent_granted=consent_granted,
        sensitive_consent_granted=sensitive_consent_granted,
        allowed=allowed,
        reason=reason,
    )


def memory_allowed(
    permission: RetrievalPermission,
    memory: Memory,
    *,
    now: datetime | None = None,
) -> tuple[bool, str]:
    """单条记忆的注入许可；返回 (是否允许, 原因码) 便于检索 Trace 解释。"""
    if not permission.allowed:
        return False, permission.reason
    if memory.user_id != permission.user_id:
        return False, REASON_CROSS_USER
    if memory.status == MemoryStatus.DELETED or memory.deleted_at is not None:
        return False, REASON_DELETED
    if memory.status != MemoryStatus.ACTIVE:
        return False, f"status_{memory.status.value}"
    clock = now or utcnow()
    if memory.valid_until is not None and memory.valid_until <= clock:
        return False, REASON_EXPIRED
    if (
        memory.sensitivity_level != MemorySensitivity.NORMAL
        and not permission.sensitive_consent_granted
    ):
        return False, REASON_SENSITIVE_CONSENT_MISSING
    return True, REASON_ALLOWED


__all__ = [
    "REASON_ALLOWED",
    "REASON_CONSENT_MISSING",
    "REASON_CROSS_USER",
    "REASON_DELETED",
    "REASON_EXPIRED",
    "REASON_RETRIEVAL_DISABLED",
    "REASON_SENSITIVE_CONSENT_MISSING",
    "RetrievalPermission",
    "evaluate",
    "memory_allowed",
]

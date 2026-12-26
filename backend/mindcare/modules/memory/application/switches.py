"""记忆开关解析（提取/检索）。

规则：
  - 用户显式设置过开关时以设置行为准（关闭后立即停止提取与检索）；
  - 从未设置过开关时跟随「长期记忆授权」：授权即默认开启，撤回即关闭。

这样「授权了长期记忆但没找到开关」不会表现成「记忆完全不工作」，
同时保留用户随时单独关闭提取或检索的能力。
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from mindcare.modules.consent.application import service as consent_service
from mindcare.modules.consent.domain.enums import ConsentType
from mindcare.modules.memory.infrastructure.models import MemorySetting


def resolve(session: Session, user_id: int) -> tuple[bool, bool]:
    """返回 (extraction_enabled, retrieval_enabled) 的有效值。"""
    row = session.scalar(select(MemorySetting).where(MemorySetting.user_id == user_id))
    if row is not None:
        return bool(row.extraction_enabled), bool(row.retrieval_enabled)
    granted = consent_service.is_granted(session, user_id, ConsentType.LONG_TERM_MEMORY)
    return granted, granted


def sync_with_consent(session: Session, user_id: int, *, granted: bool) -> None:
    """长期记忆授权变更时同步开关：授权即开启，撤回即关闭。"""
    row = session.scalar(select(MemorySetting).where(MemorySetting.user_id == user_id))
    if row is None:
        if not granted:
            return
        session.add(
            MemorySetting(user_id=user_id, extraction_enabled=True, retrieval_enabled=True)
        )
        session.flush()
        return
    row.extraction_enabled = granted
    row.retrieval_enabled = granted
    session.flush()


__all__ = ["resolve", "sync_with_consent"]

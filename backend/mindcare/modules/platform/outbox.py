"""Transactional Outbox（V2.3 §4.7 / §5）。

用途：业务事务内写业务记录 + Outbox 事件，由后续阶段的发布器（Celery）异步
同步 Milvus 等外部索引。阶段 6 只落地事件与被检索拦截状态，向量消费在阶段 7
接入（ADR-021），因此这里不伪造"已同步"。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, NamedTuple

from sqlalchemy import Index, Integer, String, func
from sqlalchemy.dialects.mysql import BIGINT, CHAR, DATETIME, JSON
from sqlalchemy.orm import Mapped, Session, mapped_column

from mindcare.infrastructure.db.base import Base
from mindcare.shared.utils.ids import new_uuid

STATUS_PENDING = "pending"
STATUS_PROCESSING = "processing"
STATUS_PUBLISHED = "published"
STATUS_FAILED = "failed"


class OutboxEvent(Base):
    __tablename__ = "outbox_events"
    __table_args__ = (Index("ix_outbox_events_status_available", "status", "available_at"),)

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(CHAR(36), nullable=False, unique=True, default=new_uuid)
    aggregate_type: Mapped[str] = mapped_column(String(40), nullable=False)
    aggregate_id: Mapped[str] = mapped_column(String(64), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=STATUS_PENDING)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    available_at: Mapped[datetime] = mapped_column(DATETIME(fsp=3), nullable=False)
    published_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=3), nullable=False, server_default=func.now()
    )


class OutboxMessage(NamedTuple):
    aggregate_type: str
    aggregate_id: str
    event_type: str
    payload: dict[str, Any]


def enqueue(
    session: Session,
    *,
    aggregate_type: str,
    aggregate_id: str,
    event_type: str,
    payload: dict[str, Any] | None = None,
) -> OutboxEvent:
    """在当前事务内登记一条待发布事件（调用方负责提交）。"""
    event = OutboxEvent(
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        event_type=event_type,
        payload_json=payload,
        status=STATUS_PENDING,
        attempts=0,
        available_at=datetime.now(UTC).replace(tzinfo=None),
    )
    session.add(event)
    session.flush()
    return event

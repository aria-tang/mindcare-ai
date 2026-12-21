"""Conversation Memory ORM 模型（DB-04 的 Memory 子集，V2.3 §4.4 / §5.3）。

约定：
  - MySQL 是记忆事实唯一权威源，Milvus 仅为可重建索引；
  - 每次变更追加 memory_versions 与 memory_events，不覆盖历史；
  - memory_sources 只保存来源引用与短摘录，不复制对话全文；
  - 删除为逻辑删除：状态先落 deleted，索引清理走 Outbox 异步执行。
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.mysql import BIGINT, CHAR, DATETIME, TEXT
from sqlalchemy.orm import Mapped, mapped_column

from mindcare.infrastructure.db.base import Base, IdMixin, TimestampMixin
from mindcare.modules.memory.domain.enums import (
    MemoryIndexStatus,
    MemorySensitivity,
    MemorySourceType,
    MemoryStatus,
    MemoryType,
)


def _enum(py_enum: type, name: str) -> Enum:
    return Enum(
        py_enum,
        name=name,
        native_enum=True,
        values_callable=lambda e: [member.value for member in e],
    )


class Memory(IdMixin, TimestampMixin, Base):
    """原子记忆事实。"""

    __tablename__ = "memories"
    __table_args__ = (
        Index("ix_memories_user_status_type", "user_id", "status", "memory_type"),
        Index("ix_memories_user_updated", "user_id", "updated_at"),
    )

    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    memory_type: Mapped[MemoryType] = mapped_column(
        _enum(MemoryType, "memory_type"), nullable=False
    )
    content: Mapped[str] = mapped_column(String(200), nullable=False)
    summary: Mapped[str | None] = mapped_column(String(200), nullable=True)
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4), nullable=True)
    source_type: Mapped[MemorySourceType] = mapped_column(
        _enum(MemorySourceType, "memory_source_type"), nullable=False
    )
    source_conversation_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("conversations.id", ondelete="SET NULL"),
        nullable=True,
    )
    source_message_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("messages.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[MemoryStatus] = mapped_column(
        _enum(MemoryStatus, "memory_status"), nullable=False
    )
    sensitivity_level: Mapped[MemorySensitivity] = mapped_column(
        _enum(MemorySensitivity, "memory_sensitivity"), nullable=False
    )
    index_status: Mapped[MemoryIndexStatus] = mapped_column(
        _enum(MemoryIndexStatus, "memory_index_status"),
        nullable=False,
        default=MemoryIndexStatus.PENDING_SYNC,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    valid_from: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    valid_until: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    last_confirmed_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)


class MemoryVersion(IdMixin, Base):
    """记忆版本快照（追加写，用户纠正与系统变更均留痕）。"""

    __tablename__ = "memory_versions"
    __table_args__ = (
        UniqueConstraint("memory_id", "version", name="uq_memory_versions_memory_version"),
        Index("ix_memory_versions_memory_created", "memory_id", "created_at"),
    )

    memory_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("memories.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(String(200), nullable=False)
    memory_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    change_type: Mapped[str] = mapped_column(String(24), nullable=False)
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=3), nullable=False, server_default=func.now()
    )


class MemorySource(IdMixin, Base):
    """记忆来源引用：不复制对话全文，只保留可追溯引用与短摘录。"""

    __tablename__ = "memory_sources"
    __table_args__ = (Index("ix_memory_sources_memory", "memory_id"),)

    memory_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("memories.id", ondelete="CASCADE"), nullable=False
    )
    source_type: Mapped[str] = mapped_column(String(24), nullable=False)
    conversation_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("conversations.id", ondelete="SET NULL"),
        nullable=True,
    )
    message_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("messages.id", ondelete="SET NULL"), nullable=True
    )
    evidence_excerpt: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=3), nullable=False, server_default=func.now()
    )


class MemoryEvent(IdMixin, Base):
    """记忆生命周期事件（追加写）。"""

    __tablename__ = "memory_events"
    __table_args__ = (
        Index("ix_memory_events_memory_created", "memory_id", "created_at"),
        Index("ix_memory_events_user_created", "user_id", "created_at"),
    )

    memory_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("memories.id", ondelete="SET NULL"), nullable=True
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


class MemorySetting(IdMixin, TimestampMixin, Base):
    """用户记忆开关：关闭后不再写入也不再检索长期记忆（§4.4）。"""

    __tablename__ = "memory_settings"

    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    extraction_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    retrieval_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class MemorySummary(IdMixin, TimestampMixin, Base):
    """阶段性摘要：不能取代原始记忆来源（§4.4）。"""

    __tablename__ = "memory_summaries"
    __table_args__ = (
        UniqueConstraint(
            "conversation_id", "version", name="uq_memory_summaries_conversation_version"
        ),
        Index("ix_memory_summaries_user_created", "user_id", "created_at"),
    )

    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    conversation_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    summary_text: Mapped[str] = mapped_column(TEXT, nullable=False)
    message_count: Mapped[int] = mapped_column(Integer, nullable=False)
    period_start: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    period_end: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="active")


class MemorySummarySource(Base):
    """摘要来源消息引用（摘要可追溯到原始消息）。"""

    __tablename__ = "memory_summary_sources"
    __table_args__ = (Index("ix_memory_summary_sources_summary", "summary_id"),)

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    summary_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("memory_summaries.id", ondelete="CASCADE"),
        nullable=False,
    )
    message_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("messages.id", ondelete="SET NULL"), nullable=True
    )
    message_sequence: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=3), nullable=False, server_default=func.now()
    )


class MemoryAccessLog(IdMixin, Base):
    """记忆访问留痕（检索使用情况）。"""

    __tablename__ = "memory_access_logs"
    __table_args__ = (
        Index("ix_memory_access_logs_user_created", "user_id", "created_at"),
        Index("ix_memory_access_logs_memory", "memory_id"),
    )

    memory_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("memories.id", ondelete="SET NULL"), nullable=True
    )
    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    conversation_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("conversations.id", ondelete="SET NULL"),
        nullable=True,
    )
    access_type: Mapped[str] = mapped_column(String(24), nullable=False)
    trace_id: Mapped[str | None] = mapped_column(CHAR(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=3), nullable=False, server_default=func.now()
    )

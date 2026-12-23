"""会话 / 消息 / 执行记录 ORM 模型（DB-03，V2.3 §14.4）。

约定：
  - MySQL 是业务事实权威源；SSE 事件也落库（agent_execution_events），
    保证断线后可按 sequence 恢复，不依赖 Worker 内存。
  - messages.sequence 为会话内单调递增顺序号，UNIQUE(conversation_id, sequence)。
  - agent_execution_events.sequence 为执行内单调递增序号，SSE 的 id 即该值。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Enum, ForeignKey, Index, Integer, String, UniqueConstraint, func
from sqlalchemy.dialects.mysql import BIGINT, CHAR, DATETIME, JSON, MEDIUMTEXT
from sqlalchemy.orm import Mapped, mapped_column

from mindcare.infrastructure.db.base import Base, IdMixin, TimestampMixin
from mindcare.modules.conversation.domain.enums import (
    ConversationStatus,
    ExecutionStatus,
    MessageRole,
    MessageStatus,
    PendingActionStatus,
)


def _enum(py_enum: type, name: str) -> Enum:
    return Enum(
        py_enum,
        name=name,
        native_enum=True,
        values_callable=lambda e: [member.value for member in e],
    )


class Conversation(IdMixin, TimestampMixin, Base):
    __tablename__ = "conversations"
    __table_args__ = (Index("ix_conversations_user_last", "user_id", "last_message_at"),)

    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str | None] = mapped_column(String(200), nullable=True)
    status: Mapped[ConversationStatus] = mapped_column(
        _enum(ConversationStatus, "conversation_status"),
        nullable=False,
        default=ConversationStatus.ACTIVE,
    )
    last_message_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)


class AgentExecution(IdMixin, TimestampMixin, Base):
    __tablename__ = "agent_executions"
    __table_args__ = (
        Index("ix_agent_executions_user_created", "user_id", "created_at"),
        Index("ix_agent_executions_status_created", "status", "created_at"),
        Index("ix_agent_executions_conversation", "conversation_id", "created_at"),
    )

    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    conversation_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("conversations.id", ondelete="CASCADE"), nullable=True
    )
    # 循环外键（messages.agent_execution_id 反向）在迁移里用 ALTER TABLE 补齐
    input_message_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("messages.id", ondelete="SET NULL", use_alter=True),
        nullable=True,
    )
    output_message_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("messages.id", ondelete="SET NULL", use_alter=True),
        nullable=True,
    )
    graph_name: Mapped[str] = mapped_column(String(80), nullable=False)
    graph_version: Mapped[str] = mapped_column(String(40), nullable=False)
    # LangGraph 执行线程标识：服务端生成的 UUID，1:1 对应 Checkpoint 线程（ADR-030）
    thread_id: Mapped[str | None] = mapped_column(String(36), nullable=True, unique=True)
    status: Mapped[ExecutionStatus] = mapped_column(
        _enum(ExecutionStatus, "execution_status"),
        nullable=False,
        default=ExecutionStatus.QUEUED,
    )
    started_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    trace_id: Mapped[str] = mapped_column(CHAR(32), nullable=False)


class Message(IdMixin, Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("conversation_id", "sequence", name="uq_messages_conversation_sequence"),
        Index("ix_messages_conversation_id", "conversation_id", "id"),
        Index("ix_messages_user_created", "user_id", "created_at"),
        Index("ix_messages_agent_execution", "agent_execution_id"),
    )

    conversation_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    agent_execution_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("agent_executions.id", ondelete="SET NULL"), nullable=True
    )
    role: Mapped[MessageRole] = mapped_column(_enum(MessageRole, "message_role"), nullable=False)
    content_text: Mapped[str | None] = mapped_column(MEDIUMTEXT, nullable=True)
    content_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    status: Mapped[MessageStatus] = mapped_column(
        _enum(MessageStatus, "message_status"), nullable=False, default=MessageStatus.COMPLETED
    )
    model_provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    token_input: Mapped[int | None] = mapped_column(Integer, nullable=True)
    token_output: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=3), nullable=False, server_default=func.now()
    )


class MessageSource(IdMixin, Base):
    """助手消息的引用来源（SSE `citation` 事件的权威记录）。"""

    __tablename__ = "message_sources"
    __table_args__ = (Index("ix_message_sources_message", "message_id", "rank"),)

    message_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("messages.id", ondelete="CASCADE"), nullable=False
    )
    source_type: Mapped[str] = mapped_column(String(32), nullable=False, default="knowledge")
    source_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    snippet: Mapped[str | None] = mapped_column(String(500), nullable=True)
    source_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    rank: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=3), nullable=False, server_default=func.now()
    )


class MessageAttachment(IdMixin, Base):
    """消息与文件对象的关联；只允许已扫描且归属本人的文件。"""

    __tablename__ = "message_attachments"
    __table_args__ = (
        UniqueConstraint("message_id", "file_object_id", name="uq_message_attachments_message_file"),
        Index("ix_message_attachments_file", "file_object_id"),
    )

    message_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("messages.id", ondelete="CASCADE"), nullable=False
    )
    file_object_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("file_objects.id", ondelete="CASCADE"), nullable=False
    )
    attachment_role: Mapped[str] = mapped_column(
        String(24), nullable=False, default="user_input"
    )
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=3), nullable=False, server_default=func.now()
    )


class AgentExecutionEvent(IdMixin, Base):
    """SSE 事件持久化（断线恢复依据）。"""

    __tablename__ = "agent_execution_events"
    __table_args__ = (
        UniqueConstraint("execution_id", "sequence", name="uq_agent_execution_events_seq"),
    )

    execution_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("agent_executions.id", ondelete="CASCADE"),
        nullable=False,
    )
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=3), nullable=False, server_default=func.now()
    )


class PendingAction(IdMixin, TimestampMixin, Base):
    """HITL 待确认动作（阶段 5）。

    约束：
      - 只存「动作类型 + 公开 ID + 脱敏短参数」，不存凭据、完整 Prompt 或原始对话；
      - `(idempotency_key)` 唯一：同一线程同一动作重复暂停不会产生多条待确认记录；
      - 权威状态在 MySQL，Checkpoint 过期不改变业务事实，只是无法再恢复执行；
      - 超时（`expires_at`）后不得执行，必须由用户重新发起。
    """

    __tablename__ = "agent_pending_actions"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_agent_pending_actions_idem"),
        Index("ix_agent_pending_actions_user_status", "user_id", "status"),
        Index("ix_agent_pending_actions_execution", "execution_id", "created_at"),
    )

    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    conversation_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("conversations.id", ondelete="CASCADE"), nullable=True
    )
    execution_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("agent_executions.id", ondelete="CASCADE"),
        nullable=False,
    )
    # 与 LangGraph Checkpoint 对应的执行线程（恢复时用于 resume）
    thread_id: Mapped[str] = mapped_column(String(36), nullable=False)
    capability: Mapped[str] = mapped_column(String(32), nullable=False)
    action_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    prompt_text: Mapped[str] = mapped_column(String(500), nullable=False)
    status: Mapped[PendingActionStatus] = mapped_column(
        _enum(PendingActionStatus, "pending_action_status"),
        nullable=False,
        default=PendingActionStatus.PENDING,
    )
    expires_at: Mapped[datetime] = mapped_column(DATETIME(fsp=3), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    decided_source: Mapped[str | None] = mapped_column(String(20), nullable=True)
    result_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

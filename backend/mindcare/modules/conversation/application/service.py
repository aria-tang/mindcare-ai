"""会话应用服务：会话 CRUD、消息落库与顺序号、执行记录、SSE 回放。

关键约束：
  - 所有读写都以「当前用户」为作用域，跨用户一律 403、不存在 404。
  - messages.sequence 与 agent_execution_events.sequence 统一走集中发号（ADR-016）：
    Redis 原子自增，并以 MySQL 当前最大序号兜底播种；Redis 不可用时退化为 db_max+1。
  - 回复生成已移出请求内联：由 Worker（executor.py）消费 `ai` 队列执行，
    本模块只负责入队前后的落库、等待终态与按 sequence 回放事件。
  - SSE 事件先落库再推送；断线后按 after_sequence/Last-Event-ID 恢复。
  - 输入安全同步检查在请求线程内完成并落库（失败关闭），输出检查在 Worker 侧执行。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mindcare.agent_runtime.checkpointer import new_thread_id
from mindcare.agent_runtime.graph import GRAPH_NAME, GRAPH_VERSION
from mindcare.infrastructure.db.session import SessionLocal
from mindcare.modules.conversation.application.sse import format_event
from mindcare.modules.conversation.domain.enums import (
    ConversationStatus,
    ExecutionEventType,
    ExecutionStatus,
    MessageRole,
    MessageStatus,
)
from mindcare.modules.conversation.infrastructure.models import (
    AgentExecution,
    AgentExecutionEvent,
    Conversation,
    Message,
    MessageAttachment,
)
from mindcare.modules.files.infrastructure.models import (
    FileLifecycleStatus,
    FileObject,
    FileScanStatus,
)
from mindcare.modules.identity.infrastructure.models import User
from mindcare.modules.identity.infrastructure.repository import ForbiddenError, NotFoundError
from mindcare.modules.platform.sequences import next_sequence
from mindcare.modules.safety.application.service import (
    assess_input_or_fail,
    record_assessment,
)
from mindcare.modules.safety.domain.enums import AssessmentSource

MAX_CONTENT_LENGTH = 4000
MAX_ATTACHMENTS = 5
TERMINAL_STATUSES = {
    ExecutionStatus.SUCCEEDED,
    ExecutionStatus.FAILED,
    ExecutionStatus.CANCELLED,
}


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# ---------------------------------------------------------------- 会话


def create_conversation(
    session: Session, user: User, *, title: str | None = None
) -> Conversation:
    conversation = Conversation(
        user_id=user.id,
        title=(title or "").strip()[:200] or None,
        status=ConversationStatus.ACTIVE,
    )
    session.add(conversation)
    session.flush()
    return conversation


def list_conversations(session: Session, user: User, *, limit: int = 20) -> list[Conversation]:
    return list(
        session.scalars(
            select(Conversation)
            .where(
                Conversation.user_id == user.id,
                Conversation.status != ConversationStatus.DELETED,
            )
            .order_by(Conversation.updated_at.desc(), Conversation.id.desc())
            .limit(limit)
        ).all()
    )


def get_conversation_scoped(
    session: Session, user: User, public_id: str, *, for_update: bool = False
) -> Conversation:
    stmt = select(Conversation).where(Conversation.public_id == public_id)
    if for_update:
        stmt = stmt.with_for_update()
    conversation = session.scalar(stmt)
    if conversation is None or conversation.status == ConversationStatus.DELETED:
        raise NotFoundError("会话不存在")
    if conversation.user_id != user.id:
        raise ForbiddenError("禁止访问其他用户的会话")
    return conversation


def update_conversation(
    session: Session,
    user: User,
    public_id: str,
    *,
    title: str | None = None,
    status: ConversationStatus | None = None,
) -> Conversation:
    """修改标题 / 归档状态；删除只能走 `delete_conversation`。"""
    conversation = get_conversation_scoped(session, user, public_id, for_update=True)
    if title is not None:
        conversation.title = title.strip()[:200] or None
    if status is not None:
        if status == ConversationStatus.DELETED:
            raise ValueError("删除会话请使用 DELETE 接口")
        conversation.status = status
    session.flush()
    return conversation


def delete_conversation(session: Session, user: User, public_id: str) -> None:
    """软删除会话：立即阻断访问，并取消未完成执行，避免 Worker 继续写入。

    派生数据（消息、事件、附件）按保留策略异步清理，不在请求内级联删除。
    """
    conversation = get_conversation_scoped(session, user, public_id, for_update=True)
    conversation.status = ConversationStatus.DELETED
    conversation.deleted_at = utcnow()
    active = list(
        session.scalars(
            select(AgentExecution).where(
                AgentExecution.conversation_id == conversation.id,
                AgentExecution.status.in_((ExecutionStatus.QUEUED, ExecutionStatus.RUNNING)),
            )
        ).all()
    )
    for execution in active:
        _cancel_execution(session, execution)
    session.flush()


# ---------------------------------------------------------------- 消息


def _db_max_message_sequence(session: Session, conversation_id: int) -> int:
    """数据库当前会话内最大顺序号（集中发号的兜底种子）。"""
    current = session.scalar(
        select(func.coalesce(func.max(Message.sequence), 0)).where(
            Message.conversation_id == conversation_id
        )
    )
    return int(current or 0)


def list_messages(
    session: Session,
    user: User,
    conversation_public_id: str,
    *,
    after_sequence: int | None = None,
    before_sequence: int | None = None,
    limit: int = 100,
) -> list[Message]:
    """按顺序号游标读取消息，返回结果恒按 sequence 升序。

    三种取页方式（同时出现时 `before_sequence` 优先）：
      - 给 `before_sequence`：取该序号之前最近的一页，用于回溯历史；
      - 给 `after_sequence`：取该序号之后的一页，用于断线续传 / 增量刷新；
      - 都不给：取最新一页，用于首次进入会话。
    """
    conversation = get_conversation_scoped(session, user, conversation_public_id)
    stmt = select(Message).where(Message.conversation_id == conversation.id)
    if before_sequence is not None:
        stmt = stmt.where(Message.sequence < before_sequence)
    elif after_sequence is not None:
        stmt = stmt.where(Message.sequence > after_sequence)

    if before_sequence is not None or after_sequence is None:
        # 倒序取最近的一页再翻转，保证返回值仍是 sequence 升序
        rows = list(session.scalars(stmt.order_by(Message.sequence.desc()).limit(limit)).all())
        rows.reverse()
        return rows
    return list(session.scalars(stmt.order_by(Message.sequence.asc()).limit(limit)).all())


def _resolve_attachments(session: Session, user: User, public_ids: list[str]) -> list[FileObject]:
    if not public_ids:
        return []
    if len(public_ids) > MAX_ATTACHMENTS:
        raise ValueError(f"附件数量不能超过 {MAX_ATTACHMENTS} 个")
    records = list(
        session.scalars(select(FileObject).where(FileObject.public_id.in_(public_ids))).all()
    )
    if len(records) != len(set(public_ids)):
        raise NotFoundError("附件不存在")
    for record in records:
        if record.owner_user_id != user.id:
            raise ForbiddenError("禁止引用其他用户的文件")
        if record.scan_status != FileScanStatus.CLEAN:
            raise ValueError("附件尚未通过扫描，不能被引用")
        if record.lifecycle_status != FileLifecycleStatus.ACTIVE:
            raise ValueError("附件已被删除")
    return records


def prepare_turn(
    session: Session,
    user: User,
    conversation_public_id: str,
    *,
    content: str,
    attachment_ids: list[str] | None = None,
    capability_request: dict | None = None,
) -> tuple[Message, AgentExecution]:
    """同步输入校验 + 用户消息与执行记录落库（事务内，由调用方提交）。

    `capability_request`：受控能力请求（阶段 5），只写入消息元数据；能力白名单
    与参数校验在图内 `capability_guard` 节点再次执行，此处只阻断明显非法输入。
    """
    conversation = get_conversation_scoped(
        session, user, conversation_public_id, for_update=True
    )
    text = (content or "").strip()
    if not text:
        raise ValueError("消息内容不能为空")
    if len(text) > MAX_CONTENT_LENGTH:
        raise ValueError(f"消息内容不能超过 {MAX_CONTENT_LENGTH} 字")

    # 输入安全检查必须在请求线程内同步完成；异常时失败关闭，不进入生成队列
    input_result = assess_input_or_fail(text)

    attachments = _resolve_attachments(session, user, attachment_ids or [])
    now = utcnow()

    user_message = Message(
        conversation_id=conversation.id,
        user_id=user.id,
        role=MessageRole.USER,
        content_text=text,
        status=MessageStatus.COMPLETED,
        sequence=next_sequence(
            "conversation",
            conversation.id,
            _db_max_message_sequence(session, conversation.id),
        ),
        created_at=now,
        content_json=(
            {"capability_request": capability_request} if capability_request else None
        ),
    )
    session.add(user_message)
    session.flush()

    execution = AgentExecution(
        user_id=user.id,
        conversation_id=conversation.id,
        input_message_id=user_message.id,
        graph_name=GRAPH_NAME,
        graph_version=GRAPH_VERSION,
        # 服务端生成的执行线程标识（与 LangGraph Checkpoint 一一对应，ADR-030）
        thread_id=new_thread_id(),
        status=ExecutionStatus.QUEUED,
        trace_id=uuid4().hex,
    )
    session.add(execution)
    session.flush()

    record_assessment(
        session,
        input_result,
        source=AssessmentSource.USER_INPUT,
        user_id=user.id,
        conversation_id=conversation.id,
        message_id=user_message.id,
        trace_id=execution.trace_id,
    )

    user_message.agent_execution_id = execution.id
    for record in attachments:
        session.add(
            MessageAttachment(
                message_id=user_message.id,
                file_object_id=record.id,
                attachment_role="user_input",
            )
        )
    conversation.last_message_at = now
    if not conversation.title:
        conversation.title = text[:30]
    session.flush()
    return user_message, execution


# ---------------------------------------------------------------- 执行与事件


def get_execution_scoped(session: Session, user: User, public_id: str) -> AgentExecution:
    execution = session.scalar(select(AgentExecution).where(AgentExecution.public_id == public_id))
    if execution is None:
        raise NotFoundError("执行记录不存在")
    if execution.user_id != user.id:
        raise ForbiddenError("禁止访问其他用户的执行记录")
    return execution


@dataclass(frozen=True)
class ExecutionState:
    """执行状态查询结果（§13.5 `GET /agent-executions/{id}`，不含 Prompt/工具密钥）。"""

    public_id: str
    conversation_id: str | None
    status: ExecutionStatus
    error_code: str | None
    started_at: datetime | None
    finished_at: datetime | None
    output_message_id: str | None
    last_sequence: int


def get_execution_state(session: Session, user: User, public_id: str) -> ExecutionState:
    """执行状态 + 可续传的事件游标（`last_sequence` 可直接作为 after_sequence）。"""
    execution = get_execution_scoped(session, user, public_id)
    conversation_public_id = (
        session.scalar(
            select(Conversation.public_id).where(Conversation.id == execution.conversation_id)
        )
        if execution.conversation_id
        else None
    )
    output_public_id = (
        session.scalar(select(Message.public_id).where(Message.id == execution.output_message_id))
        if execution.output_message_id
        else None
    )
    last_sequence = session.scalar(
        select(func.coalesce(func.max(AgentExecutionEvent.sequence), 0)).where(
            AgentExecutionEvent.execution_id == execution.id
        )
    )
    return ExecutionState(
        public_id=execution.public_id,
        conversation_id=conversation_public_id,
        status=execution.status,
        error_code=execution.error_code,
        started_at=execution.started_at,
        finished_at=execution.finished_at,
        output_message_id=output_public_id,
        last_sequence=int(last_sequence or 0),
    )


def append_event(
    session: Session,
    execution: AgentExecution,
    event_type: ExecutionEventType,
    payload: dict,
) -> AgentExecutionEvent:
    """追加一条执行事件（序号由集中发号分配，SSE 的 id 即该序号）。"""
    db_max = session.scalar(
        select(func.coalesce(func.max(AgentExecutionEvent.sequence), 0)).where(
            AgentExecutionEvent.execution_id == execution.id
        )
    )
    event = AgentExecutionEvent(
        execution_id=execution.id,
        sequence=next_sequence("execution", execution.id, int(db_max or 0)),
        event_type=event_type.value,
        payload=payload,
        created_at=utcnow(),
    )
    session.add(event)
    session.flush()
    return event


def _cancel_execution(session: Session, execution: AgentExecution) -> None:
    """把未完成执行置为 cancelled，并同步助手消息状态与 SSE 事件。"""
    if execution.status in TERMINAL_STATUSES:
        return
    execution.status = ExecutionStatus.CANCELLED
    execution.finished_at = utcnow()
    assistant = session.scalar(
        select(Message)
        .where(
            Message.agent_execution_id == execution.id,
            Message.role == MessageRole.ASSISTANT,
        )
        .order_by(Message.id.desc())
        .limit(1)
    )
    if assistant is not None and assistant.status == MessageStatus.STREAMING:
        assistant.status = MessageStatus.CANCELLED
    append_event(
        session,
        execution,
        ExecutionEventType.EXECUTION_STATUS,
        {"status": ExecutionStatus.CANCELLED.value},
    )


def cancel_active_execution(
    session: Session, user: User, conversation_public_id: str
) -> AgentExecution | None:
    """取消会话内最近一个未完成执行；没有则返回 None（由接口层转为 409）。"""
    conversation = get_conversation_scoped(session, user, conversation_public_id)
    execution = session.scalar(
        select(AgentExecution)
        .where(
            AgentExecution.conversation_id == conversation.id,
            AgentExecution.status.in_((ExecutionStatus.QUEUED, ExecutionStatus.RUNNING)),
        )
        .order_by(AgentExecution.id.desc())
        .limit(1)
        .with_for_update()
    )
    if execution is None:
        return None
    _cancel_execution(session, execution)
    session.flush()
    return execution


def list_events_after(
    session: Session, execution_id: int, after_sequence: int
) -> list[AgentExecutionEvent]:
    return list(
        session.scalars(
            select(AgentExecutionEvent)
            .where(
                AgentExecutionEvent.execution_id == execution_id,
                AgentExecutionEvent.sequence > after_sequence,
            )
            .order_by(AgentExecutionEvent.sequence.asc())
        ).all()
    )


def start_assistant_message(
    session: Session,
    execution: AgentExecution,
    *,
    model_provider: str,
    model_name: str,
    prompt_version: str,
) -> Message:
    """创建流式中的助手消息（持有会话行锁，保证与用户消息的顺序号一致）。"""
    assert execution.conversation_id is not None
    session.execute(
        select(Conversation)
        .where(Conversation.id == execution.conversation_id)
        .with_for_update()
    )
    message = Message(
        conversation_id=execution.conversation_id,
        user_id=execution.user_id,
        agent_execution_id=execution.id,
        role=MessageRole.ASSISTANT,
        content_text="",
        status=MessageStatus.STREAMING,
        model_provider=model_provider,
        model_name=model_name,
        prompt_version=prompt_version,
        sequence=next_sequence(
            "conversation",
            execution.conversation_id,
            _db_max_message_sequence(session, execution.conversation_id),
        ),
        created_at=utcnow(),
    )
    session.add(message)
    session.flush()
    return message


def _event_text(
    execution_public_id: str, event: AgentExecutionEvent, payload: dict | None = None
) -> str:
    return format_event(
        sequence=event.sequence,
        event_type=event.event_type,
        execution_public_id=execution_public_id,
        payload=payload if payload is not None else event.payload,
        occurred_at=event.created_at,
    )


@dataclass(frozen=True)
class ExecutionSnapshot:
    """脱离 ORM 会话的执行结果快照（供同步模式组装响应）。"""

    public_id: str
    status: ExecutionStatus
    assistant_message_id: str | None = None
    assistant_status: str | None = None
    assistant_content: str | None = None
    assistant_sequence: int | None = None
    assistant_created_at: datetime | None = None


def _snapshot(session: Session, execution: AgentExecution) -> ExecutionSnapshot:
    assistant = (
        session.get(Message, execution.output_message_id)
        if execution.output_message_id
        else session.scalar(
            select(Message)
            .where(
                Message.agent_execution_id == execution.id,
                Message.role == MessageRole.ASSISTANT,
            )
            .order_by(Message.id.desc())
            .limit(1)
        )
    )
    return ExecutionSnapshot(
        public_id=execution.public_id,
        status=execution.status,
        assistant_message_id=assistant.public_id if assistant else None,
        assistant_status=assistant.status.value if assistant else None,
        assistant_content=assistant.content_text if assistant else None,
        assistant_sequence=assistant.sequence if assistant else None,
        assistant_created_at=assistant.created_at if assistant else None,
    )


def get_execution_snapshot(execution_public_id: str) -> ExecutionSnapshot | None:
    with SessionLocal() as session:
        execution = session.scalar(
            select(AgentExecution).where(AgentExecution.public_id == execution_public_id)
        )
        return None if execution is None else _snapshot(session, execution)


def wait_for_terminal(
    execution_public_id: str,
    *,
    timeout: float = 30.0,
    poll_interval: float = 0.2,
) -> ExecutionSnapshot | None:
    """同步模式：轮询等待执行进入终态；超时返回当前（非终态）快照。"""
    deadline = time.monotonic() + timeout
    while True:
        snapshot = get_execution_snapshot(execution_public_id)
        if snapshot is None:
            return None
        if snapshot.status in TERMINAL_STATUSES or time.monotonic() >= deadline:
            return snapshot
        time.sleep(poll_interval)


def stream_execution_events(
    execution_public_id: str,
    after_sequence: int,
    *,
    follow: bool = True,
    max_wait_seconds: float = 30.0,
    poll_interval: float = 0.2,
):
    """断线恢复：按 sequence 重放事件；未到终态时继续轮询直到超时。"""
    deadline = time.monotonic() + max_wait_seconds
    cursor = max(after_sequence, 0)
    while True:
        with SessionLocal() as session:
            execution = session.scalar(
                select(AgentExecution).where(AgentExecution.public_id == execution_public_id)
            )
            if execution is None:
                return
            events = list_events_after(session, execution.id, cursor)
            terminal = execution.status in TERMINAL_STATUSES
        for event in events:
            cursor = event.sequence
            yield _event_text(execution_public_id, event)
        if terminal or not follow or time.monotonic() >= deadline:
            return
        time.sleep(poll_interval)

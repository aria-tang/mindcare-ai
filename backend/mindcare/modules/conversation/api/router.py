"""会话与 SSE 接口（V2.3 §13.5 / §17.7）。"""

from __future__ import annotations

from typing import Literal, cast

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from mindcare.agent_runtime import hitl
from mindcare.agent_runtime.guards import CAPABILITY_SPECS
from mindcare.agent_runtime.hitl import HitlInvalidState, HitlStateUnavailable
from mindcare.core.config import get_settings
from mindcare.infrastructure.db.session import SessionLocal
from mindcare.modules.conversation.application.service import (
    TERMINAL_STATUSES,
    cancel_active_execution,
    create_conversation,
    delete_conversation,
    get_conversation_scoped,
    get_execution_scoped,
    get_execution_state,
    list_conversations,
    list_messages,
    prepare_turn,
    stream_execution_events,
    update_conversation,
    wait_for_terminal,
)
from mindcare.modules.conversation.application.sse import SSE_HEADERS
from mindcare.modules.conversation.domain.enums import ConversationStatus
from mindcare.modules.conversation.infrastructure.models import Conversation, Message
from mindcare.modules.conversation.tasks import execute_turn_task
from mindcare.modules.identity.api.deps import current_user, db_session
from mindcare.modules.identity.infrastructure.models import User
from mindcare.modules.identity.infrastructure.repository import ForbiddenError, NotFoundError
from mindcare.modules.platform.idempotency import (
    IdempotencyConflict,
    IdempotencyInProgress,
    IdempotencyKey,
    begin,
    complete,
    request_digest,
)
from mindcare.modules.safety.application.service import SafetyUnavailableError

settings = get_settings()

router = APIRouter(prefix="/api/v1", tags=["conversation"])


class ConversationOut(BaseModel):
    public_id: str
    title: str | None
    status: str
    last_message_at: str | None
    created_at: str | None


class ConversationIn(BaseModel):
    title: str | None = Field(default=None, max_length=200)


class MessageOut(BaseModel):
    public_id: str
    role: str
    content_text: str | None
    status: str
    sequence: int
    created_at: str | None


class ExecutionOut(BaseModel):
    public_id: str
    status: str


class ExecutionDetailOut(BaseModel):
    public_id: str
    conversation_id: str | None
    status: str
    error_code: str | None
    started_at: str | None
    finished_at: str | None
    output_message_id: str | None
    last_sequence: int


class ConversationPatchIn(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    status: ConversationStatus | None = None


class CancelOut(BaseModel):
    execution_id: str
    status: str


class CapabilityRequestIn(BaseModel):
    """受控能力请求（阶段 5）：能力名必须在白名单内，参数由图内门禁再校验。"""

    capabilities: list[str] = Field(default_factory=list, max_length=2)
    params: dict | None = None


class SendMessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=4000)
    attachments: list[str] = Field(default_factory=list, max_length=5)
    client_message_id: str | None = Field(default=None, max_length=64)
    response_mode: Literal["stream", "sync"] = "stream"
    capability_request: CapabilityRequestIn | None = None


class PendingActionDecideIn(BaseModel):
    """待确认动作裁定：只接受 approve / reject，重复提交幂等。"""

    decision: Literal["approve", "reject"]


class SendMessageOut(BaseModel):
    user_message: MessageOut
    assistant_message: MessageOut | None
    execution: ExecutionOut


def _capability_request(payload: SendMessageIn) -> dict | None:
    """校验并归一化受控能力请求；未知能力直接 422，不进入执行队列。"""
    request = payload.capability_request
    if request is None or not request.capabilities:
        return None
    normalized: list[str] = []
    for name in request.capabilities:
        capability = str(name).strip().lower()
        if capability not in CAPABILITY_SPECS:
            raise ValueError(f"不支持的能力：{name}")
        if capability not in normalized:
            normalized.append(capability)
    return {"capabilities": normalized, "params": request.params or {}}


def _iso(value) -> str | None:
    return None if value is None else value.isoformat(timespec="seconds") + "Z"


def _conversation_out(item: Conversation) -> ConversationOut:
    return ConversationOut(
        public_id=item.public_id,
        title=item.title,
        status=item.status.value,
        last_message_at=_iso(item.last_message_at),
        created_at=_iso(item.created_at),
    )


def _message_out(item: Message) -> MessageOut:
    return MessageOut(
        public_id=item.public_id,
        role=item.role.value,
        content_text=item.content_text,
        status=item.status.value,
        sequence=item.sequence,
        created_at=_iso(item.created_at),
    )


def _error(exc: Exception) -> HTTPException:
    if isinstance(exc, NotFoundError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "not_found", "message": str(exc)},
        )
    if isinstance(exc, ForbiddenError):
        return HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "forbidden", "message": str(exc)},
        )
    if isinstance(exc, ValueError):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "invalid_message", "message": str(exc)},
        )
    if isinstance(exc, SafetyUnavailableError):
        return HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "safety_unavailable", "message": str(exc), "retryable": True},
        )
    raise exc


def _require_idempotency_key(value: str | None) -> str:
    if not value or not value.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "idempotency_key_required", "message": "该接口必须提供 Idempotency-Key"},
        )
    key = value.strip()
    if len(key) > 128:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "invalid_idempotency_key", "message": "Idempotency-Key 过长"},
        )
    return key


def _idempotency_failure(exc: Exception) -> HTTPException:
    if isinstance(exc, IdempotencyConflict):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "idempotency_conflict", "message": str(exc)},
        )
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={"code": "idempotency_in_progress", "message": str(exc), "retryable": True},
    )


@router.get("/conversations", response_model=list[ConversationOut])
def list_my_conversations(
    limit: int = Query(default=20, ge=1, le=100),
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> list[ConversationOut]:
    return [_conversation_out(item) for item in list_conversations(session, user, limit=limit)]


@router.post(
    "/conversations", response_model=ConversationOut, status_code=status.HTTP_201_CREATED
)
def create_my_conversation(
    payload: ConversationIn,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> ConversationOut:
    key = _require_idempotency_key(idempotency_key)
    scope = f"user:{user.public_id}:POST:/api/v1/conversations"
    digest = request_digest(payload.model_dump())
    try:
        outcome = begin(session, scope=scope, key=key, digest=digest)
    except (IdempotencyConflict, IdempotencyInProgress) as exc:
        raise _idempotency_failure(exc) from exc

    if outcome.replayed and outcome.payload:
        return ConversationOut(**outcome.payload["conversation"])

    record = create_conversation(session, user, title=payload.title)
    body = _conversation_out(record).model_dump()
    complete(session, outcome.row, response_status=201, payload={"conversation": body})
    return ConversationOut(**body)


@router.get("/conversations/{conversation_id}", response_model=ConversationOut)
def get_my_conversation(
    conversation_id: str,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> ConversationOut:
    try:
        conversation = get_conversation_scoped(session, user, conversation_id)
    except (NotFoundError, ForbiddenError) as exc:
        raise _error(exc) from exc
    return _conversation_out(conversation)


@router.patch("/conversations/{conversation_id}", response_model=ConversationOut)
def patch_my_conversation(
    conversation_id: str,
    payload: ConversationPatchIn,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> ConversationOut:
    """修改标题 / 归档状态；未出现的字段保持不变。"""
    title = payload.title if "title" in payload.model_fields_set else None
    try:
        conversation = update_conversation(
            session, user, conversation_id, title=title, status=payload.status
        )
    except (NotFoundError, ForbiddenError, ValueError) as exc:
        session.rollback()
        raise _error(exc) from exc
    body = _conversation_out(conversation).model_dump()
    session.commit()
    return ConversationOut(**body)


@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_my_conversation(
    conversation_id: str,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> None:
    """软删除会话：立即阻断访问，并取消未完成执行。"""
    try:
        delete_conversation(session, user, conversation_id)
    except (NotFoundError, ForbiddenError) as exc:
        session.rollback()
        raise _error(exc) from exc
    session.commit()


@router.post("/conversations/{conversation_id}/cancel", response_model=CancelOut)
def cancel_conversation_execution(
    conversation_id: str,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> CancelOut:
    """请求取消会话内当前执行；已无进行中的执行返回 409。"""
    try:
        execution = cancel_active_execution(session, user, conversation_id)
    except (NotFoundError, ForbiddenError) as exc:
        raise _error(exc) from exc
    if execution is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "no_active_execution", "message": "当前没有进行中的执行"},
        )
    body = CancelOut(execution_id=execution.public_id, status=execution.status.value)
    session.commit()
    return body


@router.get("/conversations/{conversation_id}/messages", response_model=list[MessageOut])
def list_conversation_messages(
    conversation_id: str,
    after_sequence: int | None = Query(default=None, ge=0),
    before_sequence: int | None = Query(default=None, ge=1),
    limit: int = Query(default=100, ge=1, le=200),
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> list[MessageOut]:
    """按顺序号游标分页读取消息，始终按 sequence 升序返回。

    - `before_sequence`：取该序号之前最近的一页（向上回溯历史）；
    - `after_sequence`：取该序号之后的一页（断线续传 / 增量刷新）；
    - 都不传：取最新一页。
    """
    try:
        items = list_messages(
            session,
            user,
            conversation_id,
            after_sequence=after_sequence,
            before_sequence=before_sequence,
            limit=limit,
        )
    except (NotFoundError, ForbiddenError) as exc:
        raise _error(exc) from exc
    return [_message_out(item) for item in items]


@router.post("/conversations/{conversation_id}/messages")
def send_message(
    conversation_id: str,
    payload: SendMessageIn,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
):
    """提交用户消息并启动回复。

    `Accept: text/event-stream` 或 `response_mode=stream` 返回 SSE；
    否则同步执行并返回完整结果 JSON。
    """
    key = _require_idempotency_key(idempotency_key)
    scope = f"user:{user.public_id}:POST:/api/v1/conversations/{conversation_id}/messages"
    digest = request_digest(payload.model_dump())
    try:
        outcome = begin(session, scope=scope, key=key, digest=digest)
    except (IdempotencyConflict, IdempotencyInProgress) as exc:
        raise _idempotency_failure(exc) from exc

    wants_stream = payload.response_mode == "stream" or "text/event-stream" in request.headers.get(
        "accept", ""
    )

    if outcome.replayed and outcome.payload:
        stored = outcome.payload
        execution_id = stored.get("execution_id")
        if wants_stream:
            return StreamingResponse(
                # 重放命中说明首请求已完成，payload 中必然带有 execution_id（公开 ID）
                stream_execution_events(cast(str, execution_id), 0),
                media_type="text/event-stream",
                headers=SSE_HEADERS,
            )
        if not stored.get("assistant_message_id"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "idempotency_in_progress",
                    "message": "该幂等键的首次请求仍在处理中，请稍后重试",
                    "retryable": True,
                },
            )
        return stored.get("result", stored)

    try:
        user_message, execution = prepare_turn(
            session,
            user,
            conversation_id,
            content=payload.content,
            attachment_ids=payload.attachments,
            capability_request=_capability_request(payload),
        )
    except (NotFoundError, ForbiddenError, ValueError, SafetyUnavailableError) as exc:
        session.rollback()
        row = session.get(IdempotencyKey, outcome.row.id)
        if row is not None:
            session.delete(row)
            session.commit()
        raise _error(exc) from exc

    user_message_out = _message_out(user_message).model_dump()
    execution_public_id = execution.public_id
    # 先提交用户消息与执行记录，Worker 才能读到（否则并发 Worker 可能取不到行）
    session.commit()

    # 生成移出请求内：交给 `ai` 队列的 Worker，接口只负责回放/等待
    execute_turn_task.delay(execution_public_id)

    complete(
        session,
        outcome.row,
        response_status=202,
        payload={
            "execution_id": execution_public_id,
            "mode": "stream" if wants_stream else "sync",
            "user_message": user_message_out,
        },
    )

    if wants_stream:
        return StreamingResponse(
            stream_execution_events(
                execution_public_id,
                0,
                max_wait_seconds=float(settings.chat_task_hard_time_limit_seconds),
            ),
            media_type="text/event-stream",
            headers=SSE_HEADERS,
        )

    snapshot = wait_for_terminal(
        execution_public_id, timeout=float(settings.chat_sync_wait_seconds)
    )
    if snapshot is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "not_found", "message": "执行记录不存在"},
        )

    assistant_out = (
        MessageOut(
            public_id=snapshot.assistant_message_id,
            role="assistant",
            content_text=snapshot.assistant_content,
            status=snapshot.assistant_status or "failed",
            sequence=snapshot.assistant_sequence or 0,
            created_at=_iso(snapshot.assistant_created_at),
        )
        if snapshot.assistant_message_id
        else None
    )
    result = SendMessageOut(
        user_message=MessageOut(**user_message_out),
        assistant_message=assistant_out,
        execution=ExecutionOut(
            public_id=execution_public_id, status=snapshot.status.value
        ),
    )

    # 同步等待超时（仍在排队/生成中）：返回 202，客户端改用事件接口继续取
    if snapshot.status not in TERMINAL_STATUSES:
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED, content=result.model_dump()
        )

    stored_payload = {
        "execution_id": execution_public_id,
        "mode": "sync",
        "user_message": user_message_out,
        "assistant_message_id": assistant_out.public_id if assistant_out else None,
        "result": result.model_dump(),
    }
    with SessionLocal() as writer:
        row = writer.scalar(
            select(IdempotencyKey).where(
                IdempotencyKey.scope == scope,
                IdempotencyKey.idempotency_key == outcome.row.idempotency_key,
            )
        )
        if row is not None:
            row.response_status = 200
            row.response_json = stored_payload
            writer.commit()
    return result


@router.post("/agent-executions/{execution_id}/pending-actions/{action_id}/decide")
def decide_pending_action(
    execution_id: str,
    action_id: str,
    payload: PendingActionDecideIn,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
):
    """确认或拒绝待确认动作（阶段 5）。

    - 重新鉴权：JWT 当前用户 + 执行记录/动作归属校验；
    - 超时：已过期动作直接置 expired，不执行；
    - 恢复前重新检查 Consent（在 `capability_execute` 内再次执行）；
    - 已裁定重复提交返回既有结果（幂等）。
    """
    try:
        result = hitl.decide(
            session,
            user,
            execution_public_id=execution_id,
            action_public_id=action_id,
            decision=payload.decision,
        )
    except HitlStateUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc
    except HitlInvalidState as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc
    except (NotFoundError, ForbiddenError, ValueError) as exc:
        raise _error(exc) from exc
    return result


@router.get("/agent-executions/{execution_id}", response_model=ExecutionDetailOut)
def execution_detail(
    execution_id: str,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> ExecutionDetailOut:
    """执行状态与续传游标（不暴露内部 Prompt/工具密钥）。"""
    try:
        state = get_execution_state(session, user, execution_id)
    except (NotFoundError, ForbiddenError) as exc:
        raise _error(exc) from exc
    return ExecutionDetailOut(
        public_id=state.public_id,
        conversation_id=state.conversation_id,
        status=state.status.value,
        error_code=state.error_code,
        started_at=_iso(state.started_at),
        finished_at=_iso(state.finished_at),
        output_message_id=state.output_message_id,
        last_sequence=state.last_sequence,
    )


@router.get("/agent-executions/{execution_id}/events")
def execution_events(
    execution_id: str,
    request: Request,
    after_sequence: int = Query(default=0, ge=0),
    follow: bool = Query(default=True),
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
):
    """断线恢复：按 sequence 重放事件；未到终态时可继续跟随。"""
    try:
        get_execution_scoped(session, user, execution_id)
    except (NotFoundError, ForbiddenError) as exc:
        raise _error(exc) from exc

    last_event_id = request.headers.get("last-event-id", "").strip()
    cursor = after_sequence
    if last_event_id.isdigit():
        cursor = max(cursor, int(last_event_id))
    return StreamingResponse(
        stream_execution_events(execution_id, cursor, follow=follow),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )

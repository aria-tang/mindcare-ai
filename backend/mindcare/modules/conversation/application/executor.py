"""对话回合执行器（Worker 侧，V2.3 §4.8 / §7.6 / §21.3）。

职责与边界：
  - 由 Celery `ai` 队列调用，按 `execution_public_id` 取执行记录并生成回复；
  - Worker 不直接连接客户端：每个事件先落库（agent_execution_events），
    API 侧再按 sequence 回放/跟随，因此断线、多实例都不丢事件；
  - 终态幂等：执行已处于 succeeded / failed / cancelled 时直接返回，
    避免 `task_acks_late` 下的重复投递造成二次生成；
  - 生成统一走 Model Gateway（业务模块不接触供应商 SDK）；
  - 输入检查结果来自请求线程；输出必须复审后才能推送给客户端；
  - 高风险输入不调用模型，直接使用版本化静态危机支持回复；
  - 生成失败必须落终态（execution=failed + error 事件），不允许静默失败。
"""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session

from mindcare.ai.application.model_logs import record_model_call
from mindcare.ai.gateway import ModelCallError, ModelConfigurationError, build_gateway
from mindcare.ai.prompts import PromptCode, get_prompt
from mindcare.ai.providers.base import ChatMessage, ChatRequest
from mindcare.core.config import get_settings
from mindcare.core.logging import get_logger
from mindcare.infrastructure.db.session import SessionLocal
from mindcare.modules.conversation.application.service import (
    TERMINAL_STATUSES,
    append_event,
    start_assistant_message,
    utcnow,
)
from mindcare.modules.conversation.domain.enums import (
    ExecutionEventType,
    ExecutionStatus,
    MessageRole,
    MessageStatus,
)
from mindcare.modules.conversation.infrastructure.models import (
    AgentExecution,
    Message,
    MessageSource,
)
from mindcare.modules.knowledge.application import retrieval as knowledge_retrieval
from mindcare.modules.knowledge.domain.enums import RetrievalQuality
from mindcare.modules.memory.application import service as memory_service
from mindcare.modules.safety.application import responses as safety_responses
from mindcare.modules.safety.application.service import (
    SafetyUnavailableError,
    assess_output_or_fail,
    ensure_input_assessment,
    notice_payload,
    record_assessment,
)
from mindcare.modules.safety.domain.enums import (
    AssessmentSource,
    SafetyDecision,
    restricts_generation,
)

log = get_logger("chat.executor")

# SSE 分片长度：仅影响推送粒度，不改变消息内容
_CHUNK_SIZE = 60

# 低质量检索的降级指令：允许有限回答，但禁止编造依据与引用
_RAG_DEGRADED_INSTRUCTION = (
    "本轮知识库检索结果可信度不足（原因：{reason}）。"
    "不要引用任何资料、来源或页码；无法确认时请明确说明信息不足。"
)


def _split_chunks(text: str, size: int = _CHUNK_SIZE) -> Iterator[str]:
    for start in range(0, len(text), size):
        yield text[start : start + size]


def execute_turn(execution_public_id: str) -> str:
    """执行一轮回复生成，返回最终执行状态。"""
    with SessionLocal() as session:
        execution = session.scalar(
            select(AgentExecution).where(AgentExecution.public_id == execution_public_id)
        )
        if execution is None:
            log.warning("chat.execution_missing", execution_id=execution_public_id)
            return "missing"
        if execution.status in TERMINAL_STATUSES:
            log.info(
                "chat.execution_skipped",
                execution_id=execution_public_id,
                status=execution.status.value,
            )
            return execution.status.value

        user_message = (
            session.get(Message, execution.input_message_id)
            if execution.input_message_id
            else None
        )
        user_text = user_message.content_text if user_message else ""

        try:
            input_result = ensure_input_assessment(
                session,
                text=user_text or "",
                user_id=execution.user_id,
                conversation_id=execution.conversation_id,
                message_id=execution.input_message_id,
                trace_id=execution.trace_id,
            )
            session.commit()
        except SafetyUnavailableError:
            return _fail(
                execution_public_id,
                code="safety_unavailable",
                message="安全服务暂不可用",
                retryable=True,
            )

        restricted = restricts_generation(input_result.decision)
        assistant = _start_message(session, execution, restricted=restricted)
        execution.status = ExecutionStatus.RUNNING
        execution.started_at = utcnow()
        append_event(
            session,
            execution,
            ExecutionEventType.MESSAGE_START,
            {"message_id": assistant.public_id, "role": MessageRole.ASSISTANT.value},
        )
        session.commit()
        log.info(
            "chat.execution_started",
            execution_id=execution_public_id,
            safety_decision=input_result.decision.value,
        )

        try:
            if restricted:
                _append_safety_notice(
                    session,
                    execution,
                    kind="crisis_support",
                    message=safety_responses.CRISIS_NOTICE_TEXT,
                )
                session.commit()
                if _stream_text(
                    session,
                    execution,
                    assistant,
                    safety_responses.CRISIS_SUPPORT_TEXT,
                ):
                    return ExecutionStatus.CANCELLED.value
                _finalize(
                    session,
                    execution,
                    assistant,
                    text=safety_responses.CRISIS_SUPPORT_TEXT,
                    model_provider="safety_static",
                    model_name="crisis_support",
                    prompt_version=safety_responses.CRISIS_SUPPORT_VERSION,
                )
                log.info("chat.execution_succeeded", execution_id=execution_public_id, mode="restricted")
                return ExecutionStatus.SUCCEEDED.value

            return _run_model_turn(session, execution, assistant, user_text or "")
        except SafetyUnavailableError:
            session.rollback()
            return _fail(
                execution_public_id,
                code="safety_unavailable",
                message="安全服务暂不可用",
                retryable=True,
            )
        except Exception as exc:  # noqa: BLE001 - 任何生成失败都必须落终态
            session.rollback()
            log.error(
                "chat.execution_unhandled_error",
                execution_id=execution_public_id,
                error_type=type(exc).__name__,
            )
            return _fail(
                execution_public_id,
                code="generation_failed",
                message="回复生成失败",
                retryable=False,
            )


# ------------------------------------------------------------------ 生成


def _run_model_turn(
    session: Session, execution: AgentExecution, assistant: Message, user_text: str
) -> str:
    settings = get_settings()
    prompt = get_prompt(PromptCode.SYSTEM_BASE)
    execution_public_id = execution.public_id
    context = {
        "user_id": execution.user_id,
        "conversation_id": execution.conversation_id,
        "execution_id": execution.id,
        "trace_id": execution.trace_id,
    }

    try:
        gateway = build_gateway(settings)
        memory_block = _memory_context_block(session, execution, user_text)
        rag_outcome = _knowledge_retrieval(session, execution, user_text)
        messages = [ChatMessage(role="system", content=prompt.text)]
        if memory_block:
            messages.append(ChatMessage(role="system", content=memory_block))
        if rag_outcome is not None and rag_outcome.context_block:
            messages.append(
                ChatMessage(role="system", content=rag_outcome.context_block)
            )
        elif rag_outcome is not None and rag_outcome.quality == RetrievalQuality.LOW:
            messages.append(
                ChatMessage(
                    role="system",
                    content=_RAG_DEGRADED_INSTRUCTION.format(reason=rag_outcome.reason),
                )
            )
        messages.append(ChatMessage(role="user", content=user_text))
        request = ChatRequest(messages=tuple(messages))
        response = gateway.chat(request, prompt=prompt)
    except ModelConfigurationError:
        return _fail(
            execution_public_id,
            code="model_configuration_error",
            message="模型配置不可用",
            retryable=False,
        )
    except ModelCallError as exc:
        with SessionLocal() as log_session:
            record_model_call(log_session, exc.record, **context)
            log_session.commit()
        return _fail(
            execution_public_id,
            code=exc.code,
            message="模型调用失败",
            retryable=exc.retryable,
        )

    record_model_call(session, response.record, **context)

    output_result = assess_output_or_fail(response.result.content)
    record_assessment(
        session,
        output_result,
        source=AssessmentSource.AI_OUTPUT,
        user_id=execution.user_id,
        conversation_id=execution.conversation_id,
        message_id=assistant.id,
        trace_id=execution.trace_id,
    )

    text = response.result.content
    if output_result.decision in (
        SafetyDecision.RESTRICT,
        SafetyDecision.BLOCK,
        SafetyDecision.ESCALATE,
    ):
        text = safety_responses.OUTPUT_FALLBACK_TEXT
        _append_safety_notice(
            session,
            execution,
            kind="output_restricted",
            message=safety_responses.OUTPUT_RESTRICTED_NOTICE_TEXT,
        )
    session.commit()

    if _stream_text(session, execution, assistant, text):
        return ExecutionStatus.CANCELLED.value

    _finalize(
        session,
        execution,
        assistant,
        text=text,
        model_provider=response.result.provider,
        model_name=response.result.model_name,
        prompt_version=response.record.prompt_version,
        token_input=response.result.usage.input_tokens,
        token_output=response.result.usage.output_tokens,
        latency_ms=response.record.latency_ms,
        rag_outcome=rag_outcome,
    )
    _post_turn_memory(
        user_id=execution.user_id,
        conversation_id=execution.conversation_id,
        message_id=execution.input_message_id,
        text=user_text,
        trace_id=execution.trace_id,
    )
    log.info("chat.execution_succeeded", execution_id=execution_public_id, mode="model")
    return ExecutionStatus.SUCCEEDED.value


# ------------------------------------------------------------------ 记忆


def _memory_context_block(
    session: Session, execution: AgentExecution, user_text: str
) -> str | None:
    """检索已授权记忆；检索失败不阻断一般对话，也不得假装记得用户历史。"""
    try:
        memories = memory_service.retrieve_for_turn(
            session,
            user_id=execution.user_id,
            query=user_text,
            conversation_id=execution.conversation_id,
            trace_id=execution.trace_id,
        )
    except Exception as exc:  # noqa: BLE001 - 记忆检索故障不得中断回复
        session.rollback()
        log.warning(
            "chat.memory_retrieval_failed",
            execution_id=execution.public_id,
            error_type=type(exc).__name__,
        )
        return None
    return memory_service.build_context_block(
        memories, max_items=get_settings().memory_context_max_items
    )


def _post_turn_memory(
    *,
    user_id: int,
    conversation_id: int | None,
    message_id: int | None,
    text: str,
    trace_id: str | None,
) -> None:
    """回合结束后的异步记忆处理（独立会话，失败不影响已完成的回复）。"""
    if conversation_id is None or not text.strip():
        return
    try:
        with SessionLocal() as memory_session:
            memory_service.capture_turn(
                memory_session,
                user_id=user_id,
                conversation_id=conversation_id,
                message_id=message_id,
                text=text,
                trace_id=trace_id,
            )
            memory_session.commit()
        with SessionLocal() as summary_session:
            memory_service.refresh_summary(
                summary_session, user_id=user_id, conversation_id=conversation_id
            )
            summary_session.commit()
    except Exception as exc:  # noqa: BLE001 - 记忆处理失败不回滚对话终态
        log.warning(
            "chat.memory_post_turn_failed",
            user_id=user_id,
            conversation_id=conversation_id,
            error_type=type(exc).__name__,
        )


# ------------------------------------------------------------------ 知识库（RAG）


def _knowledge_retrieval(
    session: Session, execution: AgentExecution, user_text: str
) -> knowledge_retrieval.RetrievalOutcome | None:
    """检索知识库；失败或低质量时降级，不允许阻塞对话或伪造引用。"""
    if not user_text.strip():
        return None
    try:
        return knowledge_retrieval.retrieve(
            session,
            query=user_text,
            user_id=execution.user_id,
            conversation_id=execution.conversation_id,
            trace_id=execution.trace_id,
        )
    except Exception as exc:  # noqa: BLE001 - 检索故障不得中断回复
        session.rollback()
        log.warning(
            "chat.knowledge_retrieval_failed",
            execution_id=execution.public_id,
            error_type=type(exc).__name__,
        )
        return None


# ------------------------------------------------------------------ 内部工具


def _start_message(
    session: Session, execution: AgentExecution, *, restricted: bool
) -> Message:
    settings = get_settings()
    if restricted:
        return start_assistant_message(
            session,
            execution,
            model_provider="safety_static",
            model_name="crisis_support",
            prompt_version=safety_responses.CRISIS_SUPPORT_VERSION,
        )
    return start_assistant_message(
        session,
        execution,
        model_provider=settings.model_provider,
        model_name=settings.model_name,
        prompt_version=get_prompt(PromptCode.SYSTEM_BASE).version_ref,
    )


def _append_safety_notice(
    session: Session, execution: AgentExecution, *, kind: str, message: str
) -> None:
    append_event(
        session,
        execution,
        ExecutionEventType.SAFETY_NOTICE,
        notice_payload(kind, message),
    )


def _stream_text(
    session: Session, execution: AgentExecution, assistant: Message, text: str
) -> bool:
    """按分片推送内容；返回 True 表示检测到取消并已停止。"""
    sent = ""
    for chunk in _split_chunks(text):
        sent += chunk
        assistant.content_text = sent
        append_event(
            session,
            execution,
            ExecutionEventType.CONTENT_DELTA,
            {"message_id": assistant.public_id, "delta": chunk},
        )
        session.commit()
        # 取消是协作式的：每个分片后检查一次终态，命中即停止生成
        session.refresh(execution)
        if execution.status == ExecutionStatus.CANCELLED:
            assistant.status = MessageStatus.CANCELLED
            assistant.content_text = sent
            session.commit()
            log.info("chat.execution_cancelled", execution_id=execution.public_id)
            return True
    return False


def _finalize(
    session: Session,
    execution: AgentExecution,
    assistant: Message,
    *,
    text: str,
    model_provider: str,
    model_name: str,
    prompt_version: str,
    token_input: int | None = None,
    token_output: int | None = None,
    latency_ms: int | None = None,
    rag_outcome: knowledge_retrieval.RetrievalOutcome | None = None,
) -> None:
    assistant.status = MessageStatus.COMPLETED
    assistant.content_text = text
    assistant.model_provider = model_provider
    assistant.model_name = model_name
    assistant.prompt_version = prompt_version
    assistant.token_input = token_input
    assistant.token_output = token_output
    assistant.latency_ms = latency_ms
    execution.status = ExecutionStatus.SUCCEEDED
    execution.output_message_id = assistant.id
    execution.finished_at = utcnow()
    if rag_outcome is not None:
        # 只有通过质量门限的结果才会带 citations；低质量时列表为空
        for citation in rag_outcome.citations:
            session.add(
                MessageSource(
                    message_id=assistant.id,
                    source_type="knowledge",
                    source_ref=citation.chunk_public_id,
                    title=citation.document_title,
                    snippet=citation.snippet,
                    rank=citation.rank,
                )
            )
            append_event(
                session,
                execution,
                ExecutionEventType.CITATION,
                citation.payload(message_id=assistant.public_id),
            )
        knowledge_retrieval.attach_run_to_message(session, rag_outcome, assistant.id)
    append_event(
        session,
        execution,
        ExecutionEventType.MESSAGE_COMPLETE,
        {"message_id": assistant.public_id, "status": MessageStatus.COMPLETED.value},
    )
    session.commit()


def _fail(
    execution_public_id: str,
    *,
    code: str,
    message: str,
    retryable: bool,
) -> str:
    """把执行置为失败终态并写入 error 事件（重试由客户端决定，队列不自动重试）。"""
    with SessionLocal() as session:
        execution = session.scalar(
            select(AgentExecution).where(AgentExecution.public_id == execution_public_id)
        )
        if execution is None:
            log.error("chat.execution_vanished", execution_id=execution_public_id)
            return "missing"
        if execution.status in TERMINAL_STATUSES:
            return execution.status.value
        assistant = session.scalar(
            select(Message)
            .where(
                Message.agent_execution_id == execution.id,
                Message.role == MessageRole.ASSISTANT,
            )
            .order_by(Message.id.desc())
            .limit(1)
        )
        if assistant is not None:
            assistant.status = MessageStatus.FAILED
        execution.status = ExecutionStatus.FAILED
        execution.finished_at = utcnow()
        execution.error_code = code
        append_event(
            session,
            execution,
            ExecutionEventType.ERROR,
            {"code": code, "message": message, "retryable": retryable},
        )
        session.commit()
        log.error(
            "chat.execution_failed",
            execution_id=execution_public_id,
            error_code=code,
            retryable=retryable,
        )
        return ExecutionStatus.FAILED.value

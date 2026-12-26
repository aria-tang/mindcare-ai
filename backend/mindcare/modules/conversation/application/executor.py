"""对话回合执行器（Worker 侧，V2.3 §4.8 / §7.6 / §15.9 / §21.3）。

职责与边界：
  - 由 Celery `ai` 队列调用，按 `execution_public_id` 取执行记录并生成回复；
  - 编排交给 LangGraph 主图（`agent_runtime.graph`）：Input Safety → 上下文/计划 →
    并行记忆与知识检索 → 汇合 → 生成 → Output Safety；
  - Worker 不直接连接客户端：每个事件先落库（agent_execution_events），
    API 侧再按 sequence 回放/跟随，因此断线、多实例都不丢事件；
  - Checkpoint（Redis）只用于图状态恢复，业务事实仍以 MySQL 为准（ADR-030）；
  - 终态幂等：执行已处于 succeeded / failed / cancelled 时直接返回，
    避免 `task_acks_late` 下的重复投递造成二次生成；
  - 生成统一走 Model Gateway（业务模块不接触供应商 SDK）；
  - 高风险输入不调用模型，图内直接使用版本化静态危机支持回复；
  - 生成失败必须落终态（execution=failed + error 事件），不允许静默失败。
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from mindcare.agent_runtime.checkpointer import new_thread_id
from mindcare.agent_runtime.graph import build_initial_state, run_turn
from mindcare.agent_runtime.guards import CAPABILITY_SPECS
from mindcare.agent_runtime.hitl import persist_pending_action
from mindcare.agent_runtime.state import AgentState
from mindcare.ai.application.model_logs import record_model_call
from mindcare.ai.gateway import ModelCallError, ModelConfigurationError
from mindcare.ai.prompts import PromptCode, get_prompt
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
from mindcare.modules.emotion.application import service as emotion_service
from mindcare.modules.growth.application import service as growth_service
from mindcare.modules.knowledge.application import retrieval as knowledge_retrieval
from mindcare.modules.memory.application import service as memory_service
from mindcare.modules.safety.application import responses as safety_responses
from mindcare.modules.safety.application.service import (
    SafetyUnavailableError,
    ensure_input_assessment,
    notice_payload,
)
from mindcare.modules.safety.domain.enums import restricts_generation

log = get_logger("chat.executor")

# SSE 分片长度：仅影响推送粒度，不改变消息内容
_CHUNK_SIZE = 60


def _split_chunks(text: str, size: int = _CHUNK_SIZE) -> Iterator[str]:
    for start in range(0, len(text), size):
        yield text[start : start + size]


def execute_turn(execution_public_id: str) -> str:
    """执行一轮回复生成，返回最终执行状态。"""
    prepared = _prepare_execution(execution_public_id)
    if isinstance(prepared, str):
        return prepared
    execution_id, assistant_id, thread_id, state = prepared

    try:
        final_state = run_turn(state, thread_id=thread_id)
    except SafetyUnavailableError:
        return _fail(
            execution_public_id,
            code="safety_unavailable",
            message="安全服务暂不可用",
            retryable=True,
        )
    except ModelConfigurationError:
        return _fail(
            execution_public_id,
            code="model_configuration_error",
            message="模型配置不可用",
            retryable=False,
        )
    except ModelCallError as exc:
        with SessionLocal() as log_session:
            record_model_call(
                log_session,
                exc.record,
                user_id=state["user_id"],
                conversation_id=state["conversation_id"],
                execution_id=state["execution_id"],
                trace_id=state["trace_id"],
            )
            log_session.commit()
        return _fail(
            execution_public_id,
            code=exc.code,
            message="模型调用失败",
            retryable=exc.retryable,
        )
    except Exception as exc:  # noqa: BLE001 - 任何图执行失败都必须落终态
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

    return _emit_outcome(
        execution_public_id,
        execution_id=execution_id,
        assistant_id=assistant_id,
        # 图返回的是 TypedDict State，输出侧只按 dict 读取，此处做一次类型收敛
        state=cast(dict, final_state),
    )


# ------------------------------------------------------------------ 准备


def _read_capability_request(user_message: Message | None) -> dict:
    """从输入消息的元数据读取受控能力请求（仅白名单能力保留，其余丢弃）。"""
    if user_message is None or not isinstance(user_message.content_json, dict):
        return {}
    raw = user_message.content_json.get("capability_request")
    if not isinstance(raw, dict):
        return {}
    capabilities = [
        str(name).strip().lower()
        for name in (raw.get("capabilities") or [])
        if str(name).strip().lower() in CAPABILITY_SPECS
    ]
    params = raw.get("params") if isinstance(raw.get("params"), dict) else {}
    return {"capabilities": capabilities[:2], "params": params}


def _prepare_execution(
    execution_public_id: str,
) -> tuple[int, int, str, AgentState] | str:
    """同步输入校验 + 建助手消息 + 事件落库；返回图执行所需的最小上下文。

    返回字符串表示已提前结束（记录缺失、幂等跳过或安全服务不可用）。
    """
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
        # 受控能力请求由客户端显式声明（服务端校验白名单），不从模型输出推断
        capability_request = _read_capability_request(user_message)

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
        # 线程标识由服务端生成，并与执行记录一一对应（§15.7.1 / §15.7.3）
        if not execution.thread_id:
            execution.thread_id = new_thread_id()
        thread_id = execution.thread_id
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
            thread_id=thread_id,
        )

        state = build_initial_state(
            user_id=execution.user_id,
            # 执行记录始终由消息创建，conversation_id 实际非空（列可为空仅为外键删除兼容）
            conversation_id=cast(int, execution.conversation_id),
            message_id=execution.input_message_id,
            assistant_message_id=assistant.id,
            execution_id=execution.id,
            execution_public_id=execution.public_id,
            thread_id=thread_id,
            trace_id=execution.trace_id,
            request_id=execution.trace_id,
            user_message=user_text or "",
            restricted=restricted,
            requested_capabilities=capability_request.get("capabilities"),
            capability_params=capability_request.get("params"),
        )
        return execution.id, assistant.id, thread_id, state


# ------------------------------------------------------------------ 输出


def _emit_outcome(
    execution_public_id: str,
    *,
    execution_id: int,
    assistant_id: int,
    state: dict,
) -> str:
    """按图结果推送内容并落终态：先补安全提示，再分片推送，最后固化消息。"""
    safe = state.get("safe_response") or {}
    text = safe.get("text") or ""
    kind = safe.get("kind")
    draft = state.get("response_draft") or {}
    rag_result = state.get("rag_result")

    with SessionLocal() as session:
        execution = session.get(AgentExecution, execution_id)
        assistant = session.get(Message, assistant_id)
        if execution is None or assistant is None:
            log.error("chat.execution_vanished", execution_id=execution_public_id)
            return "missing"
        if execution.status in TERMINAL_STATUSES:
            return execution.status.value

        if kind == "crisis_support":
            _append_safety_notice(
                session,
                execution,
                kind="crisis_support",
                message=safety_responses.CRISIS_NOTICE_TEXT,
            )
        elif safe.get("restricted"):
            _append_safety_notice(
                session,
                execution,
                kind="output_restricted",
                message=safety_responses.OUTPUT_RESTRICTED_NOTICE_TEXT,
            )
        session.commit()

        # 图执行期间用户可能已取消：先检查一次，避免把已取消执行写回成功
        session.refresh(execution)
        if execution.status == ExecutionStatus.CANCELLED:
            assistant.status = MessageStatus.CANCELLED
            session.commit()
            log.info("chat.execution_cancelled", execution_id=execution_public_id)
            return ExecutionStatus.CANCELLED.value

        if _stream_text(session, execution, assistant, text):
            return ExecutionStatus.CANCELLED.value

        # 阶段 5：图停在待确认中断处 -> 落待确认动作并推送 action_required
        if state.get("status") == "waiting_user" and state.get("pending_action"):
            _register_pending_action(session, execution, state)

        if kind == "crisis_support":
            _finalize(
                session,
                execution,
                assistant,
                text=text,
                model_provider="safety_static",
                model_name="crisis_support",
                prompt_version=safety_responses.CRISIS_SUPPORT_VERSION,
            )
            log.info(
                "chat.execution_succeeded",
                execution_id=execution_public_id,
                mode="restricted",
            )
            return ExecutionStatus.SUCCEEDED.value

        _finalize(
            session,
            execution,
            assistant,
            text=text,
            model_provider=draft.get("model_provider") or get_settings().model_provider,
            model_name=draft.get("model_name") or get_settings().model_name,
            prompt_version=draft.get("prompt_version") or "unknown",
            token_input=draft.get("token_input"),
            token_output=draft.get("token_output"),
            latency_ms=draft.get("latency_ms"),
            rag_result=rag_result,
        )
        _post_turn_memory(
            user_id=execution.user_id,
            conversation_id=execution.conversation_id,
            message_id=execution.input_message_id,
            text=state.get("user_message") or "",
            trace_id=execution.trace_id,
        )
        _post_turn_business(
            user_id=execution.user_id,
            conversation_id=execution.conversation_id,
            text=state.get("user_message") or "",
            trace_id=execution.trace_id,
        )
        log.info("chat.execution_succeeded", execution_id=execution_public_id, mode="model")
        return ExecutionStatus.SUCCEEDED.value


def emit_resumed_reply(execution_public_id: str, state: dict) -> None:
    """HITL 恢复后把模型回复写入原助手消息并补推事件（跨会话闭环）。

    受控能力在 `capability_await` 真实中断时，本轮只推了确认卡片；
    用户确认/拒绝后图恢复执行并生成正文，但此时执行已是终态，
    `_emit_outcome` 会直接跳过。因此单独提供本函数：消息与事件仍由执行器
    唯一写入，节点与 HITL 服务不直接落库。
    """
    safe = state.get("safe_response") or {}
    draft = state.get("response_draft") or {}
    text = str(draft.get("text") or safe.get("text") or "")
    if not text.strip():
        return

    with SessionLocal() as session:
        execution = session.scalar(
            select(AgentExecution).where(AgentExecution.public_id == execution_public_id)
        )
        if execution is None or execution.output_message_id is None:
            return
        assistant = session.get(Message, execution.output_message_id)
        # 幂等：已有正文说明写过了（重复确认/重复恢复不重复追加）
        if assistant is None or (assistant.content_text or "").strip():
            return
        if _stream_text(session, execution, assistant, text):
            return
        _finalize(
            session,
            execution,
            assistant,
            text=text,
            model_provider=draft.get("model_provider") or get_settings().model_provider,
            model_name=draft.get("model_name") or get_settings().model_name,
            prompt_version=draft.get("prompt_version") or "unknown",
            token_input=draft.get("token_input"),
            token_output=draft.get("token_output"),
            latency_ms=draft.get("latency_ms"),
            rag_result=state.get("rag_result"),
        )
        log.info("chat.resumed_reply_emitted", execution_id=execution_public_id)


# ------------------------------------------------------------------ 记忆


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


def _post_turn_business(
    *,
    user_id: int,
    conversation_id: int | None,
    text: str,
    trace_id: str | None,
) -> None:
    """回合结束后的业务候选生成（情绪/成长），各自独立会话且互不影响。

    约束：
      - 只生成「候选」，是否落库由用户确认决定；
      - 任一步失败只记 warning，不回滚已完成的回复。
    """
    if conversation_id is None or not text.strip():
        return
    steps = (
        ("emotion", emotion_service.capture_turn),
        ("growth", growth_service.capture_turn),
    )
    for name, capture in steps:
        try:
            with SessionLocal() as business_session:
                capture(
                    business_session,
                    user_id=user_id,
                    conversation_id=conversation_id,
                    text=text,
                    trace_id=trace_id,
                )
                business_session.commit()
        except Exception as exc:  # noqa: BLE001 - 候选生成失败不影响对话终态
            log.warning(
                "chat.business_post_turn_failed",
                step=name,
                user_id=user_id,
                conversation_id=conversation_id,
                error_type=type(exc).__name__,
            )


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


def _register_pending_action(session: Session, execution: AgentExecution, state: dict) -> None:
    """把待确认动作落库并推送 `action_required`（内容已脱敏，无凭据与原文）。"""
    try:
        row = persist_pending_action(session, state)
        append_event(
            session,
            execution,
            ExecutionEventType.ACTION_REQUIRED,
            {
                "action_id": row.public_id,
                "capability": row.capability,
                "action_type": row.action_type,
                "prompt_text": row.prompt_text,
                "params": row.payload_json or {},
                "expires_at": row.expires_at.isoformat(timespec="seconds") + "Z",
            },
        )
        session.commit()
        log.info(
            "chat.action_required",
            execution_id=execution.public_id,
            action_id=row.public_id,
            capability=row.capability,
        )
    except Exception as exc:  # noqa: BLE001 - 落库失败不改变本轮回复终态
        session.rollback()
        log.warning(
            "chat.action_required_persist_failed",
            execution_id=execution.public_id,
            error_type=type(exc).__name__,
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
    rag_result: dict | None = None,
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
    if rag_result:
        # 只有通过质量门限的结果才会带 citations；低质量时列表为空
        for citation in rag_result.get("citations") or []:
            session.add(
                MessageSource(
                    message_id=assistant.id,
                    source_type="knowledge",
                    source_ref=citation.get("source_id"),
                    title=citation.get("title"),
                    snippet=citation.get("snippet"),
                    rank=citation.get("rank"),
                )
            )
            append_event(
                session,
                execution,
                ExecutionEventType.CITATION,
                {**citation, "message_id": assistant.public_id},
            )
        knowledge_retrieval.attach_run_by_public_id(
            session, rag_result.get("run_public_id"), assistant.id
        )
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

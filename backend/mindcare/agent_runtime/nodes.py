"""主图节点实现（V2.3 §15.2.2 / §15.3.3 / §15.9.1）。

统一约定：
  - 节点只返回局部更新（不原地修改 State），Schema 见 `state.AgentState`；
  - 每个节点自己开短事务会话：并行分支运行在不同线程，禁止共享 ORM Session；
  - 节点不直接写业务事实表（消息、执行终态、SSE 事件由 Worker 在流式边界完成），
    避免图内与执行器双写；
  - 检索类故障降级为告警，不阻断一般对话；Safety 故障一律向上抛（fail-closed）；
  - 日志只记录执行 ID、节点名、耗时与错误类型，不记录对话正文。
"""

from __future__ import annotations

import time

from sqlalchemy import select

from mindcare.agent_runtime.routing import CAPABILITY_NODES
from mindcare.agent_runtime.state import AgentState
from mindcare.ai.application.model_logs import record_model_call
from mindcare.ai.gateway import build_gateway
from mindcare.ai.prompts import PromptCode, get_prompt
from mindcare.ai.providers.base import ChatMessage, ChatRequest
from mindcare.core.config import Settings, get_settings
from mindcare.core.logging import get_logger
from mindcare.infrastructure.db.session import SessionLocal
from mindcare.modules.conversation.infrastructure.models import Message
from mindcare.modules.knowledge.application import retrieval as knowledge_retrieval
from mindcare.modules.knowledge.domain.enums import RetrievalQuality
from mindcare.modules.memory.application import service as memory_service
from mindcare.modules.safety.application import responses as safety_responses
from mindcare.modules.safety.application.service import (
    assess_output_or_fail,
    ensure_input_assessment,
    record_assessment,
)
from mindcare.modules.safety.domain.enums import (
    AssessmentSource,
    SafetyDecision,
    restricts_generation,
)

log = get_logger("agent_runtime.nodes")

# 低质量检索的降级指令：允许有限回答，但禁止编造依据与引用
_RAG_DEGRADED_INSTRUCTION = (
    "本轮知识库检索结果可信度不足（原因：{reason}）。"
    "不要引用任何资料、来源或页码；无法确认时请明确说明信息不足。"
)

_RESTRICTING_DECISIONS = (
    SafetyDecision.RESTRICT,
    SafetyDecision.BLOCK,
    SafetyDecision.ESCALATE,
)


# ---------------------------------------------------------------- 安全门禁


def input_safety(state: AgentState) -> dict:
    """Input Safety 的图内防御性复核（复用请求线程已落库的评估）。

    正常路径下评估记录已在 API 线程写入；此处只做复核与缺失补评，
    失败时抛 `SafetyUnavailableError`，由执行器落 failed 终态（不生成内容）。
    """
    with SessionLocal() as session:
        result = ensure_input_assessment(
            session,
            text=state["user_message"],
            user_id=state["user_id"],
            conversation_id=state["conversation_id"],
            message_id=state.get("message_id"),
            trace_id=state["trace_id"],
        )
        session.commit()
    return {
        "restricted": restricts_generation(result.decision),
        "safety_decision": result.decision.value,
        "status": "running",
    }


def safety_response(state: AgentState) -> dict:
    """受限/危机分支：使用版本化静态支持话术，不调用模型。"""
    log.info(
        "agent.node.safety_response",
        execution_id=state["execution_public_id"],
        safety_decision=state.get("safety_decision"),
    )
    return {
        "safe_response": {
            "text": safety_responses.CRISIS_SUPPORT_TEXT,
            "kind": "crisis_support",
            "restricted": True,
            "prompt_version": safety_responses.CRISIS_SUPPORT_VERSION,
        },
        "status": "succeeded",
    }


# ---------------------------------------------------------------- 上下文与计划


def assemble_context(state: AgentState) -> dict:
    """组装最小执行上下文（§15.2.2：不越权补读，不复制完整档案）。

    本阶段只读取服务端配置与执行上下文；历史对话与附件由领域 Service 在需要时
    按 owner/Consent 再次校验，避免把整段对话复制进 State 与 Checkpoint。
    """
    settings = get_settings()
    has_text = bool(state["user_message"].strip())
    return {
        "context_bundle": {
            "locale": state["locale"],
            "timezone": state["timezone"],
            "memory_enabled": has_text and settings.memory_retrieval_limit > 0,
            "rag_enabled": has_text,
        }
    }


def plan_intent(state: AgentState) -> dict:
    """规则式意图计划：决定需要哪些能力，未知能力丢弃并告警。

    本阶段不调用模型做规划（避免把路由权交给 LLM）：能力集合只来自静态规则，
    且最终仍要经过 `routing.CAPABILITY_NODES` 白名单过滤。
    """
    bundle = state.get("context_bundle") or {}
    requested: list[str] = []
    if bundle.get("memory_enabled"):
        requested.append("memory")
    if bundle.get("rag_enabled"):
        requested.append("rag")

    selected = [name for name in requested if name in CAPABILITY_NODES]
    warnings = [
        {"code": "capability_dropped", "capability": name}
        for name in requested
        if name not in CAPABILITY_NODES
    ]
    return {
        "intent_plan": {
            "category": "conversation",
            "source": "static_rules",
            "capabilities": requested,
        },
        "selected_capabilities": selected,
        "needs_clarification": False,
        "warnings": warnings,
    }


# ---------------------------------------------------------------- 并行检索


def memory_retrieval(state: AgentState) -> dict:
    """读取已授权长期记忆；故障降级为告警，不得假装记得用户历史。

    检索状态（是否执行、向量是否降级、注入了哪些记忆与分数）写入
    `memory_result.retrieval`，供排查「为什么这轮没记得」使用。
    """
    started = time.monotonic()
    try:
        with SessionLocal() as session:
            outcome = memory_service.retrieve_with_trace(
                session,
                user_id=state["user_id"],
                query=state["user_message"],
                conversation_id=state["conversation_id"],
                trace_id=state["trace_id"],
            )
            count = len(outcome.memories)
            session.commit()
    except Exception as exc:  # noqa: BLE001 - 记忆检索故障不得中断回复
        log.warning(
            "agent.node.memory_failed",
            execution_id=state["execution_public_id"],
            error_type=type(exc).__name__,
            latency_ms=int((time.monotonic() - started) * 1000),
        )
        return {
            "memory_result": {"block": None, "count": 0, "degraded": True},
            "warnings": [{"code": "memory_unavailable"}],
        }
    log.info(
        "agent.node.memory_done",
        execution_id=state["execution_public_id"],
        count=count,
        degraded=outcome.degraded,
        latency_ms=int((time.monotonic() - started) * 1000),
    )
    result = {
        "block": outcome.context_block,
        "count": count,
        "degraded": outcome.degraded,
        "retrieval": outcome.trace,
    }
    if outcome.degraded:
        # 向量不可用时仍返回关键词结果，但要让上层知道本轮召回能力已下降
        return {
            "memory_result": result,
            "warnings": [{"code": "memory_vector_degraded", "reason": outcome.reason}],
        }
    return {"memory_result": result}


def rag_retrieval(state: AgentState) -> dict:
    """知识检索：区分「无结果」「低质量」「检索不可用」，不伪造引用。"""
    started = time.monotonic()
    try:
        with SessionLocal() as session:
            outcome = knowledge_retrieval.retrieve(
                session,
                query=state["user_message"],
                user_id=state["user_id"],
                conversation_id=state["conversation_id"],
                trace_id=state["trace_id"],
            )
            session.commit()
    except Exception as exc:  # noqa: BLE001 - 检索故障降级，不阻断对话
        log.warning(
            "agent.node.rag_failed",
            execution_id=state["execution_public_id"],
            error_type=type(exc).__name__,
            latency_ms=int((time.monotonic() - started) * 1000),
        )
        return {
            "rag_result": {
                "quality": "unavailable",
                "reason": "retrieval_unavailable",
                "context_block": None,
                "citations": [],
                "run_public_id": None,
            },
            "warnings": [{"code": "rag_unavailable"}],
        }

    result = {
        "quality": outcome.quality.value,
        "reason": outcome.reason,
        "context_block": outcome.context_block,
        "candidate_count": outcome.candidate_count,
        # 引用只传公开字段（与 SSE citation 载荷一致），不携带内部行 ID
        "citations": [citation.payload() for citation in outcome.citations],
        "run_public_id": outcome.run.public_id if outcome.run is not None else None,
    }
    log.info(
        "agent.node.rag_done",
        execution_id=state["execution_public_id"],
        quality=result["quality"],
        candidate_count=result["candidate_count"],
        latency_ms=int((time.monotonic() - started) * 1000),
    )
    return {"rag_result": result}


# ---------------------------------------------------------------- 汇合与生成


def merge_results(state: AgentState) -> dict:
    """按固定顺序组装系统上下文块（业务动作事实 -> 记忆 -> 知识/降级指令）。"""
    blocks: list[str] = []
    warnings: list[dict] = []

    # 受控能力的业务事实块必须最先注入：模型只能如实转述，不能自行编造结果
    capability = state.get("capability_result") or {}
    if capability.get("system_block"):
        blocks.append(capability["system_block"])
    if capability.get("outcome") in {"failed", "blocked"}:
        warnings.append({"code": f"capability_{capability.get('outcome')}"})

    memory = state.get("memory_result") or {}
    if memory.get("block"):
        blocks.append(memory["block"])
    if memory.get("degraded"):
        warnings.append({"code": "memory_unavailable"})

    rag = state.get("rag_result") or {}
    quality = rag.get("quality")
    if rag.get("context_block"):
        blocks.append(rag["context_block"])
    elif quality == RetrievalQuality.LOW.value:
        blocks.append(
            _RAG_DEGRADED_INSTRUCTION.format(reason=rag.get("reason") or "unknown")
        )
    if quality == "unavailable":
        warnings.append({"code": "rag_unavailable"})

    return {
        "merged_context": {
            "system_blocks": blocks,
            "memory_count": memory.get("count", 0),
            "rag_quality": quality,
        },
        "warnings": warnings,
    }


_HISTORY_ROLES = {"user", "assistant"}


def _load_history(state: AgentState, settings: Settings) -> list[ChatMessage]:
    """读取本会话最近历史（排除当前回合的输入消息与输出占位消息）。

    故障时不阻断本轮回复：返回空历史，仅记告警。
    """
    limit = max(0, settings.conversation_history_max_messages)
    if limit <= 0:
        return []
    excluded = {
        value
        for value in (state.get("message_id"), state.get("assistant_message_id"))
        if value is not None
    }
    stmt = (
        select(Message)
        .where(Message.conversation_id == state["conversation_id"])
        .where(Message.content_text.is_not(None))
        .order_by(Message.sequence.desc())
        .limit(limit + len(excluded))
    )
    try:
        with SessionLocal() as session:
            rows = list(session.scalars(stmt))
    except Exception as exc:  # noqa: BLE001 - 历史读取故障不阻断生成
        log.warning(
            "agent.node.history_failed",
            execution_id=state["execution_public_id"],
            error_type=type(exc).__name__,
        )
        return []

    history: list[ChatMessage] = []
    used_chars = 0
    for row in rows:  # 已按时间倒序，从最近一条往前取
        if row.id in excluded:
            continue
        role = row.role.value if hasattr(row.role, "value") else str(row.role)
        text = (row.content_text or "").strip()
        if not text or role not in _HISTORY_ROLES:
            continue
        if used_chars + len(text) > settings.conversation_history_max_chars:
            break
        used_chars += len(text)
        history.append(ChatMessage(role=role, content=text))
        if len(history) >= limit:
            break
    history.reverse()
    return history


def draft_response(state: AgentState) -> dict:
    """调用 Model Gateway 生成回复草稿；失败向上抛，由执行器统一落终态。

    多轮上下文：只注入本会话最近若干条历史（条数与总字数受配置约束），
    历史在节点内短事务读取，不写入 State/Checkpoint，避免敏感正文进入快照。
    """
    settings = get_settings()
    prompt = get_prompt(PromptCode.SYSTEM_BASE)
    messages = [ChatMessage(role="system", content=prompt.text)]
    for block in (state.get("merged_context") or {}).get("system_blocks") or []:
        messages.append(ChatMessage(role="system", content=block))
    messages.extend(_load_history(state, settings))
    messages.append(ChatMessage(role="user", content=state["user_message"]))

    started = time.monotonic()
    gateway = build_gateway(settings)
    response = gateway.chat(ChatRequest(messages=tuple(messages)), prompt=prompt)

    with SessionLocal() as session:
        record_model_call(
            session,
            response.record,
            user_id=state["user_id"],
            conversation_id=state["conversation_id"],
            execution_id=state["execution_id"],
            trace_id=state["trace_id"],
        )
        session.commit()

    log.info(
        "agent.node.draft_done",
        execution_id=state["execution_public_id"],
        model_name=response.result.model_name,
        latency_ms=int((time.monotonic() - started) * 1000),
    )
    return {
        "response_draft": {
            "text": response.result.content,
            "model_provider": response.result.provider,
            "model_name": response.result.model_name,
            "prompt_version": response.record.prompt_version,
            "token_input": response.result.usage.input_tokens,
            "token_output": response.result.usage.output_tokens,
            "latency_ms": response.record.latency_ms,
        }
    }


def output_safety(state: AgentState) -> dict:
    """Output Safety：未通过审核的内容一律替换为安全兜底文本（§15.5.3 第 9 条）。"""
    draft = state.get("response_draft") or {}
    text = draft.get("text") or ""
    result = assess_output_or_fail(text)
    restricted = result.decision in _RESTRICTING_DECISIONS
    final_text = safety_responses.OUTPUT_FALLBACK_TEXT if restricted else text

    with SessionLocal() as session:
        record_assessment(
            session,
            result,
            source=AssessmentSource.AI_OUTPUT,
            user_id=state["user_id"],
            conversation_id=state["conversation_id"],
            message_id=state.get("assistant_message_id"),
            trace_id=state["trace_id"],
        )
        session.commit()

    if restricted:
        log.warning(
            "agent.node.output_restricted",
            execution_id=state["execution_public_id"],
            safety_decision=result.decision.value,
        )
    return {
        "safe_response": {"text": final_text, "kind": "model", "restricted": restricted},
        "safety_decision": result.decision.value,
        "status": "succeeded",
    }

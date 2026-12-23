"""主图装配与单次执行入口（V2.3 §15.2.1 / §15.12.1）。

图结构（与文档节点清单对应）：
  START -> input_safety -> (受限) safety_response -> END
                        -> (允许) assemble_context -> plan_intent
       -> (受控能力) capability_guard -> capability_propose
            -> (通过) capability_await（interrupt，等待用户确认）
                 -> (确认) capability_execute -> capability_done
                 -> (拒绝) capability_skip    -> capability_done
            -> (拦截) capability_done
       -> {memory_retrieval | rag_retrieval}（并行分支，按需）
       -> merge_results -> draft_response -> output_safety -> END

说明：
  - 能力 fan-out 使用条件边返回节点名列表（静态白名单），零分支时直接汇合；
  - 受控能力仅在 `requested_capabilities` 命中白名单时进入，默认对话链路不变；
  - 有副作用的动作必须在 `capability_await` 的真实 `interrupt()` 之后执行，
    恢复入口只接受 `Command(resume=...)`，且恢复时会重新鉴权与复核 Consent；
  - Worker 负责流式推送与业务事实落库（`persist_and_emit` 在流式边界实现），
    节点不直接写消息/事件，避免与执行器双写；
  - Checkpoint 只用于图状态恢复，不作为业务事实权威源。
"""

from __future__ import annotations

import threading

from langgraph.graph import END, START, StateGraph

from mindcare.agent_runtime.capabilities import (
    capability_await,
    capability_done,
    capability_execute,
    capability_guard,
    capability_propose,
    capability_skip,
    route_after_decision,
    route_after_guard,
    route_after_propose,
)
from mindcare.agent_runtime.checkpointer import get_checkpointer
from mindcare.agent_runtime.nodes import (
    assemble_context,
    draft_response,
    input_safety,
    memory_retrieval,
    merge_results,
    output_safety,
    plan_intent,
    rag_retrieval,
    safety_response,
)
from mindcare.agent_runtime.routing import (
    CAPABILITY_GUARD_NODE,
    MERGE_NODE,
    route_after_input_safety,
    route_after_plan_intent,
    select_capabilities,
)
from mindcare.agent_runtime.state import AgentState
from mindcare.agent_runtime.telemetry import traced
from mindcare.core.config import get_settings
from mindcare.core.logging import get_logger

log = get_logger("agent_runtime.graph")

GRAPH_NAME = "mindcare_chat"
# 编排方式变更（线性 -> LangGraph 主图）后版本号递增，便于执行记录追溯
GRAPH_VERSION = "v3"
# 单次执行的节点跳数上限：防止路由异常导致无限循环
RECURSION_LIMIT = 25

_lock = threading.Lock()
_graph = None


def build_main_graph(checkpointer=None):
    """装配主图；`checkpointer=None` 时表示不带持久化（仅用于单元测试）。"""
    graph = StateGraph(AgentState)

    graph.add_node("input_safety", traced("input_safety")(input_safety))
    graph.add_node("safety_response", traced("safety_response")(safety_response))
    graph.add_node("assemble_context", traced("assemble_context")(assemble_context))
    graph.add_node("plan_intent", traced("plan_intent")(plan_intent))
    # 受控能力节点自带 branch="capability" 追踪，此处不再重复包装
    graph.add_node(CAPABILITY_GUARD_NODE, capability_guard)
    graph.add_node("capability_propose", capability_propose)
    graph.add_node("capability_await", capability_await)
    graph.add_node("capability_execute", capability_execute)
    graph.add_node("capability_skip", capability_skip)
    graph.add_node("capability_done", capability_done)
    graph.add_node("memory_retrieval", traced("memory_retrieval")(memory_retrieval))
    graph.add_node("rag_retrieval", traced("rag_retrieval")(rag_retrieval))
    graph.add_node(MERGE_NODE, traced(MERGE_NODE)(merge_results))
    graph.add_node("draft_response", traced("draft_response")(draft_response))
    graph.add_node("output_safety", traced("output_safety")(output_safety))

    graph.add_edge(START, "input_safety")
    graph.add_conditional_edges(
        "input_safety",
        route_after_input_safety,
        ["safety_response", "assemble_context"],
    )
    graph.add_edge("safety_response", END)
    graph.add_edge("assemble_context", "plan_intent")
    graph.add_conditional_edges(
        "plan_intent",
        route_after_plan_intent,
        [CAPABILITY_GUARD_NODE, "memory_retrieval", "rag_retrieval", MERGE_NODE],
    )
    # 受控能力：门禁 -> 只读提议 -> 真实中断 -> 执行/跳过 -> 收尾 -> 汇合
    graph.add_conditional_edges(
        CAPABILITY_GUARD_NODE,
        route_after_guard,
        ["capability_propose", "capability_done"],
    )
    graph.add_conditional_edges(
        "capability_propose",
        route_after_propose,
        ["capability_await", "capability_done"],
    )
    graph.add_conditional_edges(
        "capability_await",
        route_after_decision,
        ["capability_execute", "capability_skip"],
    )
    graph.add_edge("capability_execute", "capability_done")
    graph.add_edge("capability_skip", "capability_done")
    graph.add_conditional_edges(
        "capability_done",
        select_capabilities,
        ["memory_retrieval", "rag_retrieval", MERGE_NODE],
    )
    graph.add_edge("memory_retrieval", MERGE_NODE)
    graph.add_edge("rag_retrieval", MERGE_NODE)
    graph.add_edge(MERGE_NODE, "draft_response")
    graph.add_edge("draft_response", "output_safety")
    graph.add_edge("output_safety", END)

    return graph.compile(checkpointer=checkpointer)


def get_graph():
    """进程内单例（复用同一个 Checkpointer 与编译结果）。"""
    global _graph
    if _graph is None:
        with _lock:
            if _graph is None:
                _graph = build_main_graph(get_checkpointer())
    return _graph


def reset_graph() -> None:
    """测试用：清空编译结果（Checkpointer 变化后需重新编译）。"""
    global _graph
    with _lock:
        _graph = None


def build_initial_state(
    *,
    user_id: int,
    conversation_id: int,
    message_id: int | None,
    assistant_message_id: int | None,
    execution_id: int,
    execution_public_id: str,
    thread_id: str,
    trace_id: str,
    request_id: str,
    user_message: str,
    restricted: bool,
    requested_capabilities: list[str] | None = None,
    capability_params: dict | None = None,
) -> AgentState:
    """构造初始 State：身份与执行上下文全部由服务端注入（§15.3.1）。

    受控能力请求同样由服务端写入（来自受校验的请求体），模型输出不参与选择。
    """
    settings = get_settings()
    return AgentState(
        user_id=user_id,
        conversation_id=conversation_id,
        message_id=message_id,
        assistant_message_id=assistant_message_id,
        execution_id=execution_id,
        execution_public_id=execution_public_id,
        thread_id=thread_id,
        trace_id=trace_id,
        request_id=request_id,
        locale="zh-CN",
        timezone=settings.care_default_timezone,
        user_message=user_message,
        restricted=restricted,
        requested_capabilities=list(requested_capabilities or []),
        capability_params=dict(capability_params or {}),
        warnings=[],
        node_traces=[],
        status="running",
    )


def run_turn(state: AgentState, *, thread_id: str) -> AgentState:
    """执行一次主图，返回合并后的最终 State。"""
    config = {
        "configurable": {"thread_id": thread_id},
        "recursion_limit": RECURSION_LIMIT,
    }
    return get_graph().invoke(state, config=config)  # type: ignore[return-value]


def graph_has_thread(thread_id: str) -> bool:
    """检查线程是否仍可恢复（Checkpoint 未过期）；不可恢复时不得执行任何动作。"""
    if not thread_id:
        return False
    try:
        snapshot = get_graph().get_state({"configurable": {"thread_id": thread_id}})
    except Exception:  # noqa: BLE001 - Checkpointer 不可用时按不可恢复处理（fail-closed）
        log.warning("agent.checkpoint.unavailable", thread_id=thread_id)
        return False
    return bool(snapshot and snapshot.created_at is not None)


def resume_turn(*, thread_id: str, decision: str) -> AgentState:
    """从待确认中断处恢复执行（仅供 HITL 服务调用，调用前必须已完成重新鉴权）。"""
    from langgraph.types import Command

    from mindcare.agent_runtime.hitl import HitlStateUnavailable

    if not graph_has_thread(thread_id):
        raise HitlStateUnavailable("执行上下文已过期，请重新发起")
    config = {
        "configurable": {"thread_id": thread_id},
        "recursion_limit": RECURSION_LIMIT,
    }
    try:
        return get_graph().invoke(Command(resume=decision), config=config)  # type: ignore[return-value]
    except HitlStateUnavailable:
        raise
    except Exception as exc:  # noqa: BLE001 - 恢复失败不产生副作用，转为可读错误
        log.error(
            "agent.resume.failed",
            thread_id=thread_id,
            error_type=type(exc).__name__,
        )
        # 业务动作可能已成功、后续生成失败：以 Checkpoint 中的事实为准，避免误报未执行
        try:
            values = dict(get_graph().get_state(config).values or {})
        except Exception:  # noqa: BLE001 - Checkpoint 不可读时按不可恢复处理
            values = {}
        outcome = (values.get("capability_result") or {}).get("outcome")
        if outcome in {"succeeded", "failed", "rejected"}:
            return values  # type: ignore[return-value]
        raise HitlStateUnavailable("执行上下文已失效，请重新发起") from exc

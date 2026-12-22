"""主图装配与单次执行入口（V2.3 §15.2.1 / §15.12.1）。

图结构（与文档节点清单对应）：
  START -> input_safety -> (受限) safety_response -> END
                        -> (允许) assemble_context -> plan_intent
       -> {memory_retrieval | rag_retrieval}（并行分支，按需）
       -> merge_results -> draft_response -> output_safety -> END

说明：
  - 能力 fan-out 使用条件边返回节点名列表（静态白名单），零分支时直接汇合；
  - Worker 负责流式推送与业务事实落库（`persist_and_emit` 在流式边界实现），
    节点不直接写消息/事件，避免与执行器双写；
  - Checkpoint 只用于图状态恢复，不作为业务事实权威源。
"""

from __future__ import annotations

import threading

from langgraph.graph import END, START, StateGraph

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
    MERGE_NODE,
    route_after_input_safety,
    select_capabilities,
)
from mindcare.agent_runtime.state import AgentState
from mindcare.core.config import get_settings
from mindcare.core.logging import get_logger

log = get_logger("agent_runtime.graph")

GRAPH_NAME = "mindcare_chat"
# 编排方式变更（线性 -> LangGraph 主图）后版本号递增，便于执行记录追溯
GRAPH_VERSION = "v2"
# 单次执行的节点跳数上限：防止路由异常导致无限循环
RECURSION_LIMIT = 25

_lock = threading.Lock()
_graph = None


def build_main_graph(checkpointer=None):
    """装配主图；`checkpointer=None` 时表示不带持久化（仅用于单元测试）。"""
    graph = StateGraph(AgentState)

    graph.add_node("input_safety", input_safety)
    graph.add_node("safety_response", safety_response)
    graph.add_node("assemble_context", assemble_context)
    graph.add_node("plan_intent", plan_intent)
    graph.add_node("memory_retrieval", memory_retrieval)
    graph.add_node("rag_retrieval", rag_retrieval)
    graph.add_node(MERGE_NODE, merge_results)
    graph.add_node("draft_response", draft_response)
    graph.add_node("output_safety", output_safety)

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
    trace_id: str,
    request_id: str,
    user_message: str,
    restricted: bool,
) -> AgentState:
    """构造初始 State：身份与执行上下文全部由服务端注入（§15.3.1）。"""
    settings = get_settings()
    return AgentState(
        user_id=user_id,
        conversation_id=conversation_id,
        message_id=message_id,
        assistant_message_id=assistant_message_id,
        execution_id=execution_id,
        execution_public_id=execution_public_id,
        trace_id=trace_id,
        request_id=request_id,
        locale="zh-CN",
        timezone=settings.care_default_timezone,
        user_message=user_message,
        restricted=restricted,
        warnings=[],
        status="running",
    )


def run_turn(state: AgentState, *, thread_id: str) -> AgentState:
    """执行一次主图，返回合并后的最终 State。"""
    config = {
        "configurable": {"thread_id": thread_id},
        "recursion_limit": RECURSION_LIMIT,
    }
    return get_graph().invoke(state, config=config)  # type: ignore[return-value]

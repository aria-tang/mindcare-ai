"""主图条件边（V2.3 §15.5.1）。

硬性约束：
  - 路由结果只允许静态白名单内的节点名，不接受模型或客户端返回的任意名称；
  - 未知能力在计划节点被丢弃并记录告警，条件边只消费已过滤的 `selected_capabilities`；
  - 零分支时直接进入汇合节点，不产生空并行组；
  - Input Safety 决策未知或异常时走向受限分支（fail-closed）。
"""

from __future__ import annotations

from typing import Literal

from mindcare.agent_runtime.state import AgentState

# 静态能力白名单：能力名 -> 节点名（新增能力必须同时改这里与主图装配）
CAPABILITY_NODES: dict[str, str] = {
    "memory": "memory_retrieval",
    "rag": "rag_retrieval",
}

MERGE_NODE = "merge_results"


def route_after_input_safety(state: AgentState) -> Literal["safety_response", "assemble_context"]:
    """Input Safety 命中限制时进入静态危机支持分支，其余进入常规流程。"""
    return "safety_response" if state.get("restricted") else "assemble_context"


def select_capabilities(state: AgentState) -> list[str]:
    """把已过滤的能力映射为并行分支节点名；无分支时直接汇合。"""
    selected = state.get("selected_capabilities") or []
    nodes = [CAPABILITY_NODES[name] for name in selected if name in CAPABILITY_NODES]
    return nodes or [MERGE_NODE]

"""Agent Runtime：LangGraph 主图与 Checkpointer（V2.3 第十五部分）。

分层约定：
  - `state`：图内 State 协议（服务端注入 ID + 各节点自有输出）；
  - `routing`：条件边，只允许静态白名单内的节点名；
  - `nodes`：节点实现，复用领域 Service 与 Model Gateway，不直接写业务事实表；
  - `graph`：主图装配与单次执行入口；
  - `checkpointer`：Redis Checkpointer（默认）与开发期内存降级。

业务事实（消息、执行状态、事件）始终写 MySQL；Checkpoint 只用于图状态恢复，
丢失后不影响已落库的业务事实（§15.7.1）。
"""

from mindcare.agent_runtime.checkpointer import get_checkpointer, new_thread_id
from mindcare.agent_runtime.graph import build_initial_state, get_graph, run_turn

__all__ = [
    "build_initial_state",
    "get_checkpointer",
    "get_graph",
    "new_thread_id",
    "run_turn",
]

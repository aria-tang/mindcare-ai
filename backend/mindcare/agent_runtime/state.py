"""主图 State 协议（V2.3 §15.3）。

约束：
  - 只保存当前执行必需的最小数据：服务端注入的 ID、路由计划、检索结果摘要与最终文本；
  - 不存放 Access/Refresh Token、Cookie、API Key、完整 Prompt、原始文件内容；
  - `user_id`/`conversation_id`/`message_id`/`execution_id` 由服务端注入，
    节点不得用模型输出覆盖；
  - 并行节点各写自己的 key（`memory_result` / `rag_result`），汇合节点只读；
  - `warnings` 由 reducer 追加并限长，避免 Checkpoint 随重试无限增长。
"""

from __future__ import annotations

from typing import Annotated, Literal, NotRequired, TypedDict

# 单次执行最多保留的告警条数（超出丢弃最早的），防止 Checkpoint 膨胀
MAX_WARNINGS = 20


def merge_warnings(left: list[dict], right: list[dict]) -> list[dict]:
    """并行分支合并告警：追加后截断到上限（确定性、可重复测试）。"""
    merged = [*(left or []), *(right or [])]
    return merged[-MAX_WARNINGS:]


class AgentState(TypedDict):
    # ---- 服务端注入的身份与执行上下文（不可被模型/客户端覆盖）
    user_id: int
    conversation_id: int
    message_id: int | None
    assistant_message_id: int | None
    execution_id: int
    execution_public_id: str
    trace_id: str
    request_id: str
    locale: str
    timezone: str

    # ---- 用户输入（仅当前回合，最小化保留）
    user_message: str
    restricted: NotRequired[bool]

    # ---- 上下文与计划
    context_bundle: NotRequired[dict]
    intent_plan: NotRequired[dict]
    selected_capabilities: NotRequired[list[str]]
    needs_clarification: NotRequired[bool]

    # ---- 专业能力输出（并行节点各自独占的 key）
    memory_result: NotRequired[dict]
    rag_result: NotRequired[dict]

    # ---- 汇总、生成与安全
    merged_context: NotRequired[dict]
    response_draft: NotRequired[dict]
    safe_response: NotRequired[dict]
    safety_decision: NotRequired[str]

    # ---- 运行元数据
    warnings: Annotated[list[dict], merge_warnings]
    status: Literal["running", "waiting_user", "succeeded", "failed", "cancelled"]

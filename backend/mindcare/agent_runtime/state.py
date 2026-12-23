"""主图 State 协议（V2.3 §15.3，阶段 5 收敛为最小必要字段）。

约束：
  - 只保存当前执行必需的最小数据：服务端注入的 ID、路由计划、检索结果摘要与最终文本；
  - 不存放 Access/Refresh Token、Cookie、API Key、完整 Prompt、原始文件内容；
  - `user_id`/`conversation_id`/`message_id`/`execution_id` 由服务端注入，
    节点不得用模型输出覆盖；
  - 并行节点各写自己的 key（`memory_result` / `rag_result`），汇合节点只读；
  - `warnings` / `node_traces` 由 reducer 追加并限长，避免 Checkpoint 随重试无限增长；
  - 受控能力（Growth/Practice）只把「动作类型 + 公开 ID + 短参数」写进 State，
    待确认动作的权威状态在 MySQL `agent_pending_actions`，Checkpoint 只做恢复；
  - 新增字段必须同步 `ALLOWED_STATE_KEYS`，由测试锁定，防止凭据/原文被顺手写进快照。
"""

from __future__ import annotations

from typing import Annotated, Literal, NotRequired, TypedDict

# 单次执行最多保留的告警条数（超出丢弃最早的），防止 Checkpoint 膨胀
MAX_WARNINGS = 20
# 单次执行最多保留的节点追踪条数（节点数有限，超限说明路由异常）
MAX_TRACES = 40


def merge_warnings(left: list[dict], right: list[dict]) -> list[dict]:
    """并行分支合并告警：追加后截断到上限（确定性、可重复测试）。"""
    merged = [*(left or []), *(right or [])]
    return merged[-MAX_WARNINGS:]


def merge_traces(left: list[dict], right: list[dict]) -> list[dict]:
    """合并节点追踪：追加后截断到上限，保持可回放顺序。"""
    merged = [*(left or []), *(right or [])]
    return merged[-MAX_TRACES:]


class AgentState(TypedDict):
    # ---- 服务端注入的身份与执行上下文（不可被模型/客户端覆盖）
    user_id: int
    conversation_id: int
    message_id: int | None
    assistant_message_id: int | None
    execution_id: int
    execution_public_id: str
    # 执行线程标识（服务端生成，与 Checkpoint 一一对应，HITL 恢复用）
    thread_id: str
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

    # ---- 受控专业能力（阶段 5）：白名单能力名 + 已校验参数
    requested_capabilities: NotRequired[list[str]]
    capability_params: NotRequired[dict]
    capability_result: NotRequired[dict]
    # 待用户确认的动作（最小描述：动作类型、公开 ID、短参数；无凭据与原文）
    pending_action: NotRequired[dict]
    hitl_decision: NotRequired[str]

    # ---- 汇总、生成与安全
    merged_context: NotRequired[dict]
    response_draft: NotRequired[dict]
    safe_response: NotRequired[dict]
    safety_decision: NotRequired[str]

    # ---- 运行元数据
    warnings: Annotated[list[dict], merge_warnings]
    node_traces: Annotated[list[dict], merge_traces]
    status: Literal["running", "waiting_user", "succeeded", "failed", "cancelled"]


# State 允许出现的全部 key；测试断言其与 `AgentState` 注解完全一致。
# 任何新增字段都必须在此登记，避免把凭据 / 完整 Prompt / 敏感原文写入 Checkpoint。
ALLOWED_STATE_KEYS: frozenset[str] = frozenset(AgentState.__annotations__)

# 明确禁止出现在 State 与 Checkpoint 中的字段名（命中即视为违规）
FORBIDDEN_STATE_KEYS: frozenset[str] = frozenset(
    {
        "access_token",
        "refresh_token",
        "authorization",
        "cookie",
        "api_key",
        "api_key_value",
        "secret",
        "password",
        "system_prompt",
        "full_prompt",
        "prompt_text_full",
        "raw_file_content",
    }
)

"""会话与执行域枚举。"""

from __future__ import annotations

from enum import StrEnum


class ConversationStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"
    DELETED = "deleted"


class MessageRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"
    SYSTEM = "system"


class MessageStatus(StrEnum):
    STREAMING = "streaming"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ExecutionStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ExecutionEventType(StrEnum):
    """SSE 允许事件（V2.3 §17.7）。内部 Chain-of-Thought 等严禁出现在此。"""

    MESSAGE_START = "message_start"
    CONTENT_DELTA = "content_delta"
    CITATION = "citation"
    SAFETY_NOTICE = "safety_notice"
    MESSAGE_COMPLETE = "message_complete"
    EXECUTION_STATUS = "execution_status"
    ERROR = "error"
    HEARTBEAT = "heartbeat"
    # 阶段 5：受控能力等待用户确认 / 动作已裁定（不含凭据与原文）
    ACTION_REQUIRED = "action_required"
    ACTION_RESOLVED = "action_resolved"


class PendingActionStatus(StrEnum):
    """HITL 待确认动作状态机（阶段 5）。"""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"
    EXECUTED = "executed"
    FAILED = "failed"


# 已裁定状态：重复提交直接返回既有结果（幂等），不再执行业务动作
DECIDED_ACTION_STATUSES = frozenset(
    {
        PendingActionStatus.REJECTED,
        PendingActionStatus.EXPIRED,
        PendingActionStatus.EXECUTED,
        PendingActionStatus.FAILED,
    }
)

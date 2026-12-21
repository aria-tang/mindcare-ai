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

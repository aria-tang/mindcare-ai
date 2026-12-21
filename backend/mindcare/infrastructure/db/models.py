"""模型注册入口。

Alembic autogenerate 依赖此模块导入全部 ORM 模型。
"""

from __future__ import annotations

from mindcare.ai.infrastructure.models import ModelCallLog
from mindcare.modules.consent.infrastructure.models import ConsentRecord
from mindcare.modules.conversation.infrastructure.models import (
    AgentExecution,
    AgentExecutionEvent,
    Conversation,
    Message,
    MessageAttachment,
    MessageSource,
)
from mindcare.modules.files.infrastructure.models import FileAccessLog, FileObject
from mindcare.modules.identity.infrastructure.models import (
    AdminRefreshToken,
    AdminUser,
    AuthSession,
    RefreshToken,
    User,
    UserIdentity,
)
from mindcare.modules.platform.idempotency import IdempotencyKey
from mindcare.modules.safety.infrastructure.models import SafetyAssessment

__all__ = [
    "AdminRefreshToken",
    "AdminUser",
    "AgentExecution",
    "AgentExecutionEvent",
    "AuthSession",
    "ConsentRecord",
    "Conversation",
    "FileAccessLog",
    "FileObject",
    "IdempotencyKey",
    "Message",
    "MessageAttachment",
    "MessageSource",
    "ModelCallLog",
    "RefreshToken",
    "SafetyAssessment",
    "User",
    "UserIdentity",
]

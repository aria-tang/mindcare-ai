"""模型注册入口。

Alembic autogenerate 依赖此模块导入全部 ORM 模型。
"""

from __future__ import annotations

from mindcare.ai.infrastructure.models import ModelCallLog
from mindcare.modules.admin.infrastructure.models import (
    AdminAuditLog,
    AdminConfigVersion,
    AdminConfirmation,
)
from mindcare.modules.care.infrastructure.models import (
    CareFeedback,
    CareInteraction,
    CarePlan,
    CarePreference,
    CareTask,
)
from mindcare.modules.consent.infrastructure.models import ConsentRecord
from mindcare.modules.conversation.infrastructure.models import (
    AgentExecution,
    AgentExecutionEvent,
    Conversation,
    Message,
    MessageAttachment,
    MessageSource,
    PendingAction,
)
from mindcare.modules.emotion.infrastructure.models import (
    EmotionRecord,
    EmotionRecordEvent,
)
from mindcare.modules.files.infrastructure.models import FileAccessLog, FileObject
from mindcare.modules.growth.infrastructure.models import (
    GrowthGoal,
    GrowthGoalAction,
    GrowthGoalEvent,
)
from mindcare.modules.identity.infrastructure.models import (
    AdminRefreshToken,
    AdminUser,
    AuthSession,
    RefreshToken,
    User,
    UserIdentity,
)
from mindcare.modules.knowledge.infrastructure.models import (
    KnowledgeBase,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeDocumentReview,
    KnowledgeDocumentVersion,
    KnowledgeIngestionJob,
    RetrievalEvaluation,
    RetrievalRun,
    RetrievalRunItem,
)
from mindcare.modules.memory.infrastructure.models import (
    Memory,
    MemoryAccessLog,
    MemoryEvent,
    MemorySetting,
    MemorySource,
    MemorySummary,
    MemorySummarySource,
    MemoryVersion,
)
from mindcare.modules.notification.infrastructure.models import (
    Notification,
    NotificationPreference,
)
from mindcare.modules.platform.idempotency import IdempotencyKey
from mindcare.modules.platform.outbox import OutboxEvent
from mindcare.modules.practice.infrastructure.models import (
    PracticeFeedback,
    PracticeSession,
    PracticeSessionEvent,
)
from mindcare.modules.safety.infrastructure.models import SafetyAssessment
from mindcare.modules.tools.infrastructure.models import (
    RecommendationFeedback,
    Tool,
    ToolApproval,
    ToolCategory,
    ToolExecution,
    ToolRecommendation,
    ToolRegistry,
    ToolReview,
    ToolVersion,
)

__all__ = [
    "AdminAuditLog",
    "AdminConfigVersion",
    "AdminConfirmation",
    "AdminRefreshToken",
    "AdminUser",
    "AgentExecution",
    "AgentExecutionEvent",
    "AuthSession",
    "CareFeedback",
    "CareInteraction",
    "CarePlan",
    "CarePreference",
    "CareTask",
    "ConsentRecord",
    "Conversation",
    "EmotionRecord",
    "EmotionRecordEvent",
    "FileAccessLog",
    "FileObject",
    "GrowthGoal",
    "GrowthGoalAction",
    "GrowthGoalEvent",
    "IdempotencyKey",
    "KnowledgeBase",
    "KnowledgeChunk",
    "KnowledgeDocument",
    "KnowledgeDocumentReview",
    "KnowledgeDocumentVersion",
    "KnowledgeIngestionJob",
    "Memory",
    "MemoryAccessLog",
    "MemoryEvent",
    "MemorySetting",
    "MemorySource",
    "MemorySummary",
    "MemorySummarySource",
    "MemoryVersion",
    "Message",
    "MessageAttachment",
    "MessageSource",
    "ModelCallLog",
    "Notification",
    "NotificationPreference",
    "OutboxEvent",
    "PracticeFeedback",
    "PracticeSession",
    "PracticeSessionEvent",
    "PendingAction",
    "RefreshToken",
    "RecommendationFeedback",
    "RetrievalEvaluation",
    "RetrievalRun",
    "RetrievalRunItem",
    "SafetyAssessment",
    "Tool",
    "ToolApproval",
    "ToolCategory",
    "ToolExecution",
    "ToolRecommendation",
    "ToolRegistry",
    "ToolReview",
    "ToolVersion",
    "User",
    "UserIdentity",
]

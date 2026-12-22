"""工具库与推荐域枚举（V2.3 §4.6 / §5.12 / §15.8 / 阶段 8）。

状态机：
  tool    : draft -> reviewing -> published -> disabled
  version : draft -> pending -> approved / rejected
  recommendation: recommended -> accepted / ignored / deferred / rejected
                               -> expired / withdrawn
  execution: requested -> pending_approval -> approved -> succeeded / failed / timeout
                        -> denied（越权/风险拒绝）
所有迁移由领域服务控制，API 与 LLM 均不得任意改状态或降低风险等级。
"""

from __future__ import annotations

from enum import StrEnum


class ToolCategoryStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


class ToolStatus(StrEnum):
    DRAFT = "draft"
    REVIEWING = "reviewing"
    PUBLISHED = "published"
    DISABLED = "disabled"


class ToolReviewStatus(StrEnum):
    """版本审核状态：只有 approved 且已发布的版本可用于推荐。"""

    DRAFT = "draft"
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class ToolRiskLevel(StrEnum):
    """工具内容风险等级（面向用户展示，不等同临床风险）。"""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class ToolDifficulty(StrEnum):
    EASY = "easy"
    MODERATE = "moderate"
    ADVANCED = "advanced"


class RecommendationSurface(StrEnum):
    HOME = "home"
    EXPLORE = "explore"


class RecommendationSource(StrEnum):
    CONVERSATION = "conversation"
    EXPLORE = "explore"
    GROWTH_REVIEW = "growth_review"
    PROACTIVE_CARE = "proactive_care"
    HOME = "home"


class RecommendationStatus(StrEnum):
    RECOMMENDED = "recommended"
    ACCEPTED = "accepted"
    IGNORED = "ignored"
    DEFERRED = "deferred"
    REJECTED = "rejected"
    EXPIRED = "expired"
    WITHDRAWN = "withdrawn"


class RecommendationAction(StrEnum):
    """用户反馈动作（§12.3.5 接受/忽略/稍后/拒绝）。"""

    ACCEPT = "accept"
    IGNORE = "ignore"
    DEFER = "defer"
    REJECT = "reject"


class ToolExecutionRiskLevel(StrEnum):
    """内部工具治理分级（§15.8.2），不代表临床风险分类。"""

    T0 = "T0"
    T1 = "T1"
    T2 = "T2"
    T3 = "T3"
    T4 = "T4"


class ToolExecutionStatus(StrEnum):
    REQUESTED = "requested"
    PENDING_APPROVAL = "pending_approval"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMEOUT = "timeout"
    DENIED = "denied"


class ToolApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    EXPIRED = "expired"


ACTION_TO_STATUS: dict[RecommendationAction, RecommendationStatus] = {
    RecommendationAction.ACCEPT: RecommendationStatus.ACCEPTED,
    RecommendationAction.IGNORE: RecommendationStatus.IGNORED,
    RecommendationAction.DEFER: RecommendationStatus.DEFERRED,
    RecommendationAction.REJECT: RecommendationStatus.REJECTED,
}

TERMINAL_RECOMMENDATION_STATUSES = (
    RecommendationStatus.REJECTED,
    RecommendationStatus.EXPIRED,
    RecommendationStatus.WITHDRAWN,
)

# 只有已发布工具、且发布版本通过专业审核，才允许进入推荐。
RECOMMENDABLE_TOOL_STATUSES = (ToolStatus.PUBLISHED,)
RECOMMENDABLE_VERSION_STATUSES = (ToolReviewStatus.APPROVED,)

# T3 外部副作用、T4 受限动作一律走审批或直接拒绝（§15.8.2）。
APPROVAL_REQUIRED_RISK_LEVELS = (
    ToolExecutionRiskLevel.T2,
    ToolExecutionRiskLevel.T3,
)
DENIED_RISK_LEVELS = (ToolExecutionRiskLevel.T4,)

_RISK_ORDER = {
    ToolExecutionRiskLevel.T0: 0,
    ToolExecutionRiskLevel.T1: 1,
    ToolExecutionRiskLevel.T2: 2,
    ToolExecutionRiskLevel.T3: 3,
    ToolExecutionRiskLevel.T4: 4,
}


def risk_rank(level: ToolExecutionRiskLevel) -> int:
    return _RISK_ORDER[level]


def requires_approval(level: ToolExecutionRiskLevel) -> bool:
    return level in APPROVAL_REQUIRED_RISK_LEVELS


def is_denied_by_default(level: ToolExecutionRiskLevel) -> bool:
    return level in DENIED_RISK_LEVELS

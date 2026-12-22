"""Tool Library / Recommendation / Execution ORM 模型（V2.3 §4.6 / §5.12 / §15.8）。

存储职责：
  - `tool_categories / tools / tool_versions / tool_reviews`：分层工具库与版本审核；
  - `tool_recommendations / recommendation_feedback`：情境推荐、用户反馈与抑制依据；
  - `tool_registry / tool_executions / tool_approvals`：工具白名单、执行追踪与审批。

约束：
  - 推荐只引用「已发布工具 + 已通过审核的发布版本」，并记录版本、理由码与策略版本；
  - 用户拒绝会落 `recommendation_feedback`，抑制期内的候选由应用层排除（不反复施压）；
  - 工具风险等级由服务端维护，前端与 LLM 不得降低（§12.3.5 / §15.8.2）。
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.mysql import BIGINT, CHAR, DATETIME, TEXT
from sqlalchemy.orm import Mapped, mapped_column

from mindcare.infrastructure.db.base import Base, IdMixin, TimestampMixin
from mindcare.modules.tools.domain.enums import (
    RecommendationAction,
    RecommendationSource,
    RecommendationStatus,
    RecommendationSurface,
    ToolApprovalStatus,
    ToolCategoryStatus,
    ToolDifficulty,
    ToolExecutionRiskLevel,
    ToolExecutionStatus,
    ToolReviewStatus,
    ToolRiskLevel,
    ToolStatus,
)


def _enum(py_enum: type, name: str) -> Enum:
    return Enum(
        py_enum,
        name=name,
        native_enum=True,
        values_callable=lambda e: [member.value for member in e],
    )


class ToolCategory(IdMixin, TimestampMixin, Base):
    """工具分类：面向用户的浏览维度（如「情绪调节」「睡眠」）。"""

    __tablename__ = "tool_categories"
    __table_args__ = (
        UniqueConstraint("code", name="uq_tool_categories_code"),
        Index("ix_tool_categories_status", "status"),
    )

    code: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[ToolCategoryStatus] = mapped_column(
        _enum(ToolCategoryStatus, "tool_category_status"),
        nullable=False,
        default=ToolCategoryStatus.ACTIVE,
    )


class Tool(IdMixin, TimestampMixin, Base):
    """工具元数据：适用条件 / 禁忌 / 风险等级 / 审核发布状态。"""

    __tablename__ = "tools"
    __table_args__ = (
        UniqueConstraint("code", name="uq_tools_code"),
        Index("ix_tools_category_status", "category_id", "status"),
        Index("ix_tools_status_risk", "status", "risk_level"),
    )

    category_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("tool_categories.id", ondelete="RESTRICT"),
        nullable=False,
    )
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    summary: Mapped[str | None] = mapped_column(String(500), nullable=True)
    description: Mapped[str | None] = mapped_column(TEXT, nullable=True)
    goal: Mapped[str | None] = mapped_column(String(300), nullable=True)
    risk_level: Mapped[ToolRiskLevel] = mapped_column(
        _enum(ToolRiskLevel, "tool_risk_level"),
        nullable=False,
        default=ToolRiskLevel.LOW,
    )
    evidence_level: Mapped[str | None] = mapped_column(String(30), nullable=True)
    difficulty: Mapped[ToolDifficulty | None] = mapped_column(
        _enum(ToolDifficulty, "tool_difficulty"), nullable=True
    )
    applicable_conditions: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    contraindications: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    estimated_duration_minutes: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    tags: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    status: Mapped[ToolStatus] = mapped_column(
        _enum(ToolStatus, "tool_status"), nullable=False, default=ToolStatus.DRAFT
    )
    # 指向 tool_versions.id；为避免循环外键，这里只保留 BIGINT 引用（应用层校验）。
    current_version_id: Mapped[int | None] = mapped_column(BIGINT(unsigned=True), nullable=True)
    created_by_admin_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("admin_users.id", ondelete="SET NULL"),
        nullable=True,
    )


class ToolVersion(IdMixin, TimestampMixin, Base):
    """工具版本：步骤内容、安全说明与审核状态。"""

    __tablename__ = "tool_versions"
    __table_args__ = (
        UniqueConstraint("tool_id", "version", name="uq_tool_versions_tool_version"),
        Index("ix_tool_versions_tool", "tool_id"),
        Index("ix_tool_versions_review_status", "review_status"),
    )

    tool_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("tools.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    content: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    prompt_template: Mapped[str | None] = mapped_column(TEXT, nullable=True)
    safety_notes: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    evidence_sources: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    review_status: Mapped[ToolReviewStatus] = mapped_column(
        _enum(ToolReviewStatus, "tool_review_status"),
        nullable=False,
        default=ToolReviewStatus.DRAFT,
    )
    reviewer_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("admin_users.id", ondelete="SET NULL"),
        nullable=True,
    )
    published_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)


class ToolReview(IdMixin, TimestampMixin, Base):
    """审核记录：追加式保留每次审核结论，不覆盖历史。"""

    __tablename__ = "tool_reviews"
    __table_args__ = (
        Index("ix_tool_reviews_version", "tool_version_id"),
        Index("ix_tool_reviews_reviewer", "reviewer_id", "reviewed_at"),
    )

    tool_version_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("tool_versions.id", ondelete="CASCADE"),
        nullable=False,
    )
    reviewer_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("admin_users.id", ondelete="SET NULL"),
        nullable=True,
    )
    decision: Mapped[ToolReviewStatus] = mapped_column(
        _enum(ToolReviewStatus, "tool_review_decision"), nullable=False
    )
    comment: Mapped[str | None] = mapped_column(String(500), nullable=True)
    reviewed_at: Mapped[datetime] = mapped_column(DATETIME(fsp=3), nullable=False)


class ToolRecommendation(IdMixin, TimestampMixin, Base):
    """推荐记录：工具版本、理由码、策略版本与排序快照。"""

    __tablename__ = "tool_recommendations"
    __table_args__ = (
        Index("ix_tool_recommendations_user_created", "user_id", "created_at"),
        Index("ix_tool_recommendations_user_status", "user_id", "status"),
        Index("ix_tool_recommendations_tool", "tool_id"),
    )

    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    tool_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("tools.id", ondelete="CASCADE"), nullable=False
    )
    tool_version_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("tool_versions.id", ondelete="CASCADE"),
        nullable=False,
    )
    tool_version: Mapped[str] = mapped_column(String(32), nullable=False)
    conversation_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("conversations.id", ondelete="SET NULL"),
        nullable=True,
    )
    # 成长目标表在阶段 9 落地，这里先保留可空引用。
    goal_id: Mapped[int | None] = mapped_column(BIGINT(unsigned=True), nullable=True)
    surface: Mapped[RecommendationSurface] = mapped_column(
        _enum(RecommendationSurface, "recommendation_surface"), nullable=False
    )
    source_type: Mapped[RecommendationSource] = mapped_column(
        _enum(RecommendationSource, "recommendation_source"), nullable=False
    )
    reason_codes: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    reason_text: Mapped[str | None] = mapped_column(String(500), nullable=True)
    strategy_version: Mapped[str] = mapped_column(String(32), nullable=False)
    rank_score: Mapped[Decimal | None] = mapped_column(Numeric(6, 4), nullable=True)
    context_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    risk_check: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    status: Mapped[RecommendationStatus] = mapped_column(
        _enum(RecommendationStatus, "recommendation_status"),
        nullable=False,
        default=RecommendationStatus.RECOMMENDED,
    )
    accepted_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    acted_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)


class RecommendationFeedback(IdMixin, TimestampMixin, Base):
    """用户反馈：接受/忽略/稍后/拒绝及原因，用于抑制与效果评估。"""

    __tablename__ = "recommendation_feedback"
    __table_args__ = (
        Index("ix_recommendation_feedback_recommendation", "recommendation_id"),
        Index("ix_recommendation_feedback_user_created", "user_id", "created_at"),
    )

    recommendation_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("tool_recommendations.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    action: Mapped[RecommendationAction] = mapped_column(
        _enum(RecommendationAction, "recommendation_feedback_action"), nullable=False
    )
    reason_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    free_text: Mapped[str | None] = mapped_column(String(500), nullable=True)


class ToolRegistry(IdMixin, TimestampMixin, Base):
    """工具白名单：生产环境禁止执行未注册工具或任意 SQL/Shell/URL。"""

    __tablename__ = "tool_registry"
    __table_args__ = (
        UniqueConstraint("tool_name", name="uq_tool_registry_tool_name"),
        Index("ix_tool_registry_enabled_risk", "enabled", "risk_level"),
    )

    tool_name: Mapped[str] = mapped_column(String(80), nullable=False)
    tool_version: Mapped[str] = mapped_column(String(32), nullable=False)
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)
    input_schema: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    output_schema: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    risk_level: Mapped[ToolExecutionRiskLevel] = mapped_column(
        _enum(ToolExecutionRiskLevel, "tool_execution_risk_level"), nullable=False
    )
    required_permissions: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    required_consent_scopes: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    requires_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    idempotency_policy: Mapped[str] = mapped_column(String(40), nullable=False, default="required")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class ToolExecution(IdMixin, TimestampMixin, Base):
    """工具执行记录：请求、门禁结果、耗时与错误码（不存敏感原文）。"""

    __tablename__ = "tool_executions"
    __table_args__ = (
        Index("ix_tool_executions_user_created", "user_id", "created_at"),
        Index("ix_tool_executions_tool_status", "tool_name", "status"),
        Index("ix_tool_executions_idempotency", "tool_name", "idempotency_key"),
    )

    user_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    conversation_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("conversations.id", ondelete="SET NULL"),
        nullable=True,
    )
    registry_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("tool_registry.id", ondelete="RESTRICT"),
        nullable=False,
    )
    tool_name: Mapped[str] = mapped_column(String(80), nullable=False)
    tool_version: Mapped[str] = mapped_column(String(32), nullable=False)
    risk_level: Mapped[ToolExecutionRiskLevel] = mapped_column(
        _enum(ToolExecutionRiskLevel, "tool_execution_record_risk"), nullable=False
    )
    status: Mapped[ToolExecutionStatus] = mapped_column(
        _enum(ToolExecutionStatus, "tool_execution_status"), nullable=False
    )
    approval_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    input_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    output_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    trace_id: Mapped[str | None] = mapped_column(CHAR(32), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)


class ToolApproval(IdMixin, TimestampMixin, Base):
    """高影响工具的人工审批记录（HITL）。"""

    __tablename__ = "tool_approvals"
    __table_args__ = (
        Index("ix_tool_approvals_execution", "tool_execution_id"),
        Index("ix_tool_approvals_status_requested", "status", "requested_at"),
    )

    tool_execution_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("tool_executions.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[ToolApprovalStatus] = mapped_column(
        _enum(ToolApprovalStatus, "tool_approval_status"),
        nullable=False,
        default=ToolApprovalStatus.PENDING,
    )
    decided_by: Mapped[str | None] = mapped_column(String(20), nullable=True)
    note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    requested_at: Mapped[datetime] = mapped_column(DATETIME(fsp=3), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)

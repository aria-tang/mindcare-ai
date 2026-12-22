"""情境化推荐与反馈应用服务（V2.3 §4.6 / §12.3.5 / 阶段 8 验收）。

链路：
  候选（已发布工具 + 已审核发布版本）-> 禁忌与 Safety 过滤 -> 情境打分
  -> 理由码与策略版本 -> 落 `tool_recommendations` -> 用户反馈 -> 抑制与评估。

不施压保证：
  - 用户拒绝后，同一工具在抑制期内不再出现在候选集中；
  - 拒绝只记录事实与原因，不自动重复推送或升级话术。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from mindcare.core.config import get_settings
from mindcare.core.logging import get_logger
from mindcare.modules.consent.application import service as consent_service
from mindcare.modules.consent.domain.enums import ConsentType
from mindcare.modules.identity.infrastructure.models import User
from mindcare.modules.identity.infrastructure.repository import ForbiddenError, NotFoundError
from mindcare.modules.tools.domain import policy
from mindcare.modules.tools.domain.enums import (
    ACTION_TO_STATUS,
    RECOMMENDABLE_TOOL_STATUSES,
    RECOMMENDABLE_VERSION_STATUSES,
    RecommendationAction,
    RecommendationSource,
    RecommendationStatus,
    RecommendationSurface,
)
from mindcare.modules.tools.infrastructure.models import (
    RecommendationFeedback,
    Tool,
    ToolRecommendation,
    ToolVersion,
)

log = get_logger("tools.recommendation")

ACCEPTED_HISTORY_DAYS = 90
DEFAULT_RECOMMENDATION_TTL_DAYS = 7


class RecommendationInvalidState(ValueError):
    """推荐状态不允许该操作（如对已结束推荐再次反馈）。"""


@dataclass(frozen=True)
class RecommendationOutcome:
    items: list[ToolRecommendation]
    exclusions: list[str]
    context: policy.RecommendationContext


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _candidate_pairs(session: Session) -> list[tuple[Tool, ToolVersion]]:
    """只返回「已发布工具 + 已审核的当前版本」。"""
    rows = session.execute(
        select(Tool, ToolVersion)
        .join(ToolVersion, ToolVersion.id == Tool.current_version_id)
        .where(
            Tool.status.in_(RECOMMENDABLE_TOOL_STATUSES),
            ToolVersion.review_status.in_(RECOMMENDABLE_VERSION_STATUSES),
        )
    ).all()
    return [(tool, version) for tool, version in rows]


def _to_candidate(tool: Tool) -> policy.CandidateTool:
    return policy.CandidateTool(
        tool_id=tool.id,
        code=tool.code,
        name=tool.name,
        summary=tool.summary or "",
        applicable_conditions=tuple(tool.applicable_conditions or ()),
        contraindications=dict(tool.contraindications or {}),
        difficulty=tool.difficulty.value if tool.difficulty else None,
        estimated_duration_minutes=tool.estimated_duration_minutes,
        risk_level=tool.risk_level.value,
    )


def _history(session: Session, user: User) -> tuple[frozenset[int], frozenset[int]]:
    """返回（近期接受过的工具, 抑制期内拒绝过的工具）。"""
    settings = get_settings()
    now = utcnow()
    accepted_since = now - timedelta(days=ACCEPTED_HISTORY_DAYS)
    suppressed_since = now - timedelta(days=settings.tool_recommendation_suppression_days)

    accepted = set(
        session.scalars(
            select(ToolRecommendation.tool_id).where(
                ToolRecommendation.user_id == user.id,
                ToolRecommendation.status == RecommendationStatus.ACCEPTED,
                ToolRecommendation.acted_at >= accepted_since,
            )
        ).all()
    )
    rejected = set(
        session.scalars(
            select(ToolRecommendation.tool_id).where(
                ToolRecommendation.user_id == user.id,
                ToolRecommendation.status == RecommendationStatus.REJECTED,
                ToolRecommendation.acted_at >= suppressed_since,
            )
        ).all()
    )
    return frozenset(accepted), frozenset(rejected)


def build_context(
    session: Session,
    user: User,
    *,
    surface: RecommendationSurface | str,
    query_text: str | None = None,
    goal_text: str | None = None,
    user_conditions: list[str] | None = None,
    risk_level: str | None = None,
    safety_decision: str | None = None,
) -> policy.RecommendationContext:
    accepted, rejected = _history(session, user)
    consent = consent_service.is_granted(
        session, user.id, ConsentType.SENSITIVE_DATA_PROCESSING
    )
    return policy.RecommendationContext(
        surface=RecommendationSurface(surface).value,
        query_text=query_text,
        goal_text=goal_text,
        user_conditions=tuple(user_conditions or ()),
        risk_level=risk_level,
        safety_decision=safety_decision,
        personalization_consent=consent,
        accepted_tool_ids=accepted,
        rejected_tool_ids=rejected,
    )


def _source_for(surface: RecommendationSurface) -> RecommendationSource:
    if surface == RecommendationSurface.EXPLORE:
        return RecommendationSource.EXPLORE
    return RecommendationSource.HOME


def recommend(
    session: Session,
    user: User,
    *,
    surface: RecommendationSurface | str,
    query_text: str | None = None,
    goal_text: str | None = None,
    user_conditions: list[str] | None = None,
    risk_level: str | None = None,
    safety_decision: str | None = None,
    conversation_id: int | None = None,
    limit: int | None = None,
    persist: bool = True,
) -> RecommendationOutcome:
    settings = get_settings()
    surface_enum = RecommendationSurface(surface)
    context = build_context(
        session,
        user,
        surface=surface_enum,
        query_text=query_text,
        goal_text=goal_text,
        user_conditions=user_conditions,
        risk_level=risk_level,
        safety_decision=safety_decision,
    )
    pairs = _candidate_pairs(session)
    by_id = {tool.id: (tool, version) for tool, version in pairs}
    ranked, exclusions = policy.rank_tools(
        [_to_candidate(tool) for tool, _ in pairs],
        context,
        limit=limit or settings.tool_recommendation_limit,
    )
    if not context.personalization_consent:
        exclusions = [*exclusions, policy.EXCLUSION_NO_PERSONALIZATION_CONSENT]

    now = utcnow()
    expires_at = now + timedelta(days=DEFAULT_RECOMMENDATION_TTL_DAYS)
    items: list[ToolRecommendation] = []
    for scored in ranked:
        tool, version = by_id[scored.tool.tool_id]
        existing = None
        if persist:
            existing = session.scalar(
                select(ToolRecommendation).where(
                    ToolRecommendation.user_id == user.id,
                    ToolRecommendation.tool_id == tool.id,
                    ToolRecommendation.status == RecommendationStatus.RECOMMENDED,
                    ToolRecommendation.expires_at > now,
                )
            )
        if existing is not None:
            existing.reason_codes = list(scored.reason_codes)
            existing.reason_text = policy.reason_text(scored.reason_codes)
            existing.rank_score = Decimal(str(scored.score))
            existing.strategy_version = policy.STRATEGY_VERSION
            existing.context_snapshot = context.snapshot()
            existing.risk_check = _risk_check(context)
            items.append(existing)
            continue

        row = ToolRecommendation(
            user_id=user.id,
            tool_id=tool.id,
            tool_version_id=version.id,
            tool_version=version.version,
            conversation_id=conversation_id,
            surface=surface_enum,
            source_type=_source_for(surface_enum),
            reason_codes=list(scored.reason_codes),
            reason_text=policy.reason_text(scored.reason_codes),
            strategy_version=policy.STRATEGY_VERSION,
            rank_score=Decimal(str(scored.score)),
            context_snapshot=context.snapshot(),
            risk_check=_risk_check(context),
            status=RecommendationStatus.RECOMMENDED,
            expires_at=expires_at,
        )
        if persist:
            session.add(row)
            session.flush()
        items.append(row)

    log.info(
        "tools.recommendation.created",
        user_id=user.id,
        surface=surface_enum.value,
        count=len(items),
        exclusions=exclusions,
        strategy_version=policy.STRATEGY_VERSION,
    )
    return RecommendationOutcome(items=items, exclusions=exclusions, context=context)


def _risk_check(context: policy.RecommendationContext) -> dict:
    return {
        "risk_level": context.risk_level,
        "safety_decision": context.safety_decision,
        "blocked": policy.safety_blocks_recommendation(
            risk_level=context.risk_level, safety_decision=context.safety_decision
        ),
        "personalized": context.personalization_consent,
    }


def list_recommendations(
    session: Session,
    user: User,
    *,
    surface: RecommendationSurface | None = None,
    status: RecommendationStatus | None = None,
    limit: int = 20,
) -> list[ToolRecommendation]:
    stmt = select(ToolRecommendation).where(ToolRecommendation.user_id == user.id)
    if surface is not None:
        stmt = stmt.where(ToolRecommendation.surface == surface)
    if status is not None:
        stmt = stmt.where(ToolRecommendation.status == status)
    stmt = stmt.order_by(
        ToolRecommendation.created_at.desc(), ToolRecommendation.id.desc()
    ).limit(max(1, min(limit, 100)))
    return list(session.scalars(stmt).all())


def _require_recommendation(
    session: Session, user: User, public_id: str
) -> ToolRecommendation:
    row = session.scalar(
        select(ToolRecommendation).where(
            ToolRecommendation.public_id == public_id,
            ToolRecommendation.user_id == user.id,
        )
    )
    if row is None:
        # 不区分「不存在」与「不属于当前用户」，避免横向探测。
        raise NotFoundError("推荐不存在")
    return row


def submit_feedback(
    session: Session,
    user: User,
    *,
    recommendation_public_id: str,
    action: RecommendationAction | str,
    reason_code: str | None = None,
    free_text: str | None = None,
) -> ToolRecommendation:
    row = _require_recommendation(session, user, recommendation_public_id)
    if row.user_id != user.id:
        raise ForbiddenError("无权操作该推荐")
    action_enum = RecommendationAction(action)
    target = ACTION_TO_STATUS[action_enum]
    if row.status == target:
        return row
    if row.status != RecommendationStatus.RECOMMENDED:
        raise RecommendationInvalidState("该推荐已结束，不能再反馈")
    now = utcnow()
    if row.expires_at is not None and row.expires_at <= now:
        row.status = RecommendationStatus.EXPIRED
        session.flush()
        raise RecommendationInvalidState("该推荐已过期")

    row.status = target
    row.acted_at = now
    if target == RecommendationStatus.ACCEPTED:
        row.accepted_at = now
    session.add(
        RecommendationFeedback(
            recommendation_id=row.id,
            user_id=user.id,
            action=action_enum,
            reason_code=(reason_code.strip()[:40] if reason_code else None),
            free_text=(free_text.strip()[:500] if free_text else None),
        )
    )
    session.flush()
    log.info(
        "tools.recommendation.feedback",
        user_id=user.id,
        recommendation_id=row.public_id,
        action=action_enum.value,
        suppressed=target == RecommendationStatus.REJECTED,
    )
    return row


def feedback_summary(session: Session) -> dict:
    """推荐反馈分析：动作分布、主要拒绝原因与工具维度接受率（仅产品评估）。"""
    rows = list(
        session.execute(
            select(
                RecommendationFeedback.action,
                RecommendationFeedback.reason_code,
                RecommendationFeedback.recommendation_id,
            )
        ).all()
    )
    actions: dict[str, int] = {}
    reasons: dict[str, int] = {}
    for action, reason_code, _ in rows:
        key = action.value if hasattr(action, "value") else str(action)
        actions[key] = actions.get(key, 0) + 1
        if reason_code:
            reasons[reason_code] = reasons.get(reason_code, 0) + 1

    totals = list(
        session.execute(
            select(ToolRecommendation.status, ToolRecommendation.tool_id)
        ).all()
    )
    by_tool: dict[int, dict[str, int]] = {}
    for status, tool_id in totals:
        bucket = by_tool.setdefault(tool_id, {"total": 0, "accepted": 0})
        bucket["total"] += 1
        if status == RecommendationStatus.ACCEPTED:
            bucket["accepted"] += 1
    acceptance = {
        str(tool_id): round(data["accepted"] / data["total"], 4)
        for tool_id, data in by_tool.items()
        if data["total"]
    }
    return {
        "total_feedback": len(rows),
        "actions": actions,
        "top_rejection_reasons": sorted(
            reasons.items(), key=lambda item: item[1], reverse=True
        )[:5],
        "acceptance_rate_by_tool": acceptance,
        "note": "统计仅用于产品评估，不代表临床疗效。",
    }

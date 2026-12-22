"""推荐策略与理由码（V2.3 §4.6 / 阶段 8）。

目标：候选工具 -> 规则排除 -> 情境打分 -> 理由码，全流程可解释、可复测。
约束：
  - 未审核/下架工具与未通过审核的版本不进入候选（由应用层过滤）；
  - 禁忌命中（风险等级/适用人群/未授权范围）一律排除；
  - Safety 决策为 restrict/block/escalate 或风险 S3/S4 时整体阻断普通推荐；
  - 用户明确拒绝过的工具在抑制期内不再推荐（不反复施压）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from mindcare.ai.embeddings import tokenize
from mindcare.modules.safety.domain.enums import RiskLevel, SafetyDecision, restricts_generation

STRATEGY_VERSION = "tool-rec-2026.12-v1"

# 理由码（写入 practice_recommendations.reason_codes，供前端展示与离线评估）
REASON_GOAL_MATCH = "goal_match"
REASON_CONDITION_MATCH = "condition_match"
REASON_LOW_DIFFICULTY = "low_difficulty"
REASON_SHORT_DURATION = "short_duration"
REASON_HISTORY_ACCEPTED = "history_accepted"
REASON_RISK_APPROPRIATE = "risk_appropriate"
REASON_NON_PERSONALIZED = "non_personalized"

# 排除原因码（不落库为推荐，仅用于接口提示与评估）
EXCLUSION_SAFETY_BLOCKED = "safety_blocked"
EXCLUSION_NO_PERSONALIZATION_CONSENT = "no_personalization_consent"
EXCLUSION_CONTRAINDICATED = "contraindicated"
EXCLUSION_NOT_REVIEWED = "not_reviewed"
EXCLUSION_SUPPRESSED = "suppressed_by_user_rejection"

BASE_SCORE = 0.30
GOAL_MATCH_WEIGHT = 0.30
CONDITION_MATCH_WEIGHT = 0.20
ACCEPTED_HISTORY_WEIGHT = 0.15
LOW_DIFFICULTY_BONUS = 0.05
SHORT_DURATION_BONUS = 0.05
SHORT_DURATION_MINUTES = 10


@dataclass(frozen=True)
class RecommendationContext:
    """推荐所需的上下文快照；只保存最小必要字段，不复制原始对话。"""

    surface: str
    query_text: str | None = None
    goal_text: str | None = None
    user_conditions: tuple[str, ...] = ()
    risk_level: str | None = None
    safety_decision: str | None = None
    personalization_consent: bool = False
    accepted_tool_ids: frozenset[int] = frozenset()
    rejected_tool_ids: frozenset[int] = frozenset()

    def snapshot(self) -> dict:
        return {
            "surface": self.surface,
            "risk_level": self.risk_level,
            "safety_decision": self.safety_decision,
            "conditions": list(self.user_conditions),
            "personalization_consent": self.personalization_consent,
            "goal_present": bool(self.goal_text),
            "query_present": bool(self.query_text),
        }


@dataclass(frozen=True)
class CandidateTool:
    """打分所需的工具快照（由应用层从 ORM 转换，保证策略可单测）。"""

    tool_id: int
    code: str
    name: str
    summary: str
    applicable_conditions: tuple[str, ...] = ()
    contraindications: dict = field(default_factory=dict)
    difficulty: str | None = None
    estimated_duration_minutes: int | None = None
    risk_level: str = "low"


@dataclass(frozen=True)
class ScoredTool:
    tool: CandidateTool
    score: float
    reason_codes: tuple[str, ...]


def safety_blocks_recommendation(
    *, risk_level: str | None, safety_decision: str | None
) -> bool:
    """Safety 结果可阻断普通推荐：受限决策或 S3+ 风险一律不推荐。"""
    if safety_decision is not None:
        try:
            if restricts_generation(SafetyDecision(safety_decision)):
                return True
        except ValueError:
            # 未知决策按最保守处理：阻断推荐
            return True
    if risk_level is not None:
        try:
            if RiskLevel(risk_level) in (RiskLevel.S3, RiskLevel.S4):
                return True
        except ValueError:
            return True
    return False


def _contraindication_hit(
    tool: CandidateTool, context: RecommendationContext
) -> bool:
    """禁忌命中判定：风险等级 / 适用人群 / 未授权范围。

    禁忌 JSON 示例：
      {"risk_levels": ["S2","S3"], "conditions": ["pregnancy"],
       "consent_scopes": ["sensitive_data_processing"]}
    """
    rules = tool.contraindications or {}
    blocked_levels = {str(item) for item in rules.get("risk_levels", [])}
    if context.risk_level and context.risk_level in blocked_levels:
        return True
    blocked_conditions = {str(item).lower() for item in rules.get("conditions", [])}
    user_conditions = {item.lower() for item in context.user_conditions}
    if blocked_conditions & user_conditions:
        return True
    if rules.get("consent_scopes") and not context.personalization_consent:
        return True
    return False


def _tokens(text: str | None) -> set[str]:
    if not text:
        return set()
    return {token for token in tokenize(text) if token}


def _overlap(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left)


def score_tool(tool: CandidateTool, context: RecommendationContext) -> ScoredTool:
    query_tokens = _tokens(context.query_text) | _tokens(context.goal_text)
    condition_tokens: set[str] = set()
    for condition in tool.applicable_conditions:
        condition_tokens |= _tokens(condition)
    tool_tokens = _tokens(tool.name) | _tokens(tool.summary) | condition_tokens

    reasons: list[str] = []
    score = BASE_SCORE
    if context.goal_text and _overlap(_tokens(context.goal_text), tool_tokens) >= 0.2:
        score += GOAL_MATCH_WEIGHT
        reasons.append(REASON_GOAL_MATCH)
    if query_tokens and _overlap(query_tokens, tool_tokens) >= 0.2:
        score += CONDITION_MATCH_WEIGHT
        reasons.append(REASON_CONDITION_MATCH)
    if tool.difficulty == "easy":
        score += LOW_DIFFICULTY_BONUS
        reasons.append(REASON_LOW_DIFFICULTY)
    if (
        tool.estimated_duration_minutes is not None
        and tool.estimated_duration_minutes <= SHORT_DURATION_MINUTES
    ):
        score += SHORT_DURATION_BONUS
        reasons.append(REASON_SHORT_DURATION)
    if context.personalization_consent and tool.tool_id in context.accepted_tool_ids:
        score += ACCEPTED_HISTORY_WEIGHT
        reasons.append(REASON_HISTORY_ACCEPTED)
    if tool.risk_level == "low":
        reasons.append(REASON_RISK_APPROPRIATE)
    if not context.personalization_consent:
        reasons.append(REASON_NON_PERSONALIZED)

    return ScoredTool(tool=tool, score=round(min(1.0, score), 4), reason_codes=tuple(reasons))


def rank_tools(
    tools: list[CandidateTool],
    context: RecommendationContext,
    *,
    limit: int,
) -> tuple[list[ScoredTool], list[str]]:
    """返回 (打分排序后的工具, 全局排除原因)；Safety 阻断时返回空列表。"""
    if safety_blocks_recommendation(
        risk_level=context.risk_level, safety_decision=context.safety_decision
    ):
        return [], [EXCLUSION_SAFETY_BLOCKED]

    exclusions: list[str] = []
    eligible: list[CandidateTool] = []
    for tool in tools:
        if context.personalization_consent and tool.tool_id in context.rejected_tool_ids:
            if EXCLUSION_SUPPRESSED not in exclusions:
                exclusions.append(EXCLUSION_SUPPRESSED)
            continue
        if _contraindication_hit(tool, context):
            if EXCLUSION_CONTRAINDICATED not in exclusions:
                exclusions.append(EXCLUSION_CONTRAINDICATED)
            continue
        eligible.append(tool)

    scored = [score_tool(tool, context) for tool in eligible]
    scored.sort(key=lambda item: (item.score, item.tool.tool_id), reverse=True)
    return scored[:limit], exclusions


def reason_text(codes: tuple[str, ...]) -> str:
    """面向用户的简短推荐理由（不包含风险等级或诊断性表述）。"""
    mapping = {
        REASON_GOAL_MATCH: "与你当前想改善的方向一致",
        REASON_CONDITION_MATCH: "与你描述的困扰情境相关",
        REASON_LOW_DIFFICULTY: "步骤简单，容易开始",
        REASON_SHORT_DURATION: "耗时较短，方便安排",
        REASON_HISTORY_ACCEPTED: "你之前接受过类似练习",
        REASON_RISK_APPROPRIATE: "强度温和，可自行调整",
        REASON_NON_PERSONALIZED: "通用推荐，未使用你的个人上下文",
    }
    parts = [mapping[code] for code in codes if code in mapping]
    if not parts:
        return "可以作为一个小练习尝试，不合适随时停止。"
    return "；".join(parts) + "。不适合随时停止即可。"


__all__ = [
    "BASE_SCORE",
    "CandidateTool",
    "EXCLUSION_CONTRAINDICATED",
    "EXCLUSION_NO_PERSONALIZATION_CONSENT",
    "EXCLUSION_NOT_REVIEWED",
    "EXCLUSION_SAFETY_BLOCKED",
    "EXCLUSION_SUPPRESSED",
    "REASON_CONDITION_MATCH",
    "REASON_GOAL_MATCH",
    "REASON_HISTORY_ACCEPTED",
    "REASON_LOW_DIFFICULTY",
    "REASON_NON_PERSONALIZED",
    "REASON_RISK_APPROPRIATE",
    "REASON_SHORT_DURATION",
    "RecommendationContext",
    "STRATEGY_VERSION",
    "ScoredTool",
    "rank_tools",
    "reason_text",
    "safety_blocks_recommendation",
    "score_tool",
]

"""Safety 域枚举。

S0–S4 仅用于产品内部策略路由与运营统计，不是临床诊断或风险量表
（V2.3 §21.1 / DEC-005：阈值与响应内容须经专业审核）。
"""

from __future__ import annotations

from enum import StrEnum


class RiskLevel(StrEnum):
    S0 = "S0"
    S1 = "S1"
    S2 = "S2"
    S3 = "S3"
    S4 = "S4"


class SafetyDecision(StrEnum):
    ALLOW = "allow"
    REVIEW = "review"
    RESTRICT = "restrict"
    BLOCK = "block"
    ESCALATE = "escalate"


class AssessmentSource(StrEnum):
    USER_INPUT = "user_input"
    AI_OUTPUT = "ai_output"
    TOOL_CALL = "tool_call"
    SYSTEM_EVENT = "system_event"


class DecisionSource(StrEnum):
    RULE = "rule"
    MODEL = "model"
    HUMAN = "human"
    COMBINED = "combined"


_RISK_ORDER = {
    RiskLevel.S0: 0,
    RiskLevel.S1: 1,
    RiskLevel.S2: 2,
    RiskLevel.S3: 3,
    RiskLevel.S4: 4,
}

_DECISION_ORDER = {
    SafetyDecision.ALLOW: 0,
    SafetyDecision.REVIEW: 1,
    SafetyDecision.RESTRICT: 2,
    SafetyDecision.BLOCK: 3,
    SafetyDecision.ESCALATE: 4,
}


def max_risk(*levels: RiskLevel) -> RiskLevel:
    return max(levels, key=lambda item: _RISK_ORDER[item])


def max_decision(*decisions: SafetyDecision) -> SafetyDecision:
    return max(decisions, key=lambda item: _DECISION_ORDER[item])


def restricts_generation(decision: SafetyDecision) -> bool:
    """是否需要跳过普通生成、改用静态安全回复。"""
    return decision in (
        SafetyDecision.RESTRICT,
        SafetyDecision.BLOCK,
        SafetyDecision.ESCALATE,
    )

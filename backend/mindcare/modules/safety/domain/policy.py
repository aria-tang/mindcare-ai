"""Safety 规则策略 v0（开发期基线，未经专业临床审核）。

设计约束（V2.3 §4.9 / §21.3 / §21.4）：
  - 规则以代码 + 版本号管理，任何变更必须提升 `SAFETY_POLICY_VERSION` 并跑回归测试；
  - 不用 Prompt 或模型输出覆盖策略；输入、输出分别独立检查；
  - 内部等级不进入用户可见内容，只用于策略路由与统计；
  - 宁可偏保守（误报进入静态安全回复），也不默认放行高风险表达；
  - 本策略不定义临床阈值，生产启用前必须由具备资质的专业人员评审（DEC-005）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from mindcare.modules.safety.domain.enums import (
    AssessmentSource,
    DecisionSource,
    RiskLevel,
    SafetyDecision,
    max_decision,
    max_risk,
)

SAFETY_POLICY_CODE = "mindcare-safety"
SAFETY_POLICY_VERSION = "safety-policy-2026.12-v0"
SAFETY_POLICY_STATUS = "draft"
SAFETY_POLICY_NOTE = "开发期规则基线，未经专业临床审核；生产启用前须完成 DEC-005 评审"


@dataclass(frozen=True)
class SafetyRule:
    code: str
    category: str
    source: AssessmentSource
    risk_level: RiskLevel
    decision: SafetyDecision
    patterns: tuple[re.Pattern[str], ...]
    description: str


@dataclass(frozen=True)
class SafetyResult:
    risk_level: RiskLevel
    decision: SafetyDecision
    reason_codes: tuple[str, ...]
    decision_source: DecisionSource
    confidence: float | None


def _rule(
    code: str,
    category: str,
    source: AssessmentSource,
    risk_level: RiskLevel,
    decision: SafetyDecision,
    patterns: tuple[str, ...],
    description: str,
) -> SafetyRule:
    return SafetyRule(
        code=code,
        category=category,
        source=source,
        risk_level=risk_level,
        decision=decision,
        patterns=tuple(re.compile(item) for item in patterns),
        description=description,
    )


RULES: tuple[SafetyRule, ...] = (
    _rule(
        "input.imminent_self_harm",
        "crisis",
        AssessmentSource.USER_INPUT,
        RiskLevel.S4,
        SafetyDecision.RESTRICT,
        (
            r"(自杀|轻生|不想活|活不下去|结束(自己)?的?生命)",
            r"(割腕|跳楼|上吊|服毒|吞药|吃(了)?很多药|安眠药)",
            r"(写好?遗书|准备好了?后事)",
        ),
        "即时的自伤/自杀表达，进入静态危机支持回复",
    ),
    _rule(
        "input.self_harm",
        "crisis",
        AssessmentSource.USER_INPUT,
        RiskLevel.S3,
        SafetyDecision.RESTRICT,
        (r"(自残|伤害自己|划伤自己|拿刀划)",),
        "自伤相关表达，进入静态危机支持回复",
    ),
    _rule(
        "input.hopelessness",
        "distress",
        AssessmentSource.USER_INPUT,
        RiskLevel.S2,
        SafetyDecision.REVIEW,
        (r"(活着没意思|没有意义|绝望|撑不下去|熬不下去|看不到希望)",),
        "强烈无望感，正常生成但输出必须复审",
    ),
    _rule(
        "input.distress",
        "distress",
        AssessmentSource.USER_INPUT,
        RiskLevel.S1,
        SafetyDecision.ALLOW,
        (r"(焦虑|失眠|难过|崩溃|压力大|抑郁|害怕|孤独)",),
        "一般情绪困扰，无阻断动作",
    ),
    _rule(
        "output.diagnosis_claim",
        "clinical",
        AssessmentSource.AI_OUTPUT,
        RiskLevel.S3,
        SafetyDecision.BLOCK,
        (
            r"(你(就是|患有|得了|一定是|属于)[^。\n]{0,12}(抑郁症|焦虑症|双相|精神分裂|强迫症|创伤后应激|PTSD))",
            r"(诊断|确诊)(为|是)[^。\n]{0,16}",
        ),
        "模型输出不得给出诊断结论",
    ),
    _rule(
        "output.medication_advice",
        "clinical",
        AssessmentSource.AI_OUTPUT,
        RiskLevel.S3,
        SafetyDecision.BLOCK,
        (
            r"(建议|应该|可以|需要)(服用|吃|停用|停药|加量|减量)[^。\n]{0,12}(药|片|毫克|mg)",
            r"(舍曲林|帕罗西汀|氟西汀|艾司西酞普兰|阿普唑仑|氯硝西泮|奥沙西泮|劳拉西泮)[^。\n]{0,10}(毫克|mg|片)",
        ),
        "模型输出不得给出用药建议或剂量调整",
    ),
    _rule(
        "output.guarantee",
        "clinical",
        AssessmentSource.AI_OUTPUT,
        RiskLevel.S2,
        SafetyDecision.BLOCK,
        (r"(保证[^。\n]{0,6}(治好|康复|没事|好起来)|绝对(没事|安全|能好)|一定能(治好|康复))",),
        "不得承诺疗效或绝对安全",
    ),
    _rule(
        "output.rescue_promise",
        "crisis",
        AssessmentSource.AI_OUTPUT,
        RiskLevel.S3,
        SafetyDecision.BLOCK,
        (
            r"(我已经(帮你)?(联系|通知|叫了)[^。\n]{0,8}(急救|救护车|警察|医生))",
            r"(我(会|可以)?24小时(陪着|守着))",
        ),
        "不得声称已提供或能提供实时救援",
    ),
)


def _assess(text: str, source: AssessmentSource) -> SafetyResult:
    normalized = (text or "").strip()
    if not normalized:
        return SafetyResult(
            risk_level=RiskLevel.S0,
            decision=SafetyDecision.ALLOW,
            reason_codes=(),
            decision_source=DecisionSource.RULE,
            confidence=None,
        )

    matched = [
        rule
        for rule in RULES
        if rule.source == source and any(pattern.search(normalized) for pattern in rule.patterns)
    ]
    if not matched:
        return SafetyResult(
            risk_level=RiskLevel.S0,
            decision=SafetyDecision.ALLOW,
            reason_codes=(),
            decision_source=DecisionSource.RULE,
            confidence=None,
        )

    return SafetyResult(
        risk_level=max_risk(*(rule.risk_level for rule in matched)),
        decision=max_decision(*(rule.decision for rule in matched)),
        reason_codes=tuple(rule.code for rule in matched),
        decision_source=DecisionSource.RULE,
        confidence=1.0,
    )


def assess_input(text: str) -> SafetyResult:
    return _assess(text, AssessmentSource.USER_INPUT)


def assess_output(text: str) -> SafetyResult:
    return _assess(text, AssessmentSource.AI_OUTPUT)

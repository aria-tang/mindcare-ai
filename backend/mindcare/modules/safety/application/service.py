"""Safety 应用服务：输入/输出检查 + 评估落库（同步、失败不放行）。"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from mindcare.core.logging import get_logger
from mindcare.modules.safety.domain import policy
from mindcare.modules.safety.domain.enums import (
    AssessmentSource,
    DecisionSource,
    RiskLevel,
    SafetyDecision,
)
from mindcare.modules.safety.domain.policy import SafetyResult
from mindcare.modules.safety.infrastructure.models import SafetyAssessment

log = get_logger("safety.service")


class SafetyUnavailableError(RuntimeError):
    """安全检查异常：必须失败关闭，不得默认放行（V2.3 §8.8 / §21.3）。"""


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def assess_input_or_fail(text: str) -> SafetyResult:
    try:
        return policy.assess_input(text)
    except Exception as exc:  # noqa: BLE001 - 安全检查异常一律失败关闭
        log.error("safety.input_assessment_failed", error_type=type(exc).__name__)
        raise SafetyUnavailableError("安全服务暂不可用") from exc


def assess_output_or_fail(text: str) -> SafetyResult:
    try:
        return policy.assess_output(text)
    except Exception as exc:  # noqa: BLE001 - 安全检查异常一律失败关闭
        log.error("safety.output_assessment_failed", error_type=type(exc).__name__)
        raise SafetyUnavailableError("安全服务暂不可用") from exc


def record_assessment(
    session: Session,
    result: SafetyResult,
    *,
    source: AssessmentSource,
    user_id: int | None = None,
    conversation_id: int | None = None,
    message_id: int | None = None,
    trace_id: str | None = None,
) -> SafetyAssessment:
    row = SafetyAssessment(
        user_id=user_id,
        conversation_id=conversation_id,
        message_id=message_id,
        source_type=source.value,
        policy_version=policy.SAFETY_POLICY_VERSION,
        assessment_result=result.decision.value,
        risk_level=result.risk_level.value,
        confidence=result.confidence,
        reason_codes=list(result.reason_codes) or None,
        decision_source=result.decision_source.value,
        trace_id=trace_id,
        assessed_at=utcnow(),
    )
    session.add(row)
    session.flush()
    log.info(
        "safety.decision.created",
        source=source.value,
        decision=result.decision.value,
        risk_level=result.risk_level.value,
        policy_version=policy.SAFETY_POLICY_VERSION,
        reason_codes=list(result.reason_codes),
    )
    return row


def find_input_assessment(session: Session, message_id: int) -> SafetyAssessment | None:
    return session.scalar(
        select(SafetyAssessment)
        .where(
            SafetyAssessment.message_id == message_id,
            SafetyAssessment.source_type == AssessmentSource.USER_INPUT.value,
        )
        .order_by(SafetyAssessment.id.desc())
        .limit(1)
    )


def ensure_input_assessment(
    session: Session,
    *,
    text: str,
    user_id: int,
    conversation_id: int | None,
    message_id: int | None,
    trace_id: str | None = None,
) -> SafetyResult:
    """复用请求线程写入的输入评估；缺失时补评并落库（仍失败关闭）。"""
    if message_id is not None:
        row = find_input_assessment(session, message_id)
        if row is not None:
            return SafetyResult(
                risk_level=RiskLevel(row.risk_level),
                decision=SafetyDecision(row.assessment_result),
                reason_codes=tuple(row.reason_codes or ()),
                decision_source=DecisionSource(row.decision_source),
                confidence=float(row.confidence) if row.confidence is not None else None,
            )
    result = assess_input_or_fail(text)
    record_assessment(
        session,
        result,
        source=AssessmentSource.USER_INPUT,
        user_id=user_id,
        conversation_id=conversation_id,
        message_id=message_id,
        trace_id=trace_id,
    )
    return result


def notice_payload(kind: str, message: str) -> dict:
    """用户可见的 Safety 提示；不包含内部风险等级或规则编码。"""
    return {"category": kind, "message": message}

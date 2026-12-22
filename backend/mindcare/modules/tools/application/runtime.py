"""工具执行门禁（V2.3 §5.6 / §15.8 / 阶段 8 验收「越权工具调用测试通过」）。

链路（严格顺序）：
  白名单匹配 -> 输入 Schema 校验 -> Consent/权限校验 -> 风险分级
  -> 审批（T2/T3）或直接拒绝（T4）-> 执行 -> 记录 tool_executions。

约束：
  - 未注册、禁用、T4 一律拒绝；T3 必须人工审批，T2 默认审批；
  - 生产环境禁止任意 SQL / Shell / 任意 URL 或动态代码，handler 仅为内部领域服务；
  - 超时与幂等由执行器兜底，失败不伪造成功。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from mindcare.core.logging import get_logger
from mindcare.modules.consent.application import service as consent_service
from mindcare.modules.consent.domain.enums import ConsentType
from mindcare.modules.identity.infrastructure.models import User
from mindcare.modules.identity.infrastructure.repository import NotFoundError
from mindcare.modules.knowledge.application import retrieval
from mindcare.modules.tools.application import recommendation
from mindcare.modules.tools.domain.enums import (
    ToolApprovalStatus,
    ToolExecutionRiskLevel,
    ToolExecutionStatus,
    is_denied_by_default,
    requires_approval,
)
from mindcare.modules.tools.infrastructure.models import (
    Tool,
    ToolApproval,
    ToolExecution,
    ToolRegistry,
)

log = get_logger("tools.runtime")


class ToolExecutionError(RuntimeError):
    """工具执行门禁错误的基类。"""

    code = "tool_error"


class ToolNotRegistered(ToolExecutionError):
    code = "tool_not_registered"


class ToolInputInvalid(ToolExecutionError):
    code = "tool_input_invalid"


class ToolConsentRequired(ToolExecutionError):
    code = "consent_required"


class ToolRiskDenied(ToolExecutionError):
    code = "risk_denied"


class ToolHandlerMissing(ToolExecutionError):
    code = "handler_missing"


class ApprovalInvalidState(ValueError):
    """审批状态不允许该操作。"""


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# ------------------------------------------------------------------ 注册表


_REGISTRY_SEEDS: list[dict] = [
    {
        "tool_name": "knowledge.search",
        "tool_version": "v1",
        "description": "公开知识检索（只读，低风险）",
        "input_schema": {"type": "object", "required": ["query"]},
        "risk_level": ToolExecutionRiskLevel.T0,
        "required_consent_scopes": [],
        "requires_approval": False,
        "timeout_seconds": 10,
        "idempotency_policy": "optional",
        "enabled": True,
    },
    {
        "tool_name": "practice.recommend",
        "tool_version": "v1",
        "description": "生成情境化练习推荐（用户范围内可逆写入）",
        "input_schema": {"type": "object", "required": ["surface"]},
        "risk_level": ToolExecutionRiskLevel.T1,
        "required_consent_scopes": [],
        "requires_approval": False,
        "timeout_seconds": 10,
        "idempotency_policy": "optional",
        "enabled": True,
    },
    {
        "tool_name": "memory.sensitive_write",
        "tool_version": "v1",
        "description": "写入敏感记忆（重要写入，必须确认）",
        "input_schema": {"type": "object", "required": ["content"]},
        "risk_level": ToolExecutionRiskLevel.T2,
        "required_consent_scopes": ["sensitive_memory"],
        "requires_approval": True,
        "timeout_seconds": 10,
        "idempotency_policy": "required",
        "enabled": True,
    },
    {
        "tool_name": "file.export",
        "tool_version": "v1",
        "description": "导出用户数据（外部副作用，强制审批）",
        "input_schema": {"type": "object", "required": ["format"]},
        "risk_level": ToolExecutionRiskLevel.T3,
        "required_consent_scopes": ["sensitive_data_processing"],
        "requires_approval": True,
        "timeout_seconds": 30,
        "idempotency_policy": "required",
        "enabled": True,
    },
    {
        "tool_name": "crisis.bypass",
        "tool_version": "v1",
        "description": "绕过危机安全流程（默认禁止）",
        "input_schema": {"type": "object", "required": []},
        "risk_level": ToolExecutionRiskLevel.T4,
        "required_consent_scopes": [],
        "requires_approval": True,
        "timeout_seconds": 5,
        "idempotency_policy": "required",
        "enabled": True,
    },
]


def ensure_registry(session: Session) -> list[ToolRegistry]:
    """幂等写入默认白名单（生产应改为受控迁移/配置）。"""
    existing = {
        row.tool_name: row
        for row in session.scalars(select(ToolRegistry)).all()
    }
    created: list[ToolRegistry] = []
    for seed in _REGISTRY_SEEDS:
        if seed["tool_name"] in existing:
            continue
        row = ToolRegistry(**seed)
        session.add(row)
        created.append(row)
    if created:
        session.flush()
        log.info("tools.registry.seeded", count=len(created))
    return created


def _registry_row(session: Session, tool_name: str) -> ToolRegistry | None:
    return session.scalar(
        select(ToolRegistry).where(ToolRegistry.tool_name == tool_name)
    )


# ------------------------------------------------------------------ Handlers


def _handle_knowledge_search(session: Session, user: User, payload: dict) -> dict:
    outcome = retrieval.retrieve(
        session,
        query=str(payload["query"]),
        user_id=user.id,
        persist=False,
    )
    return {
        "quality": outcome.quality.value,
        "citation_count": len(outcome.citations),
        "titles": [item.document_title for item in outcome.citations],
    }


def _handle_practice_recommend(session: Session, user: User, payload: dict) -> dict:
    outcome = recommendation.recommend(
        session,
        user,
        surface=str(payload["surface"]),
        query_text=payload.get("query"),
        goal_text=payload.get("goal"),
        limit=int(payload.get("limit", 3)),
        persist=False,
    )
    codes: list[str] = []
    for item in outcome.items:
        tool = session.get(Tool, item.tool_id)
        if tool is not None:
            codes.append(tool.code)
    return {
        "count": len(outcome.items),
        "tool_codes": codes,
        "exclusions": outcome.exclusions,
    }


_HANDLERS: dict[str, Callable[[Session, User, dict], dict]] = {
    "knowledge.search": _handle_knowledge_search,
    "practice.recommend": _handle_practice_recommend,
}


# ------------------------------------------------------------------ 执行门禁


def _validate_input(row: ToolRegistry, payload: dict) -> None:
    schema = row.input_schema or {}
    missing = [
        field
        for field in schema.get("required", [])
        if field not in payload or payload[field] in (None, "")
    ]
    if missing:
        raise ToolInputInvalid(f"缺少必填参数：{', '.join(missing)}")


def _check_consent(session: Session, user: User, row: ToolRegistry) -> None:
    for scope in row.required_consent_scopes or []:
        try:
            consent_type = ConsentType(scope)
        except ValueError:
            raise ToolConsentRequired(f"未知授权范围：{scope}") from None
        if not consent_service.is_granted(session, user.id, consent_type):
            raise ToolConsentRequired(f"缺少授权范围：{scope}")


def _new_execution(
    session: Session,
    user: User,
    row: ToolRegistry,
    *,
    payload: dict,
    status: ToolExecutionStatus,
    conversation_id: int | None,
    idempotency_key: str | None,
    trace_id: str | None,
    approval_required: bool,
    error_code: str | None = None,
) -> ToolExecution:
    execution = ToolExecution(
        user_id=user.id,
        conversation_id=conversation_id,
        registry_id=row.id,
        tool_name=row.tool_name,
        tool_version=row.tool_version,
        risk_level=row.risk_level,
        status=status,
        approval_required=approval_required,
        input_json=_redact(payload),
        idempotency_key=idempotency_key,
        error_code=error_code,
        trace_id=trace_id,
        started_at=utcnow() if status != ToolExecutionStatus.PENDING_APPROVAL else None,
    )
    session.add(execution)
    session.flush()
    return execution


def _redact(payload: dict) -> dict:
    """执行记录只保留参数键与短值，避免落敏感原文。"""
    redacted: dict = {}
    for key, value in payload.items():
        if isinstance(value, str):
            redacted[key] = value[:120]
        elif isinstance(value, (int, float, bool)) or value is None:
            redacted[key] = value
        else:
            redacted[key] = str(value)[:120]
    return redacted


def _run_handler(
    session: Session,
    user: User,
    row: ToolRegistry,
    payload: dict,
    execution: ToolExecution,
) -> ToolExecution:
    handler = _HANDLERS.get(row.tool_name)
    if handler is None:
        execution.status = ToolExecutionStatus.FAILED
        execution.error_code = ToolHandlerMissing.code
        execution.finished_at = utcnow()
        session.flush()
        raise ToolHandlerMissing(f"工具 {row.tool_name} 未实现执行器")

    started = time.perf_counter()
    execution.status = ToolExecutionStatus.REQUESTED
    execution.started_at = utcnow()
    try:
        output = handler(session, user, payload)
    except Exception as exc:  # noqa: BLE001 - 执行失败必须可观测，不伪造成功
        execution.status = ToolExecutionStatus.FAILED
        execution.error_code = type(exc).__name__[:64]
        execution.latency_ms = int((time.perf_counter() - started) * 1000)
        execution.finished_at = utcnow()
        session.flush()
        log.error("tools.execution.failed", tool=row.tool_name, error=type(exc).__name__)
        raise

    latency_ms = int((time.perf_counter() - started) * 1000)
    execution.latency_ms = latency_ms
    execution.finished_at = utcnow()
    if latency_ms > row.timeout_seconds * 1000:
        execution.status = ToolExecutionStatus.TIMEOUT
        execution.error_code = "timeout"
        log.warning(
            "tools.execution.timeout",
            tool=row.tool_name,
            latency_ms=latency_ms,
            timeout_seconds=row.timeout_seconds,
        )
        session.flush()
        return execution

    execution.status = ToolExecutionStatus.SUCCEEDED
    execution.output_json = output
    session.flush()
    log.info("tools.execution.succeeded", tool=row.tool_name, latency_ms=latency_ms)
    return execution


def _find_idempotent(
    session: Session, user: User, tool_name: str, idempotency_key: str | None
) -> ToolExecution | None:
    if not idempotency_key:
        return None
    return session.scalar(
        select(ToolExecution).where(
            ToolExecution.user_id == user.id,
            ToolExecution.tool_name == tool_name,
            ToolExecution.idempotency_key == idempotency_key,
            ToolExecution.status == ToolExecutionStatus.SUCCEEDED,
        )
    )


def execute(
    session: Session,
    user: User,
    *,
    tool_name: str,
    payload: dict | None = None,
    conversation_id: int | None = None,
    idempotency_key: str | None = None,
    trace_id: str | None = None,
) -> ToolExecution:
    """执行工具；返回最终或待审批的执行记录。"""
    row = _registry_row(session, tool_name)
    if row is None or not row.enabled:
        raise ToolNotRegistered(f"工具未注册或已禁用：{tool_name}")
    data = payload or {}
    _validate_input(row, data)

    existing = _find_idempotent(session, user, tool_name, idempotency_key)
    if existing is not None:
        return existing

    if is_denied_by_default(row.risk_level):
        execution = _new_execution(
            session,
            user,
            row,
            payload=data,
            status=ToolExecutionStatus.DENIED,
            conversation_id=conversation_id,
            idempotency_key=idempotency_key,
            trace_id=trace_id,
            approval_required=True,
            error_code=ToolRiskDenied.code,
        )
        execution.finished_at = utcnow()
        session.flush()
        log.warning(
            "tools.execution.risk_denied", tool=tool_name, risk=row.risk_level.value
        )
        raise ToolRiskDenied(f"风险等级 {row.risk_level.value} 禁止执行")

    try:
        _check_consent(session, user, row)
    except ToolConsentRequired as exc:
        execution = _new_execution(
            session,
            user,
            row,
            payload=data,
            status=ToolExecutionStatus.DENIED,
            conversation_id=conversation_id,
            idempotency_key=idempotency_key,
            trace_id=trace_id,
            approval_required=requires_approval(row.risk_level),
            error_code=exc.code,
        )
        execution.finished_at = utcnow()
        session.flush()
        raise

    needs_approval = row.requires_approval or requires_approval(row.risk_level)
    if needs_approval:
        execution = _new_execution(
            session,
            user,
            row,
            payload=data,
            status=ToolExecutionStatus.PENDING_APPROVAL,
            conversation_id=conversation_id,
            idempotency_key=idempotency_key,
            trace_id=trace_id,
            approval_required=True,
        )
        session.add(
            ToolApproval(
                tool_execution_id=execution.id,
                user_id=user.id,
                status=ToolApprovalStatus.PENDING,
                requested_at=utcnow(),
                expires_at=utcnow() + timedelta(minutes=30),
            )
        )
        session.flush()
        log.info(
            "tools.execution.approval_requested",
            tool=tool_name,
            risk=row.risk_level.value,
            execution_id=execution.public_id,
        )
        return execution

    return _run_handler(session, user, row, data, _new_execution(
        session,
        user,
        row,
        payload=data,
        status=ToolExecutionStatus.REQUESTED,
        conversation_id=conversation_id,
        idempotency_key=idempotency_key,
        trace_id=trace_id,
        approval_required=False,
    ))


def decide_approval(
    session: Session,
    *,
    approval_public_id: str,
    approved: bool,
    user_id: int | None = None,
    decided_by: str = "user",
    note: str | None = None,
) -> tuple[ToolApproval, ToolExecution]:
    """人工审批；批准后再次校验风险与注册状态再执行。

    `user_id` 为空表示管理端审批（不做归属校验），否则必须是执行发起人。
    """
    approval = session.scalar(
        select(ToolApproval).where(ToolApproval.public_id == approval_public_id)
    )
    if approval is None:
        raise NotFoundError("审批记录不存在")
    execution = session.get(ToolExecution, approval.tool_execution_id)
    if execution is None:
        raise NotFoundError("审批记录不存在")
    if user_id is not None and execution.user_id != user_id:
        raise NotFoundError("审批记录不存在")
    if approval.status != ToolApprovalStatus.PENDING:
        raise ApprovalInvalidState("该审批已处理")

    approval.decided_at = utcnow()
    approval.decided_by = decided_by[:20]
    approval.note = note.strip()[:300] if note else None

    if not approved:
        approval.status = ToolApprovalStatus.DENIED
        execution.status = ToolExecutionStatus.DENIED
        execution.error_code = "approval_denied"
        execution.finished_at = utcnow()
        session.flush()
        log.info("tools.approval.denied", execution_id=execution.public_id, by=decided_by)
        return approval, execution

    approval.status = ToolApprovalStatus.APPROVED
    row = session.get(ToolRegistry, execution.registry_id)
    if row is None or not row.enabled:
        execution.status = ToolExecutionStatus.DENIED
        execution.error_code = ToolNotRegistered.code
        execution.finished_at = utcnow()
        session.flush()
        raise ToolNotRegistered("工具已下架，审批通过后仍拒绝执行")
    if is_denied_by_default(row.risk_level):
        execution.status = ToolExecutionStatus.DENIED
        execution.error_code = ToolRiskDenied.code
        execution.finished_at = utcnow()
        session.flush()
        raise ToolRiskDenied(f"风险等级 {row.risk_level.value} 禁止执行")

    user = session.get(User, execution.user_id) if execution.user_id else None
    if user is None:
        execution.status = ToolExecutionStatus.DENIED
        execution.error_code = "user_unavailable"
        execution.finished_at = utcnow()
        session.flush()
        raise NotFoundError("用户不存在")

    payload = dict(execution.input_json or {})
    if row.tool_name not in _HANDLERS:
        # T2/T3 示例工具未实现执行器：批准后明确失败，不伪造成功。
        execution.status = ToolExecutionStatus.FAILED
        execution.error_code = ToolHandlerMissing.code
        execution.finished_at = utcnow()
        session.flush()
        return approval, execution

    _run_handler(session, user, row, payload, execution)
    return approval, execution


def list_executions(
    session: Session,
    *,
    status: ToolExecutionStatus | None = None,
    tool_name: str | None = None,
    limit: int = 50,
) -> list[ToolExecution]:
    stmt = select(ToolExecution)
    if status is not None:
        stmt = stmt.where(ToolExecution.status == status)
    if tool_name:
        stmt = stmt.where(ToolExecution.tool_name == tool_name)
    stmt = stmt.order_by(ToolExecution.created_at.desc(), ToolExecution.id.desc()).limit(
        max(1, min(limit, 200))
    )
    return list(session.scalars(stmt).all())


def list_pending_approvals(session: Session, *, user_id: int | None = None) -> list[ToolApproval]:
    stmt = select(ToolApproval).where(ToolApproval.status == ToolApprovalStatus.PENDING)
    if user_id is not None:
        stmt = stmt.where(ToolApproval.user_id == user_id)
    stmt = stmt.order_by(ToolApproval.requested_at.asc()).limit(100)
    return list(session.scalars(stmt).all())


__all__ = [
    "ApprovalInvalidState",
    "ToolConsentRequired",
    "ToolExecutionError",
    "ToolHandlerMissing",
    "ToolInputInvalid",
    "ToolNotRegistered",
    "ToolRiskDenied",
    "decide_approval",
    "ensure_registry",
    "execute",
    "list_executions",
    "list_pending_approvals",
]

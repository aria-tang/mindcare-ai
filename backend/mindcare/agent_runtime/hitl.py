"""HITL（人在环）待确认动作生命周期（阶段 5）。

链路：
  图内 `interrupt()` 暂停 -> Worker 落 `agent_pending_actions` + 推送 action_required
  -> 用户确认/拒绝 -> 重新鉴权、检查超时、重新校验 Consent -> `Command(resume=...)` 恢复
  -> 执行受控动作 -> 回写结果并推送 action_resolved。

约束：
  - 记录只保存动作类型、公开 ID 与脱敏短参数，不保存凭据、完整 Prompt 或原文；
  - 恢复前必须重新鉴权（JWT 当前用户 + 记录归属）并重新检查 Consent；
  - 超时未决的动作一律不执行，且不可被“恢复”绕过；
  - 已裁定（拒绝/超时/已执行/失败）重复提交直接返回既有结果，保证幂等。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from mindcare.agent_runtime.guards import CAPABILITY_SPECS
from mindcare.agent_runtime.state import AgentState
from mindcare.core.config import get_settings
from mindcare.core.logging import get_logger
from mindcare.infrastructure.db.session import SessionLocal
from mindcare.modules.conversation.domain.enums import (
    DECIDED_ACTION_STATUSES,
    PendingActionStatus,
)
from mindcare.modules.conversation.infrastructure.models import AgentExecution, PendingAction
from mindcare.modules.identity.infrastructure.models import User
from mindcare.modules.identity.infrastructure.repository import NotFoundError

log = get_logger("agent_runtime.hitl")

MAX_PROMPT_TEXT = 500


class HitlError(ValueError):
    """HITL 错误基类（携带稳定 code）。"""

    code = "hitl_error"


class HitlExpired(HitlError):
    code = "hitl_expired"


class HitlInvalidState(HitlError):
    code = "hitl_invalid_state"


class HitlStateUnavailable(HitlError):
    """Checkpoint 已过期/不可用：无法恢复，必须重新发起（不产生副作用）。"""

    code = "hitl_state_unavailable"


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def idempotency_key(thread_id: str, capability: str, action_type: str) -> str:
    """同一线程同一动作的幂等键：重复暂停不会产生多条待确认记录。"""
    return f"hitl:{thread_id}:{capability}:{action_type}"[:160]


def build_pending_action(
    state: dict,
    *,
    capability: str,
    action_type: str,
    params: dict,
    prompt_text: str,
) -> dict:
    """构造写入 State 的最小待确认动作描述（不含凭据与原文）。"""
    spec = CAPABILITY_SPECS.get(capability)
    ttl_minutes = max(1, int(get_settings().agent_hitl_timeout_minutes))
    expires_at = utcnow() + timedelta(minutes=ttl_minutes)
    return {
        "capability": spec.name if spec else capability,
        "action_type": action_type,
        "params": dict(params or {}),
        "prompt_text": (prompt_text or "").strip()[:MAX_PROMPT_TEXT],
        "expires_at": expires_at.isoformat(timespec="seconds") + "Z",
        "thread_id": state.get("thread_id") or "",
    }


def persist_pending_action(session: Session, state: dict) -> PendingAction:
    """把图内待确认动作落库（幂等：同幂等键复用既有记录）。"""
    pending = state.get("pending_action") or {}
    if not pending:
        raise HitlInvalidState("缺少待确认动作描述")

    key = idempotency_key(
        str(pending.get("thread_id") or ""),
        str(pending.get("capability") or ""),
        str(pending.get("action_type") or ""),
    )
    existing = session.scalar(
        select(PendingAction).where(PendingAction.idempotency_key == key)
    )
    if existing is not None:
        return existing

    ttl_minutes = max(1, int(get_settings().agent_hitl_timeout_minutes))
    row = PendingAction(
        user_id=int(state["user_id"]),
        conversation_id=int(state["conversation_id"]),
        execution_id=int(state["execution_id"]),
        thread_id=str(pending.get("thread_id") or "")[:36],
        capability=str(pending.get("capability") or "")[:32],
        action_type=str(pending.get("action_type") or "")[:64],
        payload_json=dict(pending.get("params") or {}),
        prompt_text=str(pending.get("prompt_text") or "")[:MAX_PROMPT_TEXT],
        status=PendingActionStatus.PENDING,
        expires_at=utcnow() + timedelta(minutes=ttl_minutes),
        idempotency_key=key,
        version=1,
    )
    session.add(row)
    session.flush()
    log.info(
        "hitl.action.persisted",
        user_id=row.user_id,
        execution_id=state.get("execution_public_id"),
        action_id=row.public_id,
        capability=row.capability,
    )
    return row


def get_pending_action(session: Session, user: User, public_id: str) -> PendingAction:
    row = session.scalar(
        select(PendingAction).where(
            PendingAction.public_id == public_id,
            PendingAction.user_id == user.id,
        )
    )
    if row is None:
        # 不区分「不存在」与「不属于当前用户」，避免横向探测
        raise NotFoundError("待确认动作不存在")
    return row


def expire_stale(session: Session, *, now: datetime | None = None) -> int:
    """把超时未决动作置为 expired；返回处理条数（可重复执行）。"""
    current = now or utcnow()
    rows = list(
        session.scalars(
            select(PendingAction).where(
                PendingAction.status == PendingActionStatus.PENDING,
                PendingAction.expires_at <= current,
            )
        ).all()
    )
    for row in rows:
        row.status = PendingActionStatus.EXPIRED
        row.decided_at = current
        row.decided_source = "timeout"
        row.error_code = HitlExpired.code
        row.version += 1
    if rows:
        session.flush()
        log.info("hitl.action.expired", count=len(rows))
    return len(rows)


def _result_payload(row: PendingAction) -> dict[str, Any]:
    return {
        "action_id": row.public_id,
        "status": row.status.value,
        "capability": row.capability,
        "action_type": row.action_type,
        "result": row.result_json,
        "error_code": row.error_code,
        "expires_at": row.expires_at.isoformat(timespec="seconds") + "Z",
    }


def _checkpoint_available(thread_id: str) -> bool:
    """恢复前确认线程仍可恢复；不可用时不得执行任何动作。"""
    from mindcare.agent_runtime.graph import graph_has_thread

    return graph_has_thread(thread_id)


def decide(
    session: Session,
    user: User,
    *,
    execution_public_id: str,
    action_public_id: str,
    decision: str,
    source: str = "user",
) -> dict[str, Any]:
    """确认/拒绝待确认动作；恢复前重新鉴权并重新校验超时与 Consent。

    返回统一结果体（客户端只需读取 status/result）。
    """
    normalized = (decision or "").strip().lower()
    if normalized not in {"approve", "reject"}:
        raise HitlInvalidState("decision 只允许 approve 或 reject")

    execution = session.scalar(
        select(AgentExecution).where(AgentExecution.public_id == execution_public_id)
    )
    if execution is None or execution.user_id != user.id:
        raise NotFoundError("执行记录不存在")

    row = get_pending_action(session, user, action_public_id)
    if row.execution_id != execution.id:
        raise NotFoundError("待确认动作不存在")

    now = utcnow()
    if row.status == PendingActionStatus.PENDING and row.expires_at <= now:
        row.status = PendingActionStatus.EXPIRED
        row.decided_at = now
        row.decided_source = "timeout"
        row.error_code = HitlExpired.code
        row.version += 1
        session.commit()
        log.info("hitl.action.expired_on_decide", action_id=row.public_id)
        return _result_payload(row)

    if row.status in DECIDED_ACTION_STATUSES:
        # 幂等：已裁定直接返回既有结果，不重复执行副作用
        return _result_payload(row)
    if row.status == PendingActionStatus.APPROVED:
        raise HitlInvalidState("该动作正在执行中，请稍后刷新")

    if normalized == "reject":
        row.status = PendingActionStatus.REJECTED
        row.decided_at = now
        row.decided_source = source[:20]
        row.version += 1
        session.commit()
        # 拒绝也恢复线程，让图正常收尾（不执行任何副作用）
        try:
            rejected_state = _resume(row, "reject")
        except HitlStateUnavailable:
            rejected_state = None
            log.warning("hitl.resume_unavailable", action_id=row.public_id, decision="reject")
        # 中断那一轮只推了确认卡片；恢复后生成的回复必须回写到同一条助手消息
        _emit_reply(execution.public_id, rejected_state)
        with SessionLocal() as writer:
            stored = writer.scalar(
                select(PendingAction).where(PendingAction.id == row.id)
            )
            if stored is not None:
                return _result_payload(stored)
        return _result_payload(row)

    # approve：先确认可恢复，再落 approved，避免“标记已批准但无法执行”
    if not _checkpoint_available(row.thread_id):
        raise HitlStateUnavailable("动作已超时或执行上下文已过期，请重新发起")

    row.status = PendingActionStatus.APPROVED
    row.decided_at = now
    row.decided_source = source[:20]
    row.version += 1
    session.commit()

    try:
        final_state = _resume(row, "approve")
    except HitlStateUnavailable:
        # 恢复失败必须留下终态，避免记录永久停在“执行中”
        with SessionLocal() as writer:
            stored = writer.scalar(select(PendingAction).where(PendingAction.id == row.id))
            if stored is not None:
                stored.status = PendingActionStatus.FAILED
                stored.error_code = HitlStateUnavailable.code
                stored.decided_source = source[:20]
                stored.version += 1
                writer.commit()
        raise

    # 恢复后模型生成的回复写入原助手消息（中断轮无正文），保证用户能看到结果
    _emit_reply(execution.public_id, final_state)

    outcome = (final_state.get("capability_result") or {}) if final_state else {}
    ok = str(outcome.get("outcome") or "") == "succeeded"
    with SessionLocal() as writer:
        stored = writer.scalar(select(PendingAction).where(PendingAction.id == row.id))
        if stored is None:  # pragma: no cover - 行不会在执行期间消失
            return _result_payload(row)
        stored.status = PendingActionStatus.EXECUTED if ok else PendingActionStatus.FAILED
        stored.result_json = outcome.get("result") or None
        stored.error_code = None if ok else str(outcome.get("code") or "capability_failed")[:64]
        stored.version += 1
        writer.commit()
        log.info(
            "hitl.action.resolved",
            action_id=stored.public_id,
            status=stored.status.value,
            capability=stored.capability,
        )
        return _result_payload(stored)


def _resume(row: PendingAction, decision: str) -> AgentState:
    """调用主图恢复接口（延迟导入，避免图 <-> HITL 循环依赖）。"""
    from mindcare.agent_runtime.graph import resume_turn

    return resume_turn(thread_id=row.thread_id, decision=decision)


def _emit_reply(execution_public_id: str, state: AgentState | dict | None) -> None:
    """把恢复后生成的回复交给执行器落库与推送（HITL 不直接写消息/事件）。"""
    if not state:
        return
    # 延迟导入：执行器模块级已导入 HITL，模块级反向导入会形成循环依赖
    from mindcare.modules.conversation.application.executor import emit_resumed_reply

    try:
        emit_resumed_reply(execution_public_id, dict(state))
    except Exception as exc:  # noqa: BLE001 - 回复写入失败不得回滚已完成的业务动作
        log.warning(
            "hitl.reply_emit_failed",
            execution_id=execution_public_id,
            error_type=type(exc).__name__,
        )


__all__ = [
    "HitlError",
    "HitlExpired",
    "HitlInvalidState",
    "HitlStateUnavailable",
    "build_pending_action",
    "decide",
    "expire_stale",
    "get_pending_action",
    "idempotency_key",
    "persist_pending_action",
]

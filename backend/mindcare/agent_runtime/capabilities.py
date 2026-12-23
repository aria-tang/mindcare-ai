"""Growth / Practice 受控能力节点（阶段 5）。

链路（全部在用户确认之后才产生副作用）：
  capability_guard（Safety + 参数校验 + 授权范围）
  -> capability_propose（只读解析：推荐工具 / 生成待确认动作）
  -> capability_await（`interrupt()` 真实暂停，等待用户确认或拒绝）
  -> capability_execute（恢复后重新鉴权 + 重新校验 Consent + 幂等执行）
  -> capability_done（汇总结果，供生成节点如实告知用户）

硬性约束：
  - 能力和参数只来自服务端白名单，模型输出不参与选择；
  - 工具必须是「已发布 + 已审核版本」，禁止编造工具；
  - 未授权、被拦截、被取消、超时、拒绝一律不产生业务记录；
  - 每个节点都带 trace（节点名、耗时、状态、失败原因），便于回放对比。
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from mindcare.agent_runtime import hitl
from mindcare.agent_runtime.guards import (
    CapabilityConsentRequired,
    CapabilityError,
    CapabilityInputInvalid,
    CapabilityNotAllowed,
    CapabilitySafetyBlocked,
    ensure_execution_active,
    ensure_safety_allows,
    require_consents,
    resolve_spec,
    run_with_budget,
    validate_params,
)
from mindcare.agent_runtime.telemetry import TRACE_REASON_KEY, TRACE_STATUS_KEY, traced
from mindcare.core.config import get_settings
from mindcare.core.logging import get_logger
from mindcare.infrastructure.db.session import SessionLocal
from mindcare.modules.growth.application import service as growth_service
from mindcare.modules.growth.domain import policy as growth_policy
from mindcare.modules.identity.domain.enums import UserStatus
from mindcare.modules.identity.infrastructure.models import User
from mindcare.modules.practice.application import service as practice_service
from mindcare.modules.tools.application import recommendation as tools_recommendation
from mindcare.modules.tools.domain.enums import (
    RECOMMENDABLE_TOOL_STATUSES,
    RECOMMENDABLE_VERSION_STATUSES,
    RecommendationSurface,
)
from mindcare.modules.tools.infrastructure.models import Tool, ToolVersion

log = get_logger("agent_runtime.capabilities")

BRANCH = "capability"


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# ------------------------------------------------------------------ 内部工具


def _primary_capability(state: dict) -> str | None:
    requested = state.get("requested_capabilities") or []
    return str(requested[0]).strip().lower() if requested else None


def _blocked(code: str, message: str) -> dict:
    """门禁/PROPOSE 失败时的统一返回：不写业务事实，只带回可展示原因。"""
    return {
        "capability_result": {
            "outcome": "blocked",
            "code": code,
            "message": message[:200],
        },
        TRACE_STATUS_KEY: "blocked",
        TRACE_REASON_KEY: code,
    }


def _resolve_tool(session: Session, user: User, params: dict, query: str) -> tuple[Tool, ToolVersion] | None:
    """解析练习工具：显式 ID 优先，否则按用户诉求从已发布工具中推荐。"""
    tool_public_id = params.get("tool_public_id")
    if tool_public_id:
        tool = session.scalar(select(Tool).where(Tool.public_id == str(tool_public_id)))
        if tool is None or tool.status not in RECOMMENDABLE_TOOL_STATUSES:
            return None
        version_public_id = params.get("tool_version_public_id")
        if version_public_id:
            version = session.scalar(
                select(ToolVersion).where(ToolVersion.public_id == str(version_public_id))
            )
        elif tool.current_version_id is not None:
            version = session.get(ToolVersion, tool.current_version_id)
        else:
            version = None
        if version is None or version.tool_id != tool.id:
            return None
        if version.review_status not in RECOMMENDABLE_VERSION_STATUSES:
            return None
        return tool, version

    outcome = tools_recommendation.recommend(
        session,
        user,
        surface=RecommendationSurface.EXPLORE,
        query_text=query[:500] or None,
        limit=1,
        persist=False,
    )
    if not outcome.items:
        return None
    item = outcome.items[0]
    tool = session.get(Tool, item.tool_id)
    version = session.get(ToolVersion, item.tool_version_id)
    if tool is None or version is None:
        return None
    return tool, version


def _tool_consent_scopes(tool: Tool) -> tuple[str, ...]:
    scopes = (tool.contraindications or {}).get("consent_scopes") or []
    return tuple(str(scope) for scope in scopes)


# ------------------------------------------------------------------ 节点


@traced("capability_guard", branch=BRANCH)
def capability_guard(state: dict) -> dict:
    """门禁：Safety -> 能力白名单 -> 参数校验 -> 授权范围。"""
    try:
        ensure_safety_allows(state)
        capability = _primary_capability(state)
        spec = resolve_spec(capability)
        validate_params(spec, state.get("capability_params") or {})
        if spec.consent_scopes:
            with SessionLocal() as session:
                require_consents(session, state["user_id"], spec.consent_scopes)
    except CapabilitySafetyBlocked as exc:
        return _blocked(exc.code, str(exc))
    except CapabilityNotAllowed as exc:
        return _blocked(exc.code, str(exc))
    except CapabilityInputInvalid as exc:
        return _blocked(exc.code, str(exc))
    except CapabilityConsentRequired as exc:
        return _blocked(exc.code, str(exc))
    except CapabilityError as exc:  # pragma: no cover - 兜底分支
        return _blocked(exc.code, str(exc))
    return {"status": "running"}


@traced("capability_propose", branch=BRANCH)
def capability_propose(state: dict) -> dict:
    """只读解析：把能力请求转成「待用户确认的动作」，不写任何业务记录。"""
    capability = _primary_capability(state)
    try:
        spec = resolve_spec(capability)
    except CapabilityError as exc:
        return _blocked(exc.code, str(exc))

    params = state.get("capability_params") or {}
    try:
        with SessionLocal() as session:
            user = session.get(User, state["user_id"])
            if user is None or user.status != UserStatus.ACTIVE:
                return _blocked("user_unavailable", "当前账户状态不可执行该操作")

            if capability == "growth":
                title = str(params.get("title") or "").strip()
                if not title:
                    candidate = growth_policy.detect(state.get("user_message") or "")
                    title = candidate.title if candidate else ""
                if not title:
                    return _blocked("capability_input_invalid", "没有识别到可创建的目标，请补充目标描述")
                action_params = {
                    "title": title[: growth_policy.MAX_TITLE_LENGTH],
                    "description": str(params.get("description") or "")[
                        : growth_policy.MAX_DESCRIPTION_LENGTH
                    ]
                    or None,
                }
                pending = hitl.build_pending_action(
                    state,
                    capability="growth",
                    action_type=spec.action_type,
                    params=action_params,
                    prompt_text=f"我可以帮你创建成长目标「{action_params['title']}」。确认后才会保存。",
                )
                summary: dict[str, Any] = {
                    "capability": "growth",
                    "action_type": spec.action_type,
                    "title": action_params["title"],
                }
            elif capability == "practice":
                resolved = _resolve_tool(session, user, params, state.get("user_message") or "")
                if resolved is None:
                    return _blocked("no_tool_available", "暂时没有可推荐的已审核练习")
                tool, version = resolved
                try:
                    require_consents(session, user.id, _tool_consent_scopes(tool))
                except CapabilityConsentRequired as exc:
                    return _blocked(exc.code, str(exc))
                action_params = {
                    "tool_public_id": tool.public_id,
                    "tool_version_public_id": version.public_id,
                }
                minutes = tool.estimated_duration_minutes or 0
                pending = hitl.build_pending_action(
                    state,
                    capability="practice",
                    action_type=spec.action_type,
                    params=action_params,
                    prompt_text=(
                        f"我可以帮你开始练习「{tool.name}」"
                        + (f"（约 {minutes} 分钟）" if minutes else "")
                        + "。确认后才会创建练习会话。"
                    ),
                )
                summary = {
                    "capability": "practice",
                    "action_type": spec.action_type,
                    "tool_id": tool.public_id,
                    "tool_name": tool.name,
                    "estimated_duration_minutes": minutes or None,
                }
            else:  # pragma: no cover - 白名单已在上方拦截
                return _blocked("capability_not_allowed", f"不支持的能力：{capability}")
    except CapabilityError as exc:
        return _blocked(exc.code, str(exc))
    except Exception as exc:  # noqa: BLE001 - 解析失败降级为 blocked，不影响本轮回复
        log.warning(
            "agent.capability.propose_failed",
            execution_id=state.get("execution_public_id"),
            capability=capability,
            error_type=type(exc).__name__,
        )
        return _blocked("capability_failed", "该操作暂时不可用，请稍后再试")

    return {
        "pending_action": pending,
        "capability_result": {"outcome": "awaiting_confirmation", "summary": summary},
        # 通知执行器：本轮停在待确认中断处（interrupt 之后节点不会再写状态）
        "status": "waiting_user",
    }


@traced("capability_await", branch=BRANCH)
def capability_await(state: dict) -> dict:
    """`interrupt()`：真实暂停执行，等待用户确认；恢复时把决定写回 State。"""
    from langgraph.types import interrupt

    pending = state.get("pending_action") or {}
    decision = interrupt(
        {
            "action_type": pending.get("action_type"),
            "capability": pending.get("capability"),
            "prompt_text": pending.get("prompt_text"),
            "expires_at": pending.get("expires_at"),
            # 只回传脱敏后的参数摘要，绝不包含凭据与原文
            "params": pending.get("params") or {},
        }
    )
    normalized = "approve" if str(decision).strip().lower() in {"approve", "approved", "yes"} else "reject"
    log.info(
        "agent.capability.resumed",
        execution_id=state.get("execution_public_id"),
        capability=pending.get("capability"),
        decision=normalized,
    )
    return {"hitl_decision": normalized, "status": "running"}


def _execute_action(state: dict) -> dict:
    """在独立短事务内执行已批准动作；每次调用都重新鉴权并复核 Consent。"""
    pending = state.get("pending_action") or {}
    capability = str(pending.get("capability") or "")
    params = dict(pending.get("params") or {})
    spec = resolve_spec(capability)

    with SessionLocal() as session:
        # 恢复时重新鉴权：账户必须存在且处于可用状态
        user = session.get(User, state["user_id"])
        if user is None or user.status != UserStatus.ACTIVE:
            return {"outcome": "failed", "code": "user_unavailable", "message": "账户状态不可用"}
        # 取消检查：用户已取消执行时不得继续产生副作用
        ensure_execution_active(session, state["execution_id"])
        # 恢复时重新检查 Consent（授权可能已在等待期间撤回）
        require_consents(session, user.id, spec.consent_scopes)

        if capability == "growth":
            goal = growth_service.create_goal(
                session,
                user,
                title=str(params.get("title") or ""),
                description=params.get("description") or None,
                confirmed=True,
                idempotency_key=hitl.idempotency_key(
                    str(pending.get("thread_id") or ""), capability, spec.action_type
                )[:64],
            )
            session.commit()
            return {
                "outcome": "succeeded",
                "result": {
                    "goal_id": goal.public_id,
                    "title": goal.title,
                    "status": goal.status.value,
                },
            }

        if capability == "practice":
            tool_public_id = str(params.get("tool_public_id") or "")
            tool = session.scalar(select(Tool).where(Tool.public_id == tool_public_id))
            if tool is None:
                return {"outcome": "failed", "code": "no_tool_available", "message": "练习工具不可用"}
            require_consents(session, user.id, _tool_consent_scopes(tool))
            row = practice_service.create_session(
                session,
                user,
                tool_public_id=tool_public_id,
                tool_version_public_id=params.get("tool_version_public_id") or None,
                confirmed=True,
            )
            session.commit()
            return {
                "outcome": "succeeded",
                "result": {
                    "session_id": row.public_id,
                    "tool_id": tool.public_id,
                    "tool_name": tool.name,
                    "status": row.status.value,
                },
            }

    return {"outcome": "failed", "code": "capability_not_allowed", "message": "不支持的能力"}


@traced("capability_execute", branch=BRANCH)
def capability_execute(state: dict) -> dict:
    """执行已批准动作：节点级取消/超时/重试 + 幂等（同一动作只落一次）。"""
    settings = get_settings()
    started = time.monotonic()
    try:
        result, _attempts = run_with_budget(
            lambda: _execute_action(state),
            attempts=max(1, settings.agent_node_max_attempts),
            timeout_seconds=settings.agent_node_timeout_seconds,
            backoff_seconds=settings.agent_node_retry_backoff_seconds,
            retry_on=(OperationalError, TimeoutError),
        )
    except OperationalError as exc:
        log.warning(
            "agent.capability.execute_retry_exhausted",
            execution_id=state.get("execution_public_id"),
            error_type=type(exc).__name__,
        )
        return {
            "capability_result": {
                "outcome": "failed",
                "code": "capability_retry_exhausted",
                "message": "操作暂时失败，请稍后再试",
            },
            TRACE_STATUS_KEY: "failed",
            TRACE_REASON_KEY: "capability_retry_exhausted",
        }
    except CapabilityError as exc:
        return {
            "capability_result": {"outcome": "failed", "code": exc.code, "message": str(exc)[:200]},
            TRACE_STATUS_KEY: "failed",
            TRACE_REASON_KEY: exc.code,
        }
    except Exception as exc:  # noqa: BLE001 - 失败不伪造成功
        log.warning(
            "agent.capability.execute_failed",
            execution_id=state.get("execution_public_id"),
            capability=(state.get("pending_action") or {}).get("capability"),
            error_type=type(exc).__name__,
            latency_ms=int((time.monotonic() - started) * 1000),
        )
        return {
            "capability_result": {
                "outcome": "failed",
                "code": "capability_failed",
                "message": "操作未完成，请稍后再试",
            },
            TRACE_STATUS_KEY: "failed",
            TRACE_REASON_KEY: "capability_failed",
        }

    status = "succeeded" if result.get("outcome") == "succeeded" else "failed"
    return {
        "capability_result": result,
        "pending_action": {**(state.get("pending_action") or {}), "status": result.get("outcome")},
        "status": "running",
        TRACE_STATUS_KEY: status,
        TRACE_REASON_KEY: None if status == "succeeded" else result.get("code"),
    }


@traced("capability_skip", branch=BRANCH)
def capability_skip(state: dict) -> dict:
    """用户拒绝：不执行任何副作用，仅记录结果供回复如实说明。"""
    return {
        "capability_result": {
            "outcome": "rejected",
            "code": "user_rejected",
            "message": "用户未确认，未执行该操作",
        },
        "pending_action": {**(state.get("pending_action") or {}), "status": "rejected"},
        "status": "running",
    }


@traced("capability_done", branch=BRANCH)
def capability_done(state: dict) -> dict:
    """汇总受控能力结果，并生成给模型的最小事实块（禁止夸大或假装已完成）。"""
    result = dict(state.get("capability_result") or {})
    outcome = str(result.get("outcome") or "")
    if outcome == "succeeded":
        detail = result.get("result") or {}
        label = "成长目标" if "goal_id" in detail else "练习会话"
        block = (
            f"【业务动作结果】已按用户确认创建{label}（{detail}）。"
            "请用一句话告知用户已完成，不要夸大效果，也不要替用户确认新的动作。"
        )
    elif outcome == "awaiting_confirmation":
        block = (
            "【业务动作结果】已向用户提出一个需要确认的动作，等待用户确认后再执行。"
            "请简要说明并邀请用户确认，不要声称已经完成。"
        )
    elif outcome == "rejected":
        block = "【业务动作结果】用户未确认，未执行任何操作。请尊重用户选择，不要再次施压。"
    else:
        block = (
            f"【业务动作结果】业务动作未执行（原因：{result.get('code') or 'unknown'}）。"
            "请如实告知用户未完成，不要承诺已完成。"
        )
    result["system_block"] = block
    result.pop("message", None)
    return {"capability_result": result, "status": "running"}


# ------------------------------------------------------------------ 路由


def route_after_guard(state: dict) -> str:
    """门禁未通过直接收尾（不进入确认流程）。"""
    outcome = (state.get("capability_result") or {}).get("outcome")
    return "capability_done" if outcome == "blocked" else "capability_propose"


def route_after_propose(state: dict) -> str:
    outcome = (state.get("capability_result") or {}).get("outcome")
    return "capability_await" if outcome == "awaiting_confirmation" else "capability_done"


def route_after_decision(state: dict) -> str:
    return "capability_execute" if state.get("hitl_decision") == "approve" else "capability_skip"


__all__ = [
    "capability_await",
    "capability_done",
    "capability_execute",
    "capability_guard",
    "capability_propose",
    "capability_skip",
    "route_after_decision",
    "route_after_guard",
    "route_after_propose",
]

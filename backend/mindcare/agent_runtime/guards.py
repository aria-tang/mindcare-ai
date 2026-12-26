"""受控能力门禁（阶段 5：工具/动作调用前的 Safety、Consent 与参数校验）。

设计约束：
  - 门禁是纯读或最小写：Guard 阶段绝不创建业务记录，副作用只发生在用户确认之后；
  - 白名单：能力名必须命中 `CAPABILITY_SPECS`，参数只接受声明过的字段；
  - 参数脱敏：凭据类键直接拒绝，其余值截断到短长度后才允许进入 State/Checkpoint；
  - 取消、超时、重试统一在此提供，节点只声明预算，不各自实现；
  - 任何门禁失败都返回机器可读 code，不伪造成功。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from mindcare.core.logging import get_logger
from mindcare.modules.consent.application import service as consent_service
from mindcare.modules.consent.domain.enums import ConsentType
from mindcare.modules.conversation.domain.enums import ExecutionStatus
from mindcare.modules.conversation.infrastructure.models import AgentExecution

log = get_logger("agent_runtime.guards")

# 进入 State / Checkpoint 的参数值最大长度（只留可展示摘要）
MAX_PARAM_VALUE_LENGTH = 200
# 凭据类参数键：出现即拒绝，避免任何形式落入 Checkpoint、日志或事件
CREDENTIAL_PARAM_KEYS: frozenset[str] = frozenset(
    {
        "access_token",
        "refresh_token",
        "token",
        "authorization",
        "cookie",
        "api_key",
        "apikey",
        "secret",
        "password",
        "credential",
    }
)


class CapabilityError(ValueError):
    """受控能力门禁错误的基类（携带稳定 code）。"""

    code = "capability_error"


class CapabilityNotAllowed(CapabilityError):
    code = "capability_not_allowed"


class CapabilityInputInvalid(CapabilityError):
    code = "capability_input_invalid"


class CapabilitySafetyBlocked(CapabilityError):
    code = "capability_safety_blocked"


class CapabilityConsentRequired(CapabilityError):
    code = "capability_consent_required"


class CapabilityCancelled(CapabilityError):
    code = "capability_cancelled"


class CapabilityTimeout(CapabilityError):
    code = "capability_timeout"


@dataclass(frozen=True)
class CapabilitySpec:
    """能力白名单条目：名字、动作类型与参数规则。"""

    name: str
    action_type: str
    # 必填参数 -> 最大长度（字符串）；为空表示无必填项
    required_text: dict[str, int] = field(default_factory=dict)
    optional_text: dict[str, int] = field(default_factory=dict)
    # 该能力在 Guard 阶段就必须具备的授权范围（工具级授权在解析工具后再校验）
    consent_scopes: tuple[str, ...] = ()


CAPABILITY_SPECS: dict[str, CapabilitySpec] = {
    "growth": CapabilitySpec(
        name="growth",
        action_type="growth.create_goal",
        # title 允许缺省：缺省时由 capability_propose 从用户原话规则式解析，
        # 不编造目标；显式传入则按长度上限校验（V2.3 §4.7）。
        optional_text={"title": 120, "description": 500},
    ),
    "practice": CapabilitySpec(
        name="practice",
        action_type="practice.start_session",
        optional_text={"tool_public_id": 64, "tool_version_public_id": 64},
    ),
}


def resolve_spec(capability: str | None) -> CapabilitySpec:
    """能力名白名单解析；未知能力一律拒绝（不接受模型或客户端自定义名称）。"""
    spec = CAPABILITY_SPECS.get(str(capability or "").strip().lower())
    if spec is None:
        raise CapabilityNotAllowed(f"不支持的能力：{capability}")
    return spec


def sanitize_params(params: dict | None) -> dict:
    """参数脱敏：拒绝凭据键，其余值只保留可展示的短摘要。"""
    result: dict[str, Any] = {}
    for key, value in (params or {}).items():
        name = str(key).strip()[:64]
        if not name:
            continue
        if name.lower() in CREDENTIAL_PARAM_KEYS:
            # 直接拒绝而不是静默丢弃：调用方必须知道凭据不允许进入图状态
            raise CapabilityInputInvalid(f"参数 {name} 不允许传入受控能力")
        if isinstance(value, str):
            result[name] = value.strip()[:MAX_PARAM_VALUE_LENGTH]
        elif isinstance(value, bool) or value is None:
            result[name] = value
        elif isinstance(value, (int, float)):
            result[name] = value
        else:
            # 嵌套结构不进入 State，避免把原文/大对象写入 Checkpoint
            result[name] = str(value)[:MAX_PARAM_VALUE_LENGTH]
    return result


def validate_params(spec: CapabilitySpec, params: dict | None) -> dict:
    """按能力声明校验参数：白名单字段、必填项、长度上限。"""
    cleaned = sanitize_params(params)
    allowed = set(spec.required_text) | set(spec.optional_text)
    unknown = [key for key in cleaned if key not in allowed]
    if unknown:
        raise CapabilityInputInvalid(f"未支持的参数：{', '.join(sorted(unknown))}")

    for key, limit in spec.required_text.items():
        value = cleaned.get(key)
        if not isinstance(value, str) or not value.strip():
            raise CapabilityInputInvalid(f"缺少必填参数：{key}")
        if len(value) > limit:
            raise CapabilityInputInvalid(f"参数 {key} 超过 {limit} 字")
    for key, limit in spec.optional_text.items():
        value = cleaned.get(key)
        if value is None:
            continue
        if not isinstance(value, str):
            raise CapabilityInputInvalid(f"参数 {key} 必须是字符串")
        if len(value) > limit:
            raise CapabilityInputInvalid(f"参数 {key} 超过 {limit} 字")
    return cleaned


def ensure_safety_allows(state: dict) -> None:
    """Safety 优先：受限/危机回合不得触发任何有副作用的能力动作。"""
    if state.get("restricted"):
        raise CapabilitySafetyBlocked("当前处于安全保护状态，不能执行该操作")
    decision = str(state.get("safety_decision") or "").lower()
    if decision in {"block", "escalate", "restrict"}:
        raise CapabilitySafetyBlocked("安全策略已拦截该操作")


def require_consents(session: Session, user_id: int, scopes: tuple[str, ...] | list[str]) -> None:
    """逐个校验授权范围；任一缺失即拒绝（授权状态不可读按未授权处理）。"""
    for scope in scopes:
        try:
            consent_type = ConsentType(scope)
        except ValueError:
            raise CapabilityConsentRequired(f"未知授权范围：{scope}") from None
        if not consent_service.is_granted(session, user_id, consent_type):
            raise CapabilityConsentRequired(f"需要先授权：{scope}")


def ensure_execution_active(session: Session, execution_id: int) -> None:
    """取消检查：用户已取消时不得继续产生任何副作用。"""
    execution = session.get(AgentExecution, execution_id)
    if execution is None:
        raise CapabilityCancelled("执行记录不存在，已停止")
    if execution.status == ExecutionStatus.CANCELLED:
        raise CapabilityCancelled("执行已被取消")


def run_with_budget(
    action: Any,
    *,
    attempts: int = 2,
    timeout_seconds: float = 5.0,
    backoff_seconds: float = 0.2,
    retry_on: tuple[type[BaseException], ...] = (TimeoutError,),
) -> tuple[Any, int]:
    """节点级重试 + 时间预算。

    只对 `retry_on` 声明的可重试故障重试；每次重试前检查剩余预算，
    超出预算抛 `CapabilityTimeout`，保证调用方能在提交前中止（不产生半成品副作用）。
    """
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    last_error: BaseException | None = None
    for attempt in range(1, max(1, attempts) + 1):
        if time.monotonic() >= deadline:
            raise CapabilityTimeout("节点执行超出时间预算")
        try:
            return action(), attempt
        except retry_on as exc:  # noqa: PERF203 - 重试是显式语义
            last_error = exc
            if attempt >= attempts:
                break
            if time.monotonic() + backoff_seconds >= deadline:
                raise CapabilityTimeout("节点执行超出时间预算") from exc
            time.sleep(backoff_seconds)
    if last_error is not None:
        raise last_error
    raise CapabilityTimeout("节点执行超出时间预算")


__all__ = [
    "CAPABILITY_SPECS",
    "CREDENTIAL_PARAM_KEYS",
    "CapabilityCancelled",
    "CapabilityConsentRequired",
    "CapabilityError",
    "CapabilityInputInvalid",
    "CapabilityNotAllowed",
    "CapabilitySafetyBlocked",
    "CapabilitySpec",
    "CapabilityTimeout",
    "ensure_execution_active",
    "ensure_safety_allows",
    "require_consents",
    "resolve_spec",
    "run_with_budget",
    "sanitize_params",
    "validate_params",
]

"""节点级追踪（阶段 5：每个分支的 trace、耗时与失败原因）。

约定：
  - 只记录节点名、分支名、状态、耗时与错误类型，不记录对话正文、Prompt 或参数原文；
  - 追踪条目通过 `node_traces` reducer 追加进 State，条数有上限；
  - 失败时日志立即落可观测字段，然后原样抛出，保持 fail-closed 语义。
"""

from __future__ import annotations

import functools
import time
from collections.abc import Callable
from typing import Any

from mindcare.core.logging import get_logger

log = get_logger("agent_runtime.telemetry")

# 节点可在返回值里用这两个内部键覆盖追踪状态，装饰器会移出后写入 trace
TRACE_STATUS_KEY = "_trace_status"
TRACE_REASON_KEY = "_trace_reason"


def _is_interrupt(exc: BaseException) -> bool:
    """判断异常是否为 LangGraph 的 HITL 中断（暂停而非故障）。"""
    try:
        from langgraph.errors import GraphInterrupt

        return isinstance(exc, GraphInterrupt)
    except Exception:  # noqa: BLE001 - 版本差异时退化为类型名判断
        return type(exc).__name__ == "GraphInterrupt"


def trace_entry(
    node: str,
    *,
    branch: str = "main",
    status: str = "succeeded",
    latency_ms: int = 0,
    reason: str | None = None,
) -> dict:
    """构造一条节点追踪记录（字段固定，便于断言与回放对比）。"""
    entry = {
        "node": node,
        "branch": branch,
        "status": status,
        "latency_ms": max(0, int(latency_ms)),
    }
    if reason:
        entry["reason"] = str(reason)[:64]
    return entry


def traced(node: str, *, branch: str = "main") -> Callable[[Callable[[dict], dict]], Callable[[dict], dict]]:
    """节点追踪装饰器：成功时把耗时写入 State，失败时记录原因后抛出。"""

    def decorator(fn: Callable[[dict], dict]) -> Callable[[dict], dict]:
        @functools.wraps(fn)
        def wrapper(state: dict) -> dict:
            started = time.monotonic()
            try:
                update: dict[str, Any] = dict(fn(state) or {})
            except Exception as exc:  # noqa: BLE001 - 记录后原样抛出，由执行器统一落终态
                latency_ms = int((time.monotonic() - started) * 1000)
                if _is_interrupt(exc):
                    # HITL 暂停不是故障：记录为 interrupted，交由执行器落待确认动作
                    log.info(
                        "agent.node.interrupted",
                        node=node,
                        branch=branch,
                        execution_id=state.get("execution_public_id"),
                        latency_ms=latency_ms,
                    )
                    raise
                log.error(
                    "agent.node.failed",
                    node=node,
                    branch=branch,
                    execution_id=state.get("execution_public_id"),
                    error_type=type(exc).__name__,
                    latency_ms=latency_ms,
                )
                raise
            status = str(update.pop(TRACE_STATUS_KEY, "succeeded"))
            reason = update.pop(TRACE_REASON_KEY, None)
            entry = trace_entry(
                node,
                branch=branch,
                status=status,
                latency_ms=int((time.monotonic() - started) * 1000),
                reason=reason,
            )
            update["node_traces"] = [entry]
            log.info(
                "agent.node.done",
                node=node,
                branch=branch,
                status=status,
                execution_id=state.get("execution_public_id"),
                latency_ms=entry["latency_ms"],
                reason=reason,
            )
            return update

        return wrapper

    return decorator


def trace_nodes(state: dict) -> list[str]:
    """回放测试辅助：按顺序返回已执行节点名。"""
    return [str(item.get("node")) for item in (state.get("node_traces") or [])]

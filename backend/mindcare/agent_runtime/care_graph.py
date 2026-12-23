"""主动关怀受控子图（阶段 5）。

定位：调度器只负责「展开 + 认领 + 投递」的编排与门禁，通知的实际投递仍由
`care.application.service` 在 Celery 任务内完成，子图不直接发通知。

链路：
  care_batch_guard（批次门禁：授权/频控的前提检查由服务层逐条复核）
  -> care_dispatch（调用服务层调度入口，逐条复核授权/计划/频控/静默/Safety）
  -> care_summarize（汇总统计与告警，供任务日志与监控使用）

约束：
  - 无用户上下文，不接受外部参数，只能由 Celery 定时任务触发；
  - 每个节点带 trace（耗时/状态/失败原因），失败不吞异常，保持可观测；
  - 不写无关业务表，状态全部由服务层的条件更新保证幂等。
"""

from __future__ import annotations

from typing import Annotated, Any, NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph

from mindcare.agent_runtime.state import merge_traces
from mindcare.agent_runtime.telemetry import traced
from mindcare.core.config import get_settings
from mindcare.core.logging import get_logger
from mindcare.infrastructure.db.session import SessionLocal

log = get_logger("agent_runtime.care_graph")

BRANCH = "proactive_care"


class CareBatchState(TypedDict):
    """批次级最小状态：只保留统计与追踪，不含用户内容。"""

    stats: NotRequired[dict]
    warnings: NotRequired[list[dict]]
    node_traces: Annotated[list[dict], merge_traces]
    status: NotRequired[str]


# LangGraph 的 add_node 以 dict[Any, Any] 描述节点入参（见 `StateGraph.add_node`），
# 因此节点函数按 dict[str, Any] 标注，`CareBatchState` 仅用于声明图的 State schema。


@traced("care_batch_guard", branch=BRANCH)
def care_batch_guard(state: dict[str, Any]) -> dict:
    """批次门禁：校验调度配置可用，并声明逐条复核仍由服务层执行。"""
    settings = get_settings()
    warnings: list[dict] = []
    if settings.care_dispatch_batch_size <= 0:
        # 配置为 0 视为停用批次：不投递任何通知，但记录告警以便排查
        warnings.append({"code": "care_dispatch_disabled"})
        return {"warnings": warnings, "status": "disabled"}
    return {"warnings": warnings, "status": "running"}


@traced("care_dispatch", branch=BRANCH)
def care_dispatch(state: dict[str, Any]) -> dict:
    """调用服务层调度入口：展开排期、对账、认领并投递到期任务。"""
    from mindcare.modules.care.application import service

    with SessionLocal() as session:
        stats = service.dispatch_due(session)
        session.commit()
    return {"stats": stats, "status": "running"}


@traced("care_summarize", branch=BRANCH)
def care_summarize(state: dict[str, Any]) -> dict:
    """汇总批次结果：失败条数转为告警，便于监控与回放。"""
    stats = dict(state.get("stats") or {})
    warnings = list(state.get("warnings") or [])
    if stats.get("failed"):
        warnings.append({"code": "care_dispatch_partial_failure", "count": stats["failed"]})
    log.info("care.batch.finished", **{key: stats.get(key, 0) for key in stats})
    return {"warnings": warnings, "status": "succeeded"}


def route_after_batch_guard(state: CareBatchState) -> str:
    return "care_summarize" if state.get("status") == "disabled" else "care_dispatch"


def build_care_graph():
    """编译关怀批次子图（无 Checkpointer：批次是一次性后台任务）。"""
    graph = StateGraph(CareBatchState)
    graph.add_node("care_batch_guard", care_batch_guard)
    graph.add_node("care_dispatch", care_dispatch)
    graph.add_node("care_summarize", care_summarize)
    graph.add_edge(START, "care_batch_guard")
    graph.add_conditional_edges(
        "care_batch_guard",
        route_after_batch_guard,
        ["care_dispatch", "care_summarize"],
    )
    graph.add_edge("care_dispatch", "care_summarize")
    graph.add_edge("care_summarize", END)
    return graph.compile()


def run_care_dispatch() -> dict:
    """执行一次关怀批次，返回 `{stats, warnings, node_traces, status}`。"""
    final = build_care_graph().invoke({"node_traces": [], "warnings": [], "status": "running"})
    result: dict[str, Any] = {
        "stats": final.get("stats") or {},
        "warnings": final.get("warnings") or [],
        "node_traces": final.get("node_traces") or [],
        "status": final.get("status") or "succeeded",
    }
    log.info(
        "care.batch.traced",
        status=result["status"],
        nodes=[item.get("node") for item in result["node_traces"]],
        warnings=[item.get("code") for item in result["warnings"]],
    )
    return result


__all__ = ["CareBatchState", "build_care_graph", "run_care_dispatch"]

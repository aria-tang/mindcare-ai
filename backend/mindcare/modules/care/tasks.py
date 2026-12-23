"""主动关怀调度任务（V2.3 §4.8 / 阶段 10）。

调度器只做「展开 + 认领 + 投递」，所有状态都在数据库里：
  - 任务排期与状态落 `care_tasks`，进程重启不会丢任务；
  - 认领使用条件更新（scheduled -> running），重复执行不会重复发送；
  - 投递前复核授权/计划/频控/静默/Safety，撤销授权后排队任务立即被拦截。
"""

from __future__ import annotations

from typing import Any

from mindcare.core.celery_app import celery_app
from mindcare.core.logging import get_logger

log = get_logger("care.tasks")


@celery_app.task(name="mindcare.care.dispatch_due")
def dispatch_due_task() -> dict[str, Any]:
    """按受控子图执行一次批次调度（门禁 -> 投递 -> 汇总，均带节点追踪）。"""
    from mindcare.agent_runtime.care_graph import run_care_dispatch

    result = run_care_dispatch()
    stats = dict(result.get("stats") or {})
    # 保留原有返回结构（统计字段直出），附加追踪与告警供排障使用
    stats["warnings"] = result.get("warnings") or []
    stats["node_traces"] = result.get("node_traces") or []
    return stats

"""维护任务（`maintenance` 队列，V2.3 §19.2 / §19.4）。

由 beat 每小时触发一次（见 `core/celery_app.py` 的 `beat_schedule`）；
清理逻辑幂等，单次失败不重试，依赖下一调度周期补齐。
"""

from __future__ import annotations

from mindcare.core.celery_app import celery_app
from mindcare.modules.maintenance.application.cleanup import purge_expired


@celery_app.task(name="mindcare.maintenance.purge_expired")
def purge_expired_task() -> dict[str, int]:
    """清理过期的上传意图与幂等键，并把超时未决的待确认动作置为 expired。"""
    stats = purge_expired().as_dict()
    stats["pending_actions_expired"] = _expire_pending_actions()
    return stats


def _expire_pending_actions() -> int:
    """超时未决的 HITL 动作置 expired（执行前仍会逐条复核，双重保险）。"""
    from mindcare.agent_runtime.hitl import expire_stale
    from mindcare.infrastructure.db.session import SessionLocal

    with SessionLocal() as session:
        count = expire_stale(session)
        session.commit()
    return count

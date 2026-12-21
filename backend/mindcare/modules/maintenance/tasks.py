"""维护任务（`maintenance` 队列，V2.3 §19.2 / §19.4）。

由 beat 每小时触发一次（见 `core/celery_app.py` 的 `beat_schedule`）；
清理逻辑幂等，单次失败不重试，依赖下一调度周期补齐。
"""

from __future__ import annotations

from mindcare.core.celery_app import celery_app
from mindcare.modules.maintenance.application.cleanup import purge_expired


@celery_app.task(name="mindcare.maintenance.purge_expired")
def purge_expired_task() -> dict[str, int]:
    """清理过期的上传意图与幂等键，返回各类清理条数。"""
    return purge_expired().as_dict()

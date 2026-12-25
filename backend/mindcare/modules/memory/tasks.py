"""Conversation Memory 索引 Celery 任务（`indexing` 队列）。

只负责消费 `memory.index.upsert` / `memory.index.delete` 事件：
  - 消费逻辑复用 `knowledge.application.index_sync`（回读 MySQL、幂等、退避重试、死信）；
  - 以 MySQL 当前版本为准，重放旧事件不会覆盖新版本；
  - 检索侧不等待 Milvus：删除/撤权后在 MySQL 立即阻断，索引清理异步收敛。
"""

from __future__ import annotations

from mindcare.core.celery_app import celery_app
from mindcare.core.logging import get_logger
from mindcare.infrastructure.db.session import SessionLocal
from mindcare.modules.knowledge.application.index_sync import (
    MEMORY_EVENTS,
    process_pending_events,
)

log = get_logger("memory.tasks")


@celery_app.task(name="mindcare.memory.publish_outbox")
def publish_outbox() -> dict:
    with SessionLocal() as session:
        report = process_pending_events(session, event_types=MEMORY_EVENTS)
    if report.dead_letter:
        log.error(
            "memory.outbox.dead_letter_batch",
            published=report.published,
            failed=report.failed,
            dead_letter=report.dead_letter,
        )
    return {
        "published": report.published,
        "failed": report.failed,
        "dead_letter": report.dead_letter,
    }

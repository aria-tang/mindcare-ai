"""知识库 Celery 任务（`indexing` 队列）。

任务只做"编排 + 结果落库"：
  - `ingest_version`：解析/分块/发布，失败写任务与版本状态；
  - `publish_outbox`：消费 Outbox 同步 Milvus（含记忆索引事件）；
  - `reconcile_index`：以 MySQL 为准对账，修复缺失/多余向量。

Broker 不可用时任务不会被伪造为成功：文档/任务保持 queued，可由管理端重试。
"""

from __future__ import annotations

from mindcare.core.celery_app import celery_app
from mindcare.core.logging import get_logger
from mindcare.infrastructure.db.session import SessionLocal
from mindcare.modules.knowledge.application.index_sync import (
    KNOWLEDGE_EVENTS,
    execute_reconcile,
    process_pending_events,
)
from mindcare.modules.knowledge.application.ingestion import execute_ingestion_job

log = get_logger("knowledge.tasks")


@celery_app.task(name="mindcare.knowledge.ingest_version")
def ingest_version(job_public_id: str) -> str:
    return execute_ingestion_job(job_public_id)


@celery_app.task(name="mindcare.knowledge.publish_outbox")
def publish_outbox() -> dict:
    """只消费知识索引事件；记忆事件由 `memory.publish_outbox` 独立消费。"""
    with SessionLocal() as session:
        report = process_pending_events(session, event_types=KNOWLEDGE_EVENTS)
    if report.dead_letter:
        log.error(
            "knowledge.outbox.dead_letter_batch",
            published=report.published,
            failed=report.failed,
            dead_letter=report.dead_letter,
        )
    return {
        "published": report.published,
        "failed": report.failed,
        "dead_letter": report.dead_letter,
    }


@celery_app.task(name="mindcare.knowledge.reconcile_index")
def reconcile_index(full: bool = False) -> dict:
    checked, missing, stale, marked, orphan = execute_reconcile(full=full)
    return {
        "versions_checked": checked,
        "missing_enqueued": missing,
        "stale_deleted": stale,
        "chunks_marked_synced": marked,
        "orphan_deleted": orphan,
    }

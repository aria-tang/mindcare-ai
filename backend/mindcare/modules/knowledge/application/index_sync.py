"""Outbox 发布器与索引对账（V2.3 §5.3：MySQL -> Milvus 最终一致）。

事件处理原则：
  - Worker 收到事件后**回读 MySQL 权威状态**，而不是相信事件里的快照；
  - 事件按 id 顺序处理，但处理逻辑幂等，乱序也不会让旧版本覆盖新版本；
  - 失败按指数退避重试，超过上限进入死信并记录告警日志；
  - processing 状态带租约（available_at），进程崩溃后可自动回收；
  - 对账以 MySQL 为准：缺失的重新入队、多余的向量删除、状态回写 synced。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from mindcare.ai.embeddings import embed_text
from mindcare.core.config import get_settings
from mindcare.core.logging import get_logger
from mindcare.modules.knowledge.application import ingestion
from mindcare.modules.knowledge.domain.enums import (
    ChunkIndexStatus,
    DocumentStatus,
    DocumentVersionStatus,
)
from mindcare.modules.knowledge.infrastructure.models import (
    KnowledgeBase,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeDocumentVersion,
)
from mindcare.modules.knowledge.infrastructure.vector_store import (
    KnowledgeVector,
    MemoryVector,
    MilvusKnowledgeIndex,
    VectorIndexError,
)
from mindcare.modules.memory.domain.enums import MemoryIndexStatus, MemoryStatus
from mindcare.modules.memory.infrastructure.models import Memory
from mindcare.modules.platform.outbox import (
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_PROCESSING,
    STATUS_PUBLISHED,
    OutboxEvent,
)

log = get_logger("knowledge.index_sync")

LEASE_SECONDS = 300
MAX_BACKOFF_SECONDS = 300
KNOWLEDGE_EVENTS = (
    "knowledge.version.index",
    "knowledge.version.delete",
    "knowledge.document.delete",
)
MEMORY_EVENTS = ("memory.index.upsert", "memory.index.delete")


@dataclass(frozen=True)
class SyncReport:
    published: int = 0
    failed: int = 0
    dead_letter: int = 0

    def merge(self, other: SyncReport) -> SyncReport:
        return SyncReport(
            published=self.published + other.published,
            failed=self.failed + other.failed,
            dead_letter=self.dead_letter + other.dead_letter,
        )


@dataclass(frozen=True)
class ReconcileReport:
    versions_checked: int = 0
    missing_enqueued: int = 0
    stale_deleted: int = 0
    chunks_marked_synced: int = 0
    orphan_deleted: int = 0

    @property
    def changed(self) -> bool:
        return bool(
            self.missing_enqueued
            or self.stale_deleted
            or self.chunks_marked_synced
            or self.orphan_deleted
        )


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# ---------------------------------------------------------------- 单事件处理


def _mark_chunks(session: Session, version_id: int, status: ChunkIndexStatus) -> None:
    session.execute(
        update(KnowledgeChunk)
        .where(KnowledgeChunk.version_id == version_id)
        .values(index_status=status.value)
    )


def _index_knowledge_version(
    session: Session, store: MilvusKnowledgeIndex, version_public_id: str
) -> None:
    version = session.scalar(
        select(KnowledgeDocumentVersion).where(
            KnowledgeDocumentVersion.public_id == version_public_id
        )
    )
    if version is None:
        store.delete_version(version_public_id)
        return
    document = session.get(KnowledgeDocument, version.document_id)
    retrievable = (
        document is not None
        and document.status == DocumentStatus.ACTIVE
        and document.published_version == version.version
        and version.status == DocumentVersionStatus.PUBLISHED
    )
    if not retrievable:
        # 旧版本/已下架/已删除：即使收到 index 事件也必须清理，避免脏向量
        store.delete_version(version_public_id)
        version.index_status = ChunkIndexStatus.DELETED
        _mark_chunks(session, version.id, ChunkIndexStatus.DELETED)
        return

    # retrievable 为真已蕴含 document 非空，此处 cast 仅让类型收窄，不改运行时行为
    document = cast(KnowledgeDocument, document)
    base = session.get(KnowledgeBase, document.knowledge_base_id)
    chunks = list(
        session.scalars(
            select(KnowledgeChunk)
            .where(
                KnowledgeChunk.version_id == version.id,
                KnowledgeChunk.index_status != ChunkIndexStatus.DELETED,
            )
            .order_by(KnowledgeChunk.chunk_index.asc())
        ).all()
    )
    if not chunks or base is None:
        store.delete_version(version_public_id)
        version.index_status = ChunkIndexStatus.DELETED
        return

    records = [
        KnowledgeVector(
            chunk_id=chunk.public_id,
            knowledge_base_id=base.public_id,
            document_id=document.public_id,
            version_id=version.public_id,
            version_number=version.version,
            chunk_index=chunk.chunk_index,
            content_hash=chunk.content_hash,
            # 统一按当前模型维度编码；旧维度 Chunk 由全量重建（/index/rebuild）刷新
            vector=embed_text(chunk.content, dim=get_settings().embedding_dim),
        )
        for chunk in chunks
    ]
    store.upsert_knowledge(records)
    version.index_status = ChunkIndexStatus.SYNCED
    _mark_chunks(session, version.id, ChunkIndexStatus.SYNCED)


def _delete_knowledge_version(
    session: Session, store: MilvusKnowledgeIndex, version_public_id: str
) -> None:
    store.delete_version(version_public_id)
    version = session.scalar(
        select(KnowledgeDocumentVersion).where(
            KnowledgeDocumentVersion.public_id == version_public_id
        )
    )
    if version is None:
        return
    version.index_status = ChunkIndexStatus.DELETED
    _mark_chunks(session, version.id, ChunkIndexStatus.DELETED)


def _delete_knowledge_document(
    session: Session, store: MilvusKnowledgeIndex, document_public_id: str
) -> None:
    store.delete_document(document_public_id)
    document = session.scalar(
        select(KnowledgeDocument).where(KnowledgeDocument.public_id == document_public_id)
    )
    if document is None:
        return
    session.execute(
        update(KnowledgeChunk)
        .where(KnowledgeChunk.document_id == document.id)
        .values(index_status=ChunkIndexStatus.DELETED.value)
    )
    session.execute(
        update(KnowledgeDocumentVersion)
        .where(KnowledgeDocumentVersion.document_id == document.id)
        .values(index_status=ChunkIndexStatus.DELETED.value)
    )


def _index_memory(
    session: Session,
    store: MilvusKnowledgeIndex,
    memory_public_id: str,
    payload: dict | None = None,
) -> None:
    """记忆向量同步：以 MySQL 当前版本为准，旧事件不会覆盖新版本。

    事件里的 version 只用于发现乱序/重复消费；真正写进 Milvus 的永远是
    MySQL 回读到的当前内容与版本，因此重放旧事件是幂等的。
    """
    memory = session.scalar(select(Memory).where(Memory.public_id == memory_public_id))
    if memory is None or memory.status != MemoryStatus.ACTIVE:
        store.delete_memory(memory_public_id)
        if memory is not None:
            memory.index_status = MemoryIndexStatus.DELETED
        return
    event_version = (payload or {}).get("version")
    if event_version is not None and int(event_version) != memory.version:
        log.info(
            "memory.index.version_skew",
            memory_id=memory_public_id,
            event_version=event_version,
            current_version=memory.version,
        )
    store.upsert_memories(
        [
            MemoryVector(
                memory_id=memory.public_id,
                user_id=str(memory.user_id),
                version=memory.version,
                vector=embed_text(memory.content),
            )
        ]
    )
    memory.index_status = MemoryIndexStatus.SYNCED


def _delete_memory(session: Session, store: MilvusKnowledgeIndex, memory_public_id: str) -> None:
    store.delete_memory(memory_public_id)
    memory = session.scalar(select(Memory).where(Memory.public_id == memory_public_id))
    if memory is not None:
        memory.index_status = MemoryIndexStatus.DELETED


def _handle_event(session: Session, store: MilvusKnowledgeIndex, event: OutboxEvent) -> None:
    if event.event_type == "knowledge.version.index":
        _index_knowledge_version(session, store, event.aggregate_id)
    elif event.event_type == "knowledge.version.delete":
        _delete_knowledge_version(session, store, event.aggregate_id)
    elif event.event_type == "knowledge.document.delete":
        _delete_knowledge_document(session, store, event.aggregate_id)
    elif event.event_type == "memory.index.upsert":
        _index_memory(session, store, event.aggregate_id, event.payload_json)
    elif event.event_type == "memory.index.delete":
        _delete_memory(session, store, event.aggregate_id)
    else:
        raise VectorIndexError("unknown_event", f"未注册的事件类型 {event.event_type}")


# ---------------------------------------------------------------- 发布循环


def _backoff(attempts: int) -> timedelta:
    base = max(1.0, get_settings().outbox_backoff_base_seconds)
    return timedelta(seconds=min(MAX_BACKOFF_SECONDS, base * (2 ** max(0, attempts - 1))))


def _reclaim_expired(session: Session, now: datetime) -> None:
    """回收崩溃 Worker 遗留的 processing 事件（租约到期）。"""
    session.execute(
        update(OutboxEvent)
        .where(
            OutboxEvent.status == STATUS_PROCESSING,
            OutboxEvent.available_at <= now,
        )
        .values(status=STATUS_PENDING)
    )


def process_pending_events(
    session: Session,
    *,
    limit: int | None = None,
    now: datetime | None = None,
    store: MilvusKnowledgeIndex | None = None,
    event_ids: list[int] | None = None,
    event_types: tuple[str, ...] | None = None,
) -> SyncReport:
    settings = get_settings()
    batch = limit or settings.outbox_publish_batch_size
    max_attempts = settings.outbox_max_attempts
    clock = now or utcnow()
    index = store or MilvusKnowledgeIndex()
    report = SyncReport()
    _reclaim_expired(session, clock)
    session.commit()

    for _ in range(batch):
        stmt = (
            select(OutboxEvent)
            .where(
                OutboxEvent.status.in_((STATUS_PENDING, STATUS_FAILED)),
                OutboxEvent.attempts < max_attempts,
                OutboxEvent.available_at <= clock,
            )
            .order_by(OutboxEvent.id.asc())
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if event_ids is not None:
            stmt = stmt.where(OutboxEvent.id.in_(event_ids))
        if event_types is not None:
            stmt = stmt.where(OutboxEvent.event_type.in_(event_types))
        event = session.scalar(stmt)
        if event is None:
            break
        event.status = STATUS_PROCESSING
        event.available_at = clock + timedelta(seconds=LEASE_SECONDS)
        session.commit()

        try:
            _handle_event(session, index, event)
            event.status = STATUS_PUBLISHED
            event.published_at = utcnow()
            event.last_error_code = None
            session.commit()
            report = report.merge(SyncReport(published=1))
        except Exception as exc:  # noqa: BLE001 - 失败必须落状态并退避重试
            session.rollback()
            code = exc.code if isinstance(exc, VectorIndexError) else "sync_failed"
            event = session.get(OutboxEvent, event.id)
            assert event is not None
            event.attempts += 1
            event.last_error_code = code
            if event.attempts >= max_attempts:
                event.status = STATUS_FAILED
                event.last_error_code = "dead_letter"
                log.error(
                    "outbox.dead_letter",
                    event_id=event.event_id,
                    event_type=event.event_type,
                    aggregate=event.aggregate_id,
                    attempts=event.attempts,
                    error_code=code,
                )
                session.commit()
                report = report.merge(SyncReport(dead_letter=1))
            else:
                event.status = STATUS_FAILED
                event.available_at = utcnow() + _backoff(event.attempts)
                log.warning(
                    "outbox.publish_retry",
                    event_id=event.event_id,
                    event_type=event.event_type,
                    attempts=event.attempts,
                    error_code=code,
                )
                session.commit()
                report = report.merge(SyncReport(failed=1))
    return report


def execute_pending_events() -> tuple[int, int, int]:
    """Celery 入口：独立会话消费 Outbox。"""
    from mindcare.infrastructure.db.session import SessionLocal

    with SessionLocal() as session:
        report = process_pending_events(session)
        return report.published, report.failed, report.dead_letter


# ---------------------------------------------------------------- 对账与重建


def reconcile_index(
    session: Session,
    *,
    limit: int = 200,
    store: MilvusKnowledgeIndex | None = None,
    full: bool = False,
) -> ReconcileReport:
    """以 MySQL 为准核对向量：补缺失、删多余、回写 synced。"""
    index = store or MilvusKnowledgeIndex()
    versions = list(
        session.scalars(
            select(KnowledgeDocumentVersion)
            .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeDocumentVersion.document_id)
            .where(
                KnowledgeDocument.status == DocumentStatus.ACTIVE,
                KnowledgeDocumentVersion.status == DocumentVersionStatus.PUBLISHED,
                KnowledgeDocumentVersion.version == KnowledgeDocument.published_version,
            )
            .order_by(KnowledgeDocumentVersion.id.asc())
            .limit(limit)
        ).all()
    )
    checked = 0
    missing_enqueued = 0
    stale_deleted = 0
    marked = 0
    orphan_deleted = 0
    for version in versions:
        checked += 1
        chunks = list(
            session.scalars(
                select(KnowledgeChunk).where(
                    KnowledgeChunk.version_id == version.id,
                    KnowledgeChunk.index_status != ChunkIndexStatus.DELETED,
                )
            ).all()
        )
        mysql_ids = {chunk.public_id: chunk for chunk in chunks}
        milvus_ids = set(index.query_version_ids(version.public_id))
        missing = set(mysql_ids) - milvus_ids
        stale = milvus_ids - set(mysql_ids)
        if stale:
            index.delete_ids(index.knowledge_collection, sorted(stale))
            stale_deleted += len(stale)
        if missing:
            document = session.get(KnowledgeDocument, version.document_id)
            assert document is not None
            ingestion.enqueue_reindex(session, document)
            for chunk_id in missing:
                mysql_ids[chunk_id].index_status = ChunkIndexStatus.PENDING_SYNC
            missing_enqueued += 1
        elif chunks:
            for chunk in chunks:
                if chunk.index_status != ChunkIndexStatus.SYNCED:
                    chunk.index_status = ChunkIndexStatus.SYNCED
                    marked += 1
            if version.index_status != ChunkIndexStatus.SYNCED:
                version.index_status = ChunkIndexStatus.SYNCED

    if full:
        orphan_deleted = _delete_orphans(session, index)

    session.flush()
    return ReconcileReport(
        versions_checked=checked,
        missing_enqueued=missing_enqueued,
        stale_deleted=stale_deleted,
        chunks_marked_synced=marked,
        orphan_deleted=orphan_deleted,
    )


def _delete_orphans(session: Session, index: MilvusKnowledgeIndex) -> int:
    """全量扫描：Milvus 中存在但 MySQL 已不可检索的向量必须删除。"""
    ids = index.query_ids(index.knowledge_collection)
    if not ids:
        return 0
    chunks = {
        chunk.public_id: chunk
        for chunk in session.scalars(
            select(KnowledgeChunk).where(KnowledgeChunk.public_id.in_(ids))
        ).all()
    }
    orphan_ids = [chunk_id for chunk_id in ids if chunk_id not in chunks]
    for chunk in chunks.values():
        version = session.get(KnowledgeDocumentVersion, chunk.version_id)
        document = session.get(KnowledgeDocument, chunk.document_id)
        if version is None or document is None:
            orphan_ids.append(chunk.public_id)
            continue
        retrievable = (
            document.status == DocumentStatus.ACTIVE
            and document.published_version == version.version
            and version.status == DocumentVersionStatus.PUBLISHED
            and chunk.index_status != ChunkIndexStatus.DELETED
        )
        if not retrievable:
            orphan_ids.append(chunk.public_id)
    if orphan_ids:
        index.delete_ids(index.knowledge_collection, orphan_ids)
    return len(orphan_ids)


def enqueue_full_rebuild(
    session: Session,
    *,
    knowledge_base_public_id: str | None = None,
    drop_index: bool = False,
    store: MilvusKnowledgeIndex | None = None,
) -> int:
    """重建：按当前发布版本重新登记索引事件（可先清空集合）。"""
    stmt = (
        select(KnowledgeDocumentVersion)
        .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeDocumentVersion.document_id)
        .where(
            KnowledgeDocument.status == DocumentStatus.ACTIVE,
            KnowledgeDocumentVersion.status == DocumentVersionStatus.PUBLISHED,
            KnowledgeDocumentVersion.version == KnowledgeDocument.published_version,
        )
    )
    if knowledge_base_public_id:
        base = session.scalar(
            select(KnowledgeBase).where(KnowledgeBase.public_id == knowledge_base_public_id)
        )
        if base is None:
            raise ValueError("知识域不存在")
        stmt = stmt.where(KnowledgeDocument.knowledge_base_id == base.id)
    versions = list(session.scalars(stmt.order_by(KnowledgeDocumentVersion.id.asc())).all())
    if drop_index:
        (store or MilvusKnowledgeIndex()).drop_knowledge_collection()
    count = 0
    for version in versions:
        document = session.get(KnowledgeDocument, version.document_id)
        if document is None:
            continue
        ingestion.enqueue_reindex(session, document)
        version.index_status = ChunkIndexStatus.PENDING_SYNC
        _mark_chunks(session, version.id, ChunkIndexStatus.PENDING_SYNC)
        count += 1
    session.flush()
    return count


def execute_reconcile(*, full: bool = False) -> tuple[int, int, int, int, int]:
    """Celery 入口：独立会话对账。"""
    from mindcare.infrastructure.db.session import SessionLocal

    with SessionLocal() as session:
        report = reconcile_index(session, full=full)
        session.commit()
        return (
            report.versions_checked,
            report.missing_enqueued,
            report.stale_deleted,
            report.chunks_marked_synced,
            report.orphan_deleted,
        )

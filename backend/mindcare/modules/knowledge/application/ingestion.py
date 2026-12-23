"""知识库摄取应用服务（V2.3 §4.5 / §5.3 / 阶段 7）。

流程（状态机，失败可重试）：
  1. 登记文档与版本，来源只引用 MinIO 中的 `file_objects`（不复制二进制）；
  2. Worker 按版本快照读取源文件 -> 解析 -> 分块 -> embedding 校验；
  3. Chunk 落 MySQL（事实源），版本发布、旧版本置 superseded；
  4. 事务内写 Outbox `knowledge.version.index`，由发布器同步 Milvus。

关键约束：
  - 重试幂等：同一版本的 Chunk 先删后插，Milvus 写入为 upsert；
  - 新版本发布后 `published_version` 立即切换，检索只认该版本；
  - 新版本失败不得破坏旧版本可用性；
  - 原始文件只存 MinIO，MySQL 仅存对象键快照与元数据。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from mindcare.ai.bge_m3 import EmbeddingUnavailableError
from mindcare.ai.embeddings import current_embedding_model, embed_texts
from mindcare.core.config import get_settings
from mindcare.core.logging import get_logger
from mindcare.infrastructure.db.session import SessionLocal
from mindcare.modules.files.infrastructure import storage
from mindcare.modules.files.infrastructure.models import (
    FileLifecycleStatus,
    FileObject,
    FilePurpose,
    FileScanStatus,
)
from mindcare.modules.identity.infrastructure.models import AdminUser
from mindcare.modules.identity.infrastructure.repository import NotFoundError
from mindcare.modules.knowledge.domain.chunking import chunk_pages
from mindcare.modules.knowledge.domain.enums import (
    TERMINAL_INGESTION_STATUSES,
    ChunkIndexStatus,
    DocumentStatus,
    DocumentVersionStatus,
    IngestionJobStatus,
    IngestionStage,
    KnowledgeBaseStatus,
    KnowledgeReviewStatus,
)
from mindcare.modules.knowledge.infrastructure.models import (
    KnowledgeBase,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeDocumentReview,
    KnowledgeDocumentVersion,
    KnowledgeIngestionJob,
)
from mindcare.modules.knowledge.infrastructure.parser import (
    PARSER_VERSION,
    DocumentParseError,
    parse_document,
)
from mindcare.modules.platform import outbox

log = get_logger("knowledge.ingestion")

MAX_TITLE_LENGTH = 200
MAX_RETRY_ATTEMPTS = 3


class KnowledgeInvalidState(ValueError):
    """当前状态不允许该操作（如对已删除文档追加版本）。"""


@dataclass(frozen=True)
class IngestionOutcome:
    job_public_id: str
    status: IngestionJobStatus
    version_public_id: str
    chunk_count: int
    error_code: str | None


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _clip(value: str | None, limit: int) -> str | None:
    """来源元数据写库前统一裁剪，避免超长写入被数据库静默截断。"""
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned[:limit] if cleaned else None


# ---------------------------------------------------------------- 知识域


def _slugify(name: str) -> str:
    ascii_part = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return ascii_part[:48] or f"kb-{hashlib.sha1(name.encode('utf-8')).hexdigest()[:8]}"


def create_base(
    session: Session,
    admin: AdminUser,
    *,
    name: str,
    description: str | None = None,
) -> KnowledgeBase:
    cleaned = name.strip()
    if not cleaned:
        raise KnowledgeInvalidState("知识域名称不能为空")
    slug = _slugify(cleaned)
    suffix = 1
    while session.scalar(select(KnowledgeBase.id).where(KnowledgeBase.slug == slug)):
        suffix += 1
        slug = f"{_slugify(cleaned)[:48]}-{suffix}"
    base = KnowledgeBase(
        name=cleaned[:100],
        slug=slug,
        description=description.strip()[:500] if description else None,
        status=KnowledgeBaseStatus.ACTIVE,
        created_by_admin_id=admin.id,
    )
    session.add(base)
    session.flush()
    return base


def get_base(session: Session, public_id: str) -> KnowledgeBase:
    base = session.scalar(select(KnowledgeBase).where(KnowledgeBase.public_id == public_id))
    if base is None:
        raise NotFoundError("知识域不存在")
    return base


def list_bases(session: Session) -> list[KnowledgeBase]:
    return list(
        session.scalars(
            select(KnowledgeBase).order_by(KnowledgeBase.created_at.asc(), KnowledgeBase.id.asc())
        ).all()
    )


# ---------------------------------------------------------------- 文档与版本


def get_document(session: Session, public_id: str, *, include_deleted: bool = False) -> KnowledgeDocument:
    document = session.scalar(
        select(KnowledgeDocument).where(KnowledgeDocument.public_id == public_id)
    )
    if document is None or (document.status == DocumentStatus.DELETED and not include_deleted):
        raise NotFoundError("知识文档不存在")
    return document


def list_documents(
    session: Session,
    *,
    knowledge_base_public_id: str | None = None,
    status: DocumentStatus | None = None,
    query: str | None = None,
    limit: int = 50,
) -> list[KnowledgeDocument]:
    stmt = select(KnowledgeDocument)
    if knowledge_base_public_id:
        base = get_base(session, knowledge_base_public_id)
        stmt = stmt.where(KnowledgeDocument.knowledge_base_id == base.id)
    if status is not None:
        stmt = stmt.where(KnowledgeDocument.status == status)
    else:
        stmt = stmt.where(KnowledgeDocument.status != DocumentStatus.DELETED)
    if query and query.strip():
        stmt = stmt.where(KnowledgeDocument.title.like(f"%{query.strip()[:80]}%"))
    stmt = stmt.order_by(KnowledgeDocument.updated_at.desc(), KnowledgeDocument.id.desc())
    return list(session.scalars(stmt.limit(limit)).all())


def list_versions(session: Session, document: KnowledgeDocument) -> list[KnowledgeDocumentVersion]:
    return list(
        session.scalars(
            select(KnowledgeDocumentVersion)
            .where(KnowledgeDocumentVersion.document_id == document.id)
            .order_by(KnowledgeDocumentVersion.version.desc())
        ).all()
    )


def list_jobs(
    session: Session, document: KnowledgeDocument, *, limit: int = 10
) -> list[KnowledgeIngestionJob]:
    return list(
        session.scalars(
            select(KnowledgeIngestionJob)
            .where(KnowledgeIngestionJob.document_id == document.id)
            .order_by(KnowledgeIngestionJob.id.desc())
            .limit(limit)
        ).all()
    )


def get_job(session: Session, public_id: str) -> KnowledgeIngestionJob:
    job = session.scalar(
        select(KnowledgeIngestionJob).where(KnowledgeIngestionJob.public_id == public_id)
    )
    if job is None:
        raise NotFoundError("摄取任务不存在")
    return job


def _load_source_file(session: Session, file_public_id: str) -> FileObject:
    file = session.scalar(select(FileObject).where(FileObject.public_id == file_public_id))
    if file is None or file.lifecycle_status == FileLifecycleStatus.DELETED:
        raise NotFoundError("源文件不存在")
    if file.scan_status != FileScanStatus.CLEAN:
        raise KnowledgeInvalidState("源文件尚未通过安全检查")
    if file.lifecycle_status != FileLifecycleStatus.ACTIVE:
        raise KnowledgeInvalidState("源文件当前不可用")
    if file.purpose != FilePurpose.KNOWLEDGE_UPLOAD:
        raise KnowledgeInvalidState("源文件用途必须为 knowledge_upload")
    return file


def _new_version(
    session: Session,
    document: KnowledgeDocument,
    file: FileObject,
) -> KnowledgeDocumentVersion:
    version_number = (document.current_version or 0) + 1
    version = KnowledgeDocumentVersion(
        document_id=document.id,
        version=version_number,
        status=DocumentVersionStatus.PENDING,
        source_file_id=file.id,
        source_bucket=file.bucket_name,
        source_object_key=file.object_key,
        content_sha256=file.sha256,
        mime_type=file.content_type,
        size_bytes=file.size_bytes,
        parser_version=PARSER_VERSION,
        embedding_model=current_embedding_model(),
        embedding_dim=get_settings().embedding_dim,
        index_status=ChunkIndexStatus.PENDING_SYNC,
    )
    session.add(version)
    document.current_version = version_number
    document.status = DocumentStatus.INGESTING
    document.error_code = None
    # 内容变更后原审核结论失效：必须重新审核，避免旧结论覆盖新内容（阶段 6）
    document.review_status = KnowledgeReviewStatus.PENDING
    document.reviewed_by_admin_id = None
    document.reviewed_at = None
    session.flush()
    job = KnowledgeIngestionJob(
        document_id=document.id,
        version_id=version.id,
        status=IngestionJobStatus.QUEUED,
        stage=IngestionStage.QUEUED,
        attempt=0,
        max_attempts=MAX_RETRY_ATTEMPTS,
    )
    session.add(job)
    session.flush()
    return version


def create_document(
    session: Session,
    admin: AdminUser,
    *,
    knowledge_base_public_id: str,
    file_public_id: str,
    title: str | None = None,
    source_title: str | None = None,
    source_publisher: str | None = None,
    source_url: str | None = None,
    source_published_on: date | None = None,
    applicable_scope: str | None = None,
    copyright_note: str | None = None,
    tags: list[str] | None = None,
) -> tuple[KnowledgeDocument, KnowledgeDocumentVersion, KnowledgeIngestionJob]:
    """登记文档与首个版本；实际解析/索引由摄取 Worker 完成。"""
    base = get_base(session, knowledge_base_public_id)
    if base.status != KnowledgeBaseStatus.ACTIVE:
        raise KnowledgeInvalidState("知识域已归档")
    file = _load_source_file(session, file_public_id)
    resolved_title = (title or file.original_filename or "未命名文档").strip()
    if not resolved_title:
        raise KnowledgeInvalidState("文档标题不能为空")
    document = KnowledgeDocument(
        knowledge_base_id=base.id,
        title=resolved_title[:MAX_TITLE_LENGTH],
        source_file_id=file.id,
        status=DocumentStatus.INGESTING,
        chunk_count=0,
        tags=tags,
        source_title=_clip(source_title, 300),
        source_publisher=_clip(source_publisher, 200),
        source_url=_clip(source_url, 500),
        source_published_on=source_published_on,
        applicable_scope=_clip(applicable_scope, 300),
        copyright_note=_clip(copyright_note, 300),
        review_status=KnowledgeReviewStatus.DRAFT,
    )
    session.add(document)
    session.flush()
    version = _new_version(session, document, file)
    job = session.scalar(
        select(KnowledgeIngestionJob).where(KnowledgeIngestionJob.version_id == version.id)
    )
    assert job is not None
    return document, version, job


def create_version(
    session: Session,
    *,
    document_public_id: str,
    file_public_id: str,
) -> tuple[KnowledgeDocument, KnowledgeDocumentVersion, KnowledgeIngestionJob]:
    document = get_document(session, document_public_id)
    if document.status in (DocumentStatus.DELETED, DocumentStatus.ARCHIVED):
        raise KnowledgeInvalidState("已删除/已下架的文档不能追加版本")
    file = _load_source_file(session, file_public_id)
    version = _new_version(session, document, file)
    job = session.scalar(
        select(KnowledgeIngestionJob).where(KnowledgeIngestionJob.version_id == version.id)
    )
    assert job is not None
    return document, version, job


def dispatch_ingestion(job_public_id: str) -> bool:
    """投递摄取任务；Broker 不可用时保持 queued（不伪造成功）。"""
    try:
        from mindcare.modules.knowledge import tasks

        tasks.ingest_version.delay(job_public_id)
        return True
    except Exception:  # noqa: BLE001 - 任务队列不可用不应回滚业务数据
        log.warning("knowledge.ingestion.dispatch_failed", job=job_public_id)
        return False


# ---------------------------------------------------------------- 摄取 Worker


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def run_ingestion_job(session: Session, job_public_id: str) -> IngestionOutcome:
    """执行一次摄取；可由 Celery Worker 或测试同步调用。"""
    job = session.scalar(
        select(KnowledgeIngestionJob)
        .where(KnowledgeIngestionJob.public_id == job_public_id)
        .with_for_update()
    )
    if job is None:
        raise NotFoundError("摄取任务不存在")
    version = session.get(KnowledgeDocumentVersion, job.version_id)
    document = session.get(KnowledgeDocument, job.document_id)
    assert version is not None and document is not None

    if job.status in TERMINAL_INGESTION_STATUSES:
        return IngestionOutcome(
            job_public_id=job.public_id,
            status=job.status,
            version_public_id=version.public_id,
            chunk_count=version.chunk_count,
            error_code=job.error_code,
        )

    job.status = IngestionJobStatus.RUNNING
    job.stage = IngestionStage.PARSING
    job.attempt += 1
    job.started_at = utcnow()
    job.error_code = None
    version.status = DocumentVersionStatus.PARSING
    version.error_code = None
    document.status = DocumentStatus.INGESTING
    document.error_code = None
    session.commit()

    try:
        if not version.source_bucket or not version.source_object_key:
            raise _IngestionFailure("source_missing", "版本缺少来源文件快照")
        try:
            data = storage.get_bytes(
                version.source_bucket,
                version.source_object_key,
                max_bytes=get_settings().upload_max_bytes,
            )
        except storage.ObjectNotFound as exc:
            raise _IngestionFailure("source_missing", "MinIO 源文件不存在") from exc

        parsed = parse_document(
            filename=version.source_object_key,
            mime_type=version.mime_type,
            data=data,
        )
        version.page_count = len(parsed.pages)
        version.content_sha256 = _sha256(data)
        job.stage = IngestionStage.CHUNKING
        version.status = DocumentVersionStatus.CHUNKING
        session.commit()

        drafts = chunk_pages(
            parsed.pages,
            chunk_size=get_settings().knowledge_chunk_size,
            overlap=get_settings().knowledge_chunk_overlap,
        )
        drafts = [draft for draft in drafts if draft.token_count > 0]
        if not drafts:
            raise _IngestionFailure("no_chunks", "文档未产生可检索的分块")

        job.stage = IngestionStage.EMBEDDING
        version.status = DocumentVersionStatus.EMBEDDING
        session.commit()
        try:
            vectors = embed_texts([draft.content for draft in drafts])
        except EmbeddingUnavailableError as exc:
            # 本地模型不可用：明确失败，不写入伪造向量
            raise _IngestionFailure("embedding_unavailable", f"本地 Embedding 不可用: {exc.reason}") from exc
        expected_dim = get_settings().embedding_dim
        if any(len(vector) != expected_dim for vector in vectors):
            raise _IngestionFailure("embedding_dim_mismatch", "Embedding 维度与索引不一致")

        job.stage = IngestionStage.INDEXING
        version.status = DocumentVersionStatus.INDEXING
        session.commit()
        session.execute(delete(KnowledgeChunk).where(KnowledgeChunk.version_id == version.id))
        for draft in drafts:
            session.add(
                KnowledgeChunk(
                    document_id=document.id,
                    version_id=version.id,
                    chunk_index=draft.chunk_index,
                    content=draft.content,
                    content_hash=draft.content_hash,
                    token_count=draft.token_count,
                    page_from=draft.page_from,
                    page_to=draft.page_to,
                    section_path=draft.section_path,
                    embedding_model=current_embedding_model(),
                    embedding_dim=expected_dim,
                    index_status=ChunkIndexStatus.PENDING_SYNC,
                )
            )
        session.flush()

        _supersede_previous_versions(session, document, keep_version=version)

        job.stage = IngestionStage.PUBLISHING
        version.status = DocumentVersionStatus.PUBLISHED
        version.published_at = utcnow()
        version.chunk_count = len(drafts)
        version.index_status = ChunkIndexStatus.PENDING_SYNC
        document.published_version = version.version
        document.status = DocumentStatus.ACTIVE
        document.archived_at = None
        document.chunk_count = len(drafts)
        document.error_code = None
        job.status = IngestionJobStatus.SUCCEEDED
        job.stage = IngestionStage.DONE
        job.finished_at = utcnow()
        job.error_code = None
        outbox.enqueue(
            session,
            aggregate_type="knowledge_version",
            aggregate_id=version.public_id,
            event_type="knowledge.version.index",
            payload={
                "version_id": version.public_id,
                "document_id": document.public_id,
                "knowledge_base_id": _base_public_id(session, document),
                "chunk_count": len(drafts),
            },
        )
        session.commit()
        log.info("knowledge.ingestion.succeeded", job=job.public_id, chunks=len(drafts))
        return IngestionOutcome(
            job_public_id=job.public_id,
            status=IngestionJobStatus.SUCCEEDED,
            version_public_id=version.public_id,
            chunk_count=len(drafts),
            error_code=None,
        )
    except Exception as exc:  # noqa: BLE001 - 任何失败都必须落到任务/版本状态
        session.rollback()
        return _fail_job(session, job_public_id, exc)


class _IngestionFailure(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


def _base_public_id(session: Session, document: KnowledgeDocument) -> str:
    base = session.get(KnowledgeBase, document.knowledge_base_id)
    return base.public_id if base else ""


def _fail_job(session: Session, job_public_id: str, exc: Exception) -> IngestionOutcome:
    job = session.scalar(
        select(KnowledgeIngestionJob)
        .where(KnowledgeIngestionJob.public_id == job_public_id)
        .with_for_update()
    )
    assert job is not None
    version = session.get(KnowledgeDocumentVersion, job.version_id)
    document = session.get(KnowledgeDocument, job.document_id)
    assert version is not None and document is not None
    if isinstance(exc, DocumentParseError):
        code = exc.code
    elif isinstance(exc, _IngestionFailure):
        code = exc.code
    else:
        code = "ingestion_failed"
        log.error("knowledge.ingestion.error", job=job_public_id, error=type(exc).__name__)

    job.status = IngestionJobStatus.FAILED
    job.error_code = code
    job.finished_at = utcnow()
    version.status = DocumentVersionStatus.FAILED
    version.error_code = code
    version.index_status = ChunkIndexStatus.PENDING_SYNC
    if document.published_version is None:
        document.status = DocumentStatus.FAILED
    document.error_code = code
    session.commit()
    return IngestionOutcome(
        job_public_id=job.public_id,
        status=IngestionJobStatus.FAILED,
        version_public_id=version.public_id,
        chunk_count=0,
        error_code=code,
    )


def _supersede_previous_versions(
    session: Session,
    document: KnowledgeDocument,
    *,
    keep_version: KnowledgeDocumentVersion,
) -> None:
    """新版本发布时旧版本必须失效：先置状态，再登记索引清理事件。"""
    previous = list(
        session.scalars(
            select(KnowledgeDocumentVersion).where(
                KnowledgeDocumentVersion.document_id == document.id,
                KnowledgeDocumentVersion.id != keep_version.id,
                KnowledgeDocumentVersion.status == DocumentVersionStatus.PUBLISHED,
            )
        ).all()
    )
    for old in previous:
        old.status = DocumentVersionStatus.SUPERSEDED
        old.index_status = ChunkIndexStatus.DELETE_PENDING
        session.execute(
            KnowledgeChunk.__table__.update()
            .where(KnowledgeChunk.version_id == old.id)
            .values(index_status=ChunkIndexStatus.DELETE_PENDING.value)
        )
        outbox.enqueue(
            session,
            aggregate_type="knowledge_version",
            aggregate_id=old.public_id,
            event_type="knowledge.version.delete",
            payload={"version_id": old.public_id, "document_id": document.public_id},
        )


def execute_ingestion_job(job_public_id: str) -> str:
    """Celery 入口：独立会话执行并提交。"""
    with SessionLocal() as session:
        outcome = run_ingestion_job(session, job_public_id)
        return outcome.status.value


def retry_ingestion_job(session: Session, job_public_id: str) -> KnowledgeIngestionJob:
    job = get_job(session, job_public_id)
    if job.status == IngestionJobStatus.RUNNING:
        raise KnowledgeInvalidState("任务正在执行，不能重复投递")
    if job.status == IngestionJobStatus.SUCCEEDED:
        return job
    job.status = IngestionJobStatus.QUEUED
    job.stage = IngestionStage.QUEUED
    job.error_code = None
    job.finished_at = None
    version = session.get(KnowledgeDocumentVersion, job.version_id)
    if version is not None:
        version.status = DocumentVersionStatus.PENDING
        version.error_code = None
    document = session.get(KnowledgeDocument, job.document_id)
    if document is not None and document.status in (DocumentStatus.FAILED, DocumentStatus.INGESTING):
        document.status = DocumentStatus.INGESTING
        document.error_code = None
    session.flush()
    return job


# ---------------------------------------------------------------- 下架 / 删除 / 重建


def archive_document(session: Session, document_public_id: str) -> KnowledgeDocument:
    document = get_document(session, document_public_id)
    if document.status == DocumentStatus.ARCHIVED:
        return document
    document.status = DocumentStatus.ARCHIVED
    document.archived_at = utcnow()
    version = _published_version(session, document)
    if version is not None:
        document.published_version = None
        version.status = DocumentVersionStatus.SUPERSEDED
        version.index_status = ChunkIndexStatus.DELETE_PENDING
        session.execute(
            KnowledgeChunk.__table__.update()
            .where(KnowledgeChunk.version_id == version.id)
            .values(index_status=ChunkIndexStatus.DELETE_PENDING.value)
        )
        outbox.enqueue(
            session,
            aggregate_type="knowledge_version",
            aggregate_id=version.public_id,
            event_type="knowledge.version.delete",
            payload={"version_id": version.public_id, "document_id": document.public_id},
        )
    session.flush()
    return document


def restore_document(session: Session, document_public_id: str) -> KnowledgeDocument:
    document = get_document(session, document_public_id)
    if document.status != DocumentStatus.ARCHIVED:
        raise KnowledgeInvalidState("只有已下架的文档可以恢复")
    latest = session.scalar(
        select(KnowledgeDocumentVersion)
        .where(
            KnowledgeDocumentVersion.document_id == document.id,
            KnowledgeDocumentVersion.status.in_(
                (DocumentVersionStatus.SUPERSEDED, DocumentVersionStatus.PUBLISHED)
            ),
        )
        .order_by(KnowledgeDocumentVersion.version.desc())
    )
    if latest is None:
        raise KnowledgeInvalidState("文档没有可恢复的已发布版本")
    latest.status = DocumentVersionStatus.PUBLISHED
    latest.index_status = ChunkIndexStatus.PENDING_SYNC
    session.execute(
        KnowledgeChunk.__table__.update()
        .where(KnowledgeChunk.version_id == latest.id)
        .values(index_status=ChunkIndexStatus.PENDING_SYNC.value)
    )
    document.published_version = latest.version
    document.status = DocumentStatus.ACTIVE
    document.archived_at = None
    outbox.enqueue(
        session,
        aggregate_type="knowledge_version",
        aggregate_id=latest.public_id,
        event_type="knowledge.version.index",
        payload={
            "version_id": latest.public_id,
            "document_id": document.public_id,
            "knowledge_base_id": _base_public_id(session, document),
            "chunk_count": latest.chunk_count,
        },
    )
    session.flush()
    return document


def delete_document(session: Session, document_public_id: str) -> KnowledgeDocument:
    """逻辑删除：先阻断检索（状态/版本），再清理派生索引。"""
    document = get_document(session, document_public_id, include_deleted=True)
    if document.status == DocumentStatus.DELETED:
        return document
    document.status = DocumentStatus.DELETED
    document.deleted_at = utcnow()
    document.published_version = None
    session.execute(
        KnowledgeDocumentVersion.__table__.update()
        .where(KnowledgeDocumentVersion.document_id == document.id)
        .values(
            status=DocumentVersionStatus.DELETED.value,
            index_status=ChunkIndexStatus.DELETE_PENDING.value,
            deleted_at=utcnow(),
        )
    )
    session.execute(
        KnowledgeChunk.__table__.update()
        .where(KnowledgeChunk.document_id == document.id)
        .values(index_status=ChunkIndexStatus.DELETE_PENDING.value)
    )
    session.execute(
        KnowledgeIngestionJob.__table__.update()
        .where(
            KnowledgeIngestionJob.document_id == document.id,
            KnowledgeIngestionJob.status.in_(
                (IngestionJobStatus.QUEUED, IngestionJobStatus.RUNNING)
            ),
        )
        .values(status=IngestionJobStatus.CANCELLED.value, finished_at=utcnow())
    )
    outbox.enqueue(
        session,
        aggregate_type="knowledge_document",
        aggregate_id=document.public_id,
        event_type="knowledge.document.delete",
        payload={"document_id": document.public_id},
    )
    session.flush()
    return document


def _published_version(
    session: Session, document: KnowledgeDocument
) -> KnowledgeDocumentVersion | None:
    if document.published_version is None:
        return None
    return session.scalar(
        select(KnowledgeDocumentVersion).where(
            KnowledgeDocumentVersion.document_id == document.id,
            KnowledgeDocumentVersion.version == document.published_version,
        )
    )


def enqueue_reindex(session: Session, document: KnowledgeDocument) -> bool:
    version = _published_version(session, document)
    if version is None:
        raise KnowledgeInvalidState("文档没有已发布的版本")
    outbox.enqueue(
        session,
        aggregate_type="knowledge_version",
        aggregate_id=version.public_id,
        event_type="knowledge.version.index",
        payload={
            "version_id": version.public_id,
            "document_id": document.public_id,
            "knowledge_base_id": _base_public_id(session, document),
            "chunk_count": version.chunk_count,
        },
    )
    return True


def count_documents(session: Session, *, status: DocumentStatus = DocumentStatus.ACTIVE) -> int:
    return int(
        session.scalar(
            select(func.count()).select_from(KnowledgeDocument).where(KnowledgeDocument.status == status)
        )
        or 0
    )


# ---------------------------------------------------------------- 内容审核


def review_document(
    session: Session,
    admin: AdminUser,
    *,
    document_public_id: str,
    approved: bool,
    comment: str | None = None,
) -> KnowledgeDocument:
    """Safety/专业内容审核：只有已发布版本的文档才能审核。

    通过后 `review_status=approved` 才会进入检索可见范围；
    审核记录追加写入 `knowledge_document_reviews`，不覆盖历史。
    """
    document = get_document(session, document_public_id)
    if document.status == DocumentStatus.DELETED:
        raise KnowledgeInvalidState("已删除的文档不能审核")
    if document.published_version is None:
        raise KnowledgeInvalidState("文档尚未发布成功，无法审核")
    if document.status != DocumentStatus.ACTIVE:
        raise KnowledgeInvalidState("只有已发布（active）状态的文档可以审核")

    decision = (
        KnowledgeReviewStatus.APPROVED if approved else KnowledgeReviewStatus.REJECTED
    )
    document.review_status = decision
    document.reviewed_by_admin_id = admin.id
    document.reviewed_at = utcnow()
    session.add(
        KnowledgeDocumentReview(
            document_id=document.id,
            document_version=document.published_version,
            reviewer_id=admin.id,
            decision=decision,
            comment=_clip(comment, 500),
            reviewed_at=document.reviewed_at,
        )
    )
    session.flush()
    log.info(
        "knowledge.document.reviewed",
        document=document.public_id,
        decision=decision.value,
        version=document.published_version,
        reviewer_id=admin.id,
    )
    return document


def list_document_reviews(
    session: Session, document: KnowledgeDocument, *, limit: int = 20
) -> list[KnowledgeDocumentReview]:
    return list(
        session.scalars(
            select(KnowledgeDocumentReview)
            .where(KnowledgeDocumentReview.document_id == document.id)
            .order_by(KnowledgeDocumentReview.id.desc())
            .limit(max(1, min(limit, 100)))
        ).all()
    )


def update_source_metadata(
    session: Session,
    *,
    document_public_id: str,
    source_title: str | None = None,
    source_publisher: str | None = None,
    source_url: str | None = None,
    source_published_on: date | None = None,
    applicable_scope: str | None = None,
    copyright_note: str | None = None,
    tags: list[str] | None = None,
) -> KnowledgeDocument:
    """补充来源/适用范围/版权等元数据；不改内容，因此不触发重新审核。"""
    document = get_document(session, document_public_id)
    if source_title is not None:
        document.source_title = _clip(source_title, 300)
    if source_publisher is not None:
        document.source_publisher = _clip(source_publisher, 200)
    if source_url is not None:
        document.source_url = _clip(source_url, 500)
    if source_published_on is not None:
        document.source_published_on = source_published_on
    if applicable_scope is not None:
        document.applicable_scope = _clip(applicable_scope, 300)
    if copyright_note is not None:
        document.copyright_note = _clip(copyright_note, 300)
    if tags is not None:
        document.tags = list(tags)
    session.flush()
    return document

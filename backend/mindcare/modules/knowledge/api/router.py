"""知识库管理端接口（V2.3 §4.5 / 阶段 7）。

权限：读取需 `admin:knowledge:read`，写操作需 `admin:knowledge:write`。
边界：接口只返回元数据与 Chunk 摘要，不返回 MinIO 直链或二进制。
"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from mindcare.modules.identity.api.deps import db_session, require_permission
from mindcare.modules.identity.domain.rbac import Permission
from mindcare.modules.identity.infrastructure.models import AdminUser
from mindcare.modules.identity.infrastructure.repository import ForbiddenError, NotFoundError
from mindcare.modules.knowledge.application import evaluation as evaluation_service
from mindcare.modules.knowledge.application import index_sync, ingestion, retrieval
from mindcare.modules.knowledge.domain.enums import DocumentStatus, RetrievalQuality
from mindcare.modules.knowledge.infrastructure.models import (
    KnowledgeBase,
    KnowledgeDocument,
    KnowledgeDocumentReview,
    KnowledgeDocumentVersion,
    KnowledgeIngestionJob,
)

router = APIRouter(prefix="/api/v1/admin/knowledge", tags=["admin-knowledge"])

read_guard = require_permission(Permission.KNOWLEDGE_READ)
write_guard = require_permission(Permission.KNOWLEDGE_WRITE)


class KnowledgeBaseIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)


class KnowledgeBaseOut(BaseModel):
    id: str
    name: str
    slug: str
    description: str | None
    status: str
    created_at: str | None


class KnowledgeBaseListOut(BaseModel):
    items: list[KnowledgeBaseOut]


class CreateDocumentIn(BaseModel):
    knowledge_base_id: str
    file_id: str
    title: str | None = Field(default=None, max_length=200)
    # 阶段 6：内容来源与适用范围（检索与合规都需要可追溯）
    source_title: str | None = Field(default=None, max_length=300)
    source_publisher: str | None = Field(default=None, max_length=200)
    source_url: str | None = Field(default=None, max_length=500)
    source_published_on: date | None = None
    applicable_scope: str | None = Field(default=None, max_length=300)
    copyright_note: str | None = Field(default=None, max_length=300)
    tags: list[str] | None = None


class ReviewIn(BaseModel):
    approved: bool
    comment: str | None = Field(default=None, max_length=500)


class ReviewOut(BaseModel):
    id: str
    decision: str
    document_version: int | None
    comment: str | None
    reviewed_at: str | None


class ReviewListOut(BaseModel):
    items: list[ReviewOut]


class CreateVersionIn(BaseModel):
    file_id: str


class DocumentOut(BaseModel):
    id: str
    knowledge_base_id: str
    title: str
    status: str
    review_status: str
    source_title: str | None
    source_publisher: str | None
    source_url: str | None
    source_published_on: str | None
    applicable_scope: str | None
    copyright_note: str | None
    reviewed_at: str | None
    current_version: int | None
    published_version: int | None
    chunk_count: int
    error_code: str | None
    updated_at: str | None


class DocumentListOut(BaseModel):
    items: list[DocumentOut]


class VersionOut(BaseModel):
    id: str
    version: int
    status: str
    index_status: str
    page_count: int
    chunk_count: int
    error_code: str | None
    published_at: str | None
    created_at: str | None


class JobOut(BaseModel):
    id: str
    version_id: str
    status: str
    stage: str
    attempt: int
    error_code: str | None
    started_at: str | None
    finished_at: str | None


class DocumentDetailOut(BaseModel):
    document: DocumentOut
    versions: list[VersionOut]
    jobs: list[JobOut]


class ReindexOut(BaseModel):
    enqueued: int


class RebuildIn(BaseModel):
    knowledge_base_id: str | None = None
    drop_index: bool = False


class ReconcileOut(BaseModel):
    versions_checked: int
    missing_enqueued: int
    stale_deleted: int
    chunks_marked_synced: int
    orphan_deleted: int


class RetrievalRunOut(BaseModel):
    id: str
    query_hash: str
    query_length: int
    top_k: int
    candidate_count: int
    result_count: int
    quality: str
    quality_reason: str | None
    embedding_model: str
    rerank_model: str
    latency_ms: int
    created_at: str | None


class RetrievalRunListOut(BaseModel):
    items: list[RetrievalRunOut]


class EvaluationOut(BaseModel):
    id: str
    dataset_name: str
    dataset_version: str
    k: int
    sample_count: int
    recall_at_k: float
    mrr: float
    ndcg_at_k: float
    human_relevance_rate: float | None
    embedding_model: str
    rerank_model: str
    created_at: str | None


class EvaluationListOut(BaseModel):
    items: list[EvaluationOut]


def _iso(value) -> str | None:
    return None if value is None else value.isoformat(timespec="seconds") + "Z"


def _error(exc: Exception) -> HTTPException:
    if isinstance(exc, NotFoundError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "not_found", "message": str(exc)},
        )
    if isinstance(exc, ForbiddenError):
        return HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "forbidden", "message": str(exc)},
        )
    if isinstance(exc, ValueError):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "invalid_knowledge_state", "message": str(exc)},
        )
    raise exc


def _base_out(base: KnowledgeBase) -> KnowledgeBaseOut:
    return KnowledgeBaseOut(
        id=base.public_id,
        name=base.name,
        slug=base.slug,
        description=base.description,
        status=base.status.value,
        created_at=_iso(base.created_at),
    )


def _document_out(session: Session, document: KnowledgeDocument) -> DocumentOut:
    base = session.get(KnowledgeBase, document.knowledge_base_id)
    return DocumentOut(
        id=document.public_id,
        knowledge_base_id=base.public_id if base else "",
        title=document.title,
        status=document.status.value,
        review_status=document.review_status.value,
        source_title=document.source_title,
        source_publisher=document.source_publisher,
        source_url=document.source_url,
        source_published_on=(
            document.source_published_on.isoformat()
            if document.source_published_on is not None
            else None
        ),
        applicable_scope=document.applicable_scope,
        copyright_note=document.copyright_note,
        reviewed_at=_iso(document.reviewed_at),
        current_version=document.current_version,
        published_version=document.published_version,
        chunk_count=document.chunk_count,
        error_code=document.error_code,
        updated_at=_iso(document.updated_at),
    )


def _review_out(row: KnowledgeDocumentReview) -> ReviewOut:
    return ReviewOut(
        id=row.public_id,
        decision=row.decision.value,
        document_version=row.document_version,
        comment=row.comment,
        reviewed_at=_iso(row.reviewed_at),
    )


def _version_out(version: KnowledgeDocumentVersion) -> VersionOut:
    return VersionOut(
        id=version.public_id,
        version=version.version,
        status=version.status.value,
        index_status=version.index_status.value,
        page_count=version.page_count,
        chunk_count=version.chunk_count,
        error_code=version.error_code,
        published_at=_iso(version.published_at),
        created_at=_iso(version.created_at),
    )


def _job_out(session: Session, job: KnowledgeIngestionJob) -> JobOut:
    version = session.get(KnowledgeDocumentVersion, job.version_id)
    return JobOut(
        id=job.public_id,
        version_id=version.public_id if version is not None else "",
        status=job.status.value,
        stage=job.stage.value,
        attempt=job.attempt,
        error_code=job.error_code,
        started_at=_iso(job.started_at),
        finished_at=_iso(job.finished_at),
    )


@router.post("/bases", response_model=KnowledgeBaseOut, status_code=status.HTTP_201_CREATED)
def create_base(
    payload: KnowledgeBaseIn,
    admin: AdminUser = Depends(write_guard),
    session: Session = Depends(db_session),
) -> KnowledgeBaseOut:
    try:
        base = ingestion.create_base(
            session, admin, name=payload.name, description=payload.description
        )
        session.commit()
        return _base_out(base)
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@router.get("/bases", response_model=KnowledgeBaseListOut)
def list_bases(
    _: AdminUser = Depends(read_guard), session: Session = Depends(db_session)
) -> KnowledgeBaseListOut:
    return KnowledgeBaseListOut(items=[_base_out(base) for base in ingestion.list_bases(session)])


@router.post("/documents", response_model=JobOut, status_code=status.HTTP_201_CREATED)
def create_document(
    payload: CreateDocumentIn,
    admin: AdminUser = Depends(write_guard),
    session: Session = Depends(db_session),
) -> JobOut:
    try:
        _, _, job = ingestion.create_document(
            session,
            admin,
            knowledge_base_public_id=payload.knowledge_base_id,
            file_public_id=payload.file_id,
            title=payload.title,
            source_title=payload.source_title,
            source_publisher=payload.source_publisher,
            source_url=payload.source_url,
            source_published_on=payload.source_published_on,
            applicable_scope=payload.applicable_scope,
            copyright_note=payload.copyright_note,
            tags=payload.tags,
        )
        session.commit()
        job_public_id = job.public_id
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc
    ingestion.dispatch_ingestion(job_public_id)
    session.expire_all()
    job = ingestion.get_job(session, job_public_id)
    return _job_out(session, job)


@router.get("/documents", response_model=DocumentListOut)
def list_documents(
    knowledge_base_id: str | None = Query(default=None),
    document_status: DocumentStatus | None = Query(default=None, alias="status"),
    q: str | None = Query(default=None, max_length=80),
    limit: int = Query(default=50, ge=1, le=200),
    _: AdminUser = Depends(read_guard),
    session: Session = Depends(db_session),
) -> DocumentListOut:
    try:
        documents = ingestion.list_documents(
            session,
            knowledge_base_public_id=knowledge_base_id,
            status=document_status,
            query=q,
            limit=limit,
        )
        return DocumentListOut(
            items=[_document_out(session, document) for document in documents]
        )
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@router.get("/documents/{public_id}", response_model=DocumentDetailOut)
def get_document(
    public_id: str,
    _: AdminUser = Depends(read_guard),
    session: Session = Depends(db_session),
) -> DocumentDetailOut:
    try:
        document = ingestion.get_document(session, public_id, include_deleted=True)
        return DocumentDetailOut(
            document=_document_out(session, document),
            versions=[_version_out(item) for item in ingestion.list_versions(session, document)],
            jobs=[_job_out(session, item) for item in ingestion.list_jobs(session, document)],
        )
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@router.post(
    "/documents/{public_id}/versions",
    response_model=JobOut,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_version(
    public_id: str,
    payload: CreateVersionIn,
    _: AdminUser = Depends(write_guard),
    session: Session = Depends(db_session),
) -> JobOut:
    try:
        _document, _version, job = ingestion.create_version(
            session,
            document_public_id=public_id,
            file_public_id=payload.file_id,
        )
        session.commit()
        job_public_id = job.public_id
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc
    ingestion.dispatch_ingestion(job_public_id)
    session.expire_all()
    return _job_out(session, ingestion.get_job(session, job_public_id))


@router.post("/documents/{public_id}/archive", response_model=DocumentOut)
def archive_document(
    public_id: str,
    _: AdminUser = Depends(write_guard),
    session: Session = Depends(db_session),
) -> DocumentOut:
    try:
        document = ingestion.archive_document(session, public_id)
        session.commit()
        return _document_out(session, document)
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@router.post("/documents/{public_id}/restore", response_model=DocumentOut)
def restore_document(
    public_id: str,
    _: AdminUser = Depends(write_guard),
    session: Session = Depends(db_session),
) -> DocumentOut:
    try:
        document = ingestion.restore_document(session, public_id)
        session.commit()
        return _document_out(session, document)
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@router.post("/documents/{public_id}/review", response_model=DocumentOut)
def review_document(
    public_id: str,
    payload: ReviewIn,
    admin: AdminUser = Depends(write_guard),
    session: Session = Depends(db_session),
) -> DocumentOut:
    """Safety/专业内容审核：通过后才会进入线上检索范围。"""
    try:
        document = ingestion.review_document(
            session,
            admin,
            document_public_id=public_id,
            approved=payload.approved,
            comment=payload.comment,
        )
        session.commit()
        return _document_out(session, document)
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@router.get("/documents/{public_id}/reviews", response_model=ReviewListOut)
def list_document_reviews(
    public_id: str,
    limit: int = Query(default=20, ge=1, le=100),
    _: AdminUser = Depends(read_guard),
    session: Session = Depends(db_session),
) -> ReviewListOut:
    try:
        document = ingestion.get_document(session, public_id, include_deleted=True)
        rows = ingestion.list_document_reviews(session, document, limit=limit)
        return ReviewListOut(items=[_review_out(row) for row in rows])
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@router.delete("/documents/{public_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document(
    public_id: str,
    _: AdminUser = Depends(write_guard),
    session: Session = Depends(db_session),
) -> None:
    try:
        ingestion.delete_document(session, public_id)
        session.commit()
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@router.post("/documents/{public_id}/reindex", response_model=ReindexOut)
def reindex_document(
    public_id: str,
    _: AdminUser = Depends(write_guard),
    session: Session = Depends(db_session),
) -> ReindexOut:
    try:
        document = ingestion.get_document(session, public_id)
        ingestion.enqueue_reindex(session, document)
        session.commit()
        return ReindexOut(enqueued=1)
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@router.get("/ingestion-jobs/{public_id}", response_model=JobOut)
def get_ingestion_job(
    public_id: str,
    _: AdminUser = Depends(read_guard),
    session: Session = Depends(db_session),
) -> JobOut:
    try:
        return _job_out(session, ingestion.get_job(session, public_id))
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@router.post(
    "/ingestion-jobs/{public_id}/retry",
    response_model=JobOut,
    status_code=status.HTTP_202_ACCEPTED,
)
def retry_ingestion_job(
    public_id: str,
    _: AdminUser = Depends(write_guard),
    session: Session = Depends(db_session),
) -> JobOut:
    try:
        job = ingestion.retry_ingestion_job(session, public_id)
        session.commit()
        job_public_id = job.public_id
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc
    ingestion.dispatch_ingestion(job_public_id)
    session.expire_all()
    return _job_out(session, ingestion.get_job(session, job_public_id))


@router.post("/index/rebuild", response_model=ReindexOut)
def rebuild_index(
    payload: RebuildIn,
    _: AdminUser = Depends(write_guard),
    session: Session = Depends(db_session),
) -> ReindexOut:
    try:
        count = index_sync.enqueue_full_rebuild(
            session,
            knowledge_base_public_id=payload.knowledge_base_id,
            drop_index=payload.drop_index,
        )
        session.commit()
        return ReindexOut(enqueued=count)
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@router.post("/index/reconcile", response_model=ReconcileOut)
def reconcile_index(
    full: bool = Query(default=False),
    _: AdminUser = Depends(write_guard),
    session: Session = Depends(db_session),
) -> ReconcileOut:
    try:
        report = index_sync.reconcile_index(session, full=full)
        session.commit()
        return ReconcileOut(
            versions_checked=report.versions_checked,
            missing_enqueued=report.missing_enqueued,
            stale_deleted=report.stale_deleted,
            chunks_marked_synced=report.chunks_marked_synced,
            orphan_deleted=report.orphan_deleted,
        )
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@router.get("/retrieval-runs", response_model=RetrievalRunListOut)
def list_retrieval_runs(
    quality: RetrievalQuality | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    _: AdminUser = Depends(read_guard),
    session: Session = Depends(db_session),
) -> RetrievalRunListOut:
    runs = retrieval.list_runs(session, limit=limit, quality=quality)
    return RetrievalRunListOut(
        items=[
            RetrievalRunOut(
                id=run.public_id,
                query_hash=run.query_hash,
                query_length=len(run.query_text),
                top_k=run.top_k,
                candidate_count=run.candidate_count,
                result_count=run.result_count,
                quality=run.quality.value,
                quality_reason=run.quality_reason,
                embedding_model=run.embedding_model,
                rerank_model=run.rerank_model,
                latency_ms=run.latency_ms,
                created_at=_iso(run.created_at),
            )
            for run in runs
        ]
    )


@router.get("/evaluations", response_model=EvaluationListOut)
def list_evaluations(
    limit: int = Query(default=20, ge=1, le=100),
    _: AdminUser = Depends(read_guard),
    session: Session = Depends(db_session),
) -> EvaluationListOut:
    rows = evaluation_service.list_evaluations(session, limit=limit)
    return EvaluationListOut(
        items=[
            EvaluationOut(
                id=row.public_id,
                dataset_name=row.dataset_name,
                dataset_version=row.dataset_version,
                k=row.k,
                sample_count=row.sample_count,
                recall_at_k=float(row.recall_at_k),
                mrr=float(row.mrr),
                ndcg_at_k=float(row.ndcg_at_k),
                human_relevance_rate=(
                    float(row.human_relevance_rate)
                    if row.human_relevance_rate is not None
                    else None
                ),
                embedding_model=row.embedding_model,
                rerank_model=row.rerank_model,
                created_at=_iso(row.created_at),
            )
            for row in rows
        ]
    )

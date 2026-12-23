"""Knowledge / RAG ORM 模型（V2.3 §4.5 / §5.2 / §5.3）。

存储职责强制边界：
  - 原始文件本体只存 MinIO；本模块只引用 `file_objects` 与对象键快照；
  - MySQL 保存知识库、文档、版本、Chunk 文本与检索记录（事实源）；
  - Milvus 只保存向量与最小过滤字段，可由 Chunk 内容重建。

版本与索引：
  - `knowledge_documents.published_version` 是唯一可检索版本；
  - 旧版本置 superseded，其向量由 Outbox 异步清理，检索侧仍会按版本回表校验；
  - 删除/下架先在 MySQL 阻断检索，再清理派生索引（不依赖 Milvus 的可见性）。
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.mysql import BIGINT, CHAR, DATETIME, MEDIUMTEXT
from sqlalchemy.orm import Mapped, mapped_column

from mindcare.infrastructure.db.base import Base, IdMixin, TimestampMixin
from mindcare.modules.knowledge.domain.enums import (
    ChunkIndexStatus,
    DocumentStatus,
    DocumentVersionStatus,
    IngestionJobStatus,
    IngestionStage,
    KnowledgeBaseStatus,
    KnowledgeReviewStatus,
    RetrievalQuality,
)


def _enum(py_enum: type, name: str) -> Enum:
    return Enum(
        py_enum,
        name=name,
        native_enum=True,
        values_callable=lambda e: [member.value for member in e],
    )


class KnowledgeBase(IdMixin, TimestampMixin, Base):
    """知识域：检索过滤的授权边界（如「情绪管理」「睡眠」「危机资源」）。"""

    __tablename__ = "knowledge_bases"
    __table_args__ = (
        UniqueConstraint("slug", name="uq_knowledge_bases_slug"),
        Index("ix_knowledge_bases_status", "status"),
    )

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)
    status: Mapped[KnowledgeBaseStatus] = mapped_column(
        _enum(KnowledgeBaseStatus, "knowledge_base_status"),
        nullable=False,
        default=KnowledgeBaseStatus.ACTIVE,
    )
    created_by_admin_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("admin_users.id", ondelete="SET NULL"),
        nullable=True,
    )


class KnowledgeDocument(IdMixin, TimestampMixin, Base):
    """知识文档元数据；文档更新只追加版本，不覆盖历史。"""

    __tablename__ = "knowledge_documents"
    __table_args__ = (
        Index("ix_knowledge_documents_base_status", "knowledge_base_id", "status"),
        Index("ix_knowledge_documents_status_updated", "status", "updated_at"),
        Index("ix_knowledge_documents_review_status", "review_status"),
    )

    knowledge_base_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("knowledge_bases.id", ondelete="CASCADE"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    source_file_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("file_objects.id", ondelete="SET NULL"),
        nullable=True,
    )
    language: Mapped[str] = mapped_column(String(8), nullable=False, default="zh")
    tags: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    # 阶段 6：内容来源与审核（只有 approved 且已发布的文档可被检索）
    source_title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    source_publisher: Mapped[str | None] = mapped_column(String(200), nullable=True)
    source_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    source_published_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    applicable_scope: Mapped[str | None] = mapped_column(String(300), nullable=True)
    copyright_note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    review_status: Mapped[KnowledgeReviewStatus] = mapped_column(
        _enum(KnowledgeReviewStatus, "knowledge_review_status"),
        nullable=False,
        default=KnowledgeReviewStatus.DRAFT,
    )
    reviewed_by_admin_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("admin_users.id", ondelete="SET NULL"),
        nullable=True,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    status: Mapped[DocumentStatus] = mapped_column(
        _enum(DocumentStatus, "knowledge_document_status"),
        nullable=False,
        default=DocumentStatus.DRAFT,
    )
    current_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    published_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)


class KnowledgeDocumentVersion(IdMixin, TimestampMixin, Base):
    """文档版本：解析/分块/索引状态与来源文件快照。"""

    __tablename__ = "knowledge_document_versions"
    __table_args__ = (
        UniqueConstraint(
            "document_id", "version", name="uq_knowledge_document_versions_document_version"
        ),
        Index("ix_knowledge_document_versions_document", "document_id", "version"),
        Index("ix_knowledge_document_versions_status", "status"),
    )

    document_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("knowledge_documents.id", ondelete="CASCADE"),
        nullable=False,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[DocumentVersionStatus] = mapped_column(
        _enum(DocumentVersionStatus, "knowledge_document_version_status"),
        nullable=False,
        default=DocumentVersionStatus.PENDING,
    )
    source_file_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("file_objects.id", ondelete="SET NULL"),
        nullable=True,
    )
    source_bucket: Mapped[str | None] = mapped_column(String(63), nullable=True)
    source_object_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    content_sha256: Mapped[str | None] = mapped_column(CHAR(64), nullable=True)
    mime_type: Mapped[str | None] = mapped_column(String(127), nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(BIGINT(unsigned=True), nullable=True)
    page_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    parser_version: Mapped[str] = mapped_column(String(32), nullable=False, default="parser-v1")
    embedding_model: Mapped[str] = mapped_column(String(64), nullable=False)
    embedding_dim: Mapped[int] = mapped_column(Integer, nullable=False)
    index_status: Mapped[ChunkIndexStatus] = mapped_column(
        _enum(ChunkIndexStatus, "chunk_index_status"),
        nullable=False,
        default=ChunkIndexStatus.PENDING_SYNC,
    )
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)


class KnowledgeChunk(IdMixin, TimestampMixin, Base):
    """Chunk 文本与来源定位；`public_id` 即 Milvus 主键。"""

    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        UniqueConstraint("version_id", "chunk_index", name="uq_knowledge_chunks_version_index"),
        Index("ix_knowledge_chunks_document", "document_id"),
        Index("ix_knowledge_chunks_index_status", "index_status"),
    )

    document_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("knowledge_documents.id", ondelete="CASCADE"),
        nullable=False,
    )
    version_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("knowledge_document_versions.id", ondelete="CASCADE"),
        nullable=False,
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(MEDIUMTEXT, nullable=False)
    content_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    page_from: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_to: Mapped[int | None] = mapped_column(Integer, nullable=True)
    section_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    embedding_model: Mapped[str] = mapped_column(String(64), nullable=False)
    embedding_dim: Mapped[int] = mapped_column(Integer, nullable=False)
    index_status: Mapped[ChunkIndexStatus] = mapped_column(
        _enum(ChunkIndexStatus, "chunk_index_status"),
        nullable=False,
        default=ChunkIndexStatus.PENDING_SYNC,
    )


class KnowledgeIngestionJob(IdMixin, TimestampMixin, Base):
    """摄取任务：解析 -> 分块 -> embedding 校验 -> 发布与登记索引事件。"""

    __tablename__ = "knowledge_ingestion_jobs"
    __table_args__ = (
        Index("ix_knowledge_ingestion_jobs_status_created", "status", "created_at"),
        Index("ix_knowledge_ingestion_jobs_version", "version_id"),
    )

    document_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("knowledge_documents.id", ondelete="CASCADE"),
        nullable=False,
    )
    version_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("knowledge_document_versions.id", ondelete="CASCADE"),
        nullable=False,
    )
    status: Mapped[IngestionJobStatus] = mapped_column(
        _enum(IngestionJobStatus, "knowledge_ingestion_job_status"),
        nullable=False,
        default=IngestionJobStatus.QUEUED,
    )
    stage: Mapped[IngestionStage] = mapped_column(
        _enum(IngestionStage, "knowledge_ingestion_stage"),
        nullable=False,
        default=IngestionStage.QUEUED,
    )
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)


class KnowledgeDocumentReview(IdMixin, TimestampMixin, Base):
    """内容审核记录（阶段 6）：逐次追加，不覆盖历史结论。"""

    __tablename__ = "knowledge_document_reviews"
    __table_args__ = (
        Index("ix_knowledge_document_reviews_document", "document_id", "reviewed_at"),
        Index("ix_knowledge_document_reviews_decision", "decision", "reviewed_at"),
    )

    document_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("knowledge_documents.id", ondelete="CASCADE"),
        nullable=False,
    )
    # 审核针对的内容版本（= 当时的 published_version），便于追溯具体内容
    document_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reviewer_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("admin_users.id", ondelete="SET NULL"),
        nullable=True,
    )
    decision: Mapped[KnowledgeReviewStatus] = mapped_column(
        _enum(KnowledgeReviewStatus, "knowledge_review_decision"), nullable=False
    )
    comment: Mapped[str | None] = mapped_column(String(500), nullable=True)
    reviewed_at: Mapped[datetime] = mapped_column(DATETIME(fsp=3), nullable=False)


class RetrievalRun(IdMixin, Base):
    """一次检索的评估记录：参数、质量与降级原因（不存 Prompt 正文）。"""

    __tablename__ = "retrieval_runs"
    __table_args__ = (
        Index("ix_retrieval_runs_user_created", "user_id", "created_at"),
        Index("ix_retrieval_runs_quality_created", "quality", "created_at"),
    )

    user_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    conversation_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("conversations.id", ondelete="SET NULL"),
        nullable=True,
    )
    message_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("messages.id", ondelete="SET NULL"), nullable=True
    )
    query_text: Mapped[str] = mapped_column(String(500), nullable=False)
    query_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    knowledge_base_ids: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    filters: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    top_k: Mapped[int] = mapped_column(Integer, nullable=False)
    candidate_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    result_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    quality: Mapped[RetrievalQuality] = mapped_column(
        _enum(RetrievalQuality, "retrieval_quality"), nullable=False
    )
    quality_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    embedding_model: Mapped[str] = mapped_column(String(64), nullable=False)
    embedding_dim: Mapped[int] = mapped_column(Integer, nullable=False)
    rerank_model: Mapped[str] = mapped_column(String(64), nullable=False)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    trace_id: Mapped[str | None] = mapped_column(CHAR(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=3), nullable=False, server_default=func.now()
    )


class RetrievalRunItem(IdMixin, Base):
    """检索候选明细：向量分、词面分、重排分与是否进入上下文。"""

    __tablename__ = "retrieval_run_items"
    __table_args__ = (
        UniqueConstraint("run_id", "rank", name="uq_retrieval_run_items_run_rank"),
        Index("ix_retrieval_run_items_chunk", "chunk_id"),
    )

    run_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("retrieval_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    chunk_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("knowledge_chunks.id", ondelete="SET NULL"),
        nullable=True,
    )
    document_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("knowledge_documents.id", ondelete="SET NULL"),
        nullable=True,
    )
    version_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("knowledge_document_versions.id", ondelete="SET NULL"),
        nullable=True,
    )
    rank: Mapped[int] = mapped_column(Integer, nullable=False)
    vector_score: Mapped[Decimal] = mapped_column(Numeric(6, 4), nullable=False, default=0)
    lexical_score: Mapped[Decimal] = mapped_column(Numeric(6, 4), nullable=False, default=0)
    rerank_score: Mapped[Decimal] = mapped_column(Numeric(6, 4), nullable=False, default=0)
    used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=3), nullable=False, server_default=func.now()
    )


class RetrievalEvaluation(IdMixin, TimestampMixin, Base):
    """RAG 评估集运行结果（Recall@K / MRR / nDCG@K + 人工相关性）。"""

    __tablename__ = "retrieval_evaluations"
    __table_args__ = (
        Index("ix_retrieval_evaluations_dataset_created", "dataset_name", "created_at"),
    )

    knowledge_base_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("knowledge_bases.id", ondelete="SET NULL"),
        nullable=True,
    )
    dataset_name: Mapped[str] = mapped_column(String(64), nullable=False)
    dataset_version: Mapped[str] = mapped_column(String(32), nullable=False)
    k: Mapped[int] = mapped_column(Integer, nullable=False)
    sample_count: Mapped[int] = mapped_column(Integer, nullable=False)
    recall_at_k: Mapped[Decimal] = mapped_column(Numeric(6, 4), nullable=False)
    mrr: Mapped[Decimal] = mapped_column(Numeric(6, 4), nullable=False)
    ndcg_at_k: Mapped[Decimal] = mapped_column(Numeric(6, 4), nullable=False)
    human_relevance_rate: Mapped[Decimal | None] = mapped_column(Numeric(6, 4), nullable=True)
    embedding_model: Mapped[str] = mapped_column(String(64), nullable=False)
    rerank_model: Mapped[str] = mapped_column(String(64), nullable=False)
    details_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

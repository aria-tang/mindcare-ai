"""Knowledge / RAG 域枚举（V2.3 §4.5 / §5.3 / 总文档第十三部分阶段 7）。

状态机：
  document: draft -> ingesting -> active -> archived / deleted
                              -> failed
  version : pending -> parsing -> chunking -> embedding -> indexing -> published
                      -> failed；published -> superseded / deleted
  chunk   : pending_sync -> synced -> delete_pending -> deleted

约定：MySQL 是事实源；向量索引只是派生数据，可由文档内容重建。
版本一旦切换，旧版本状态置 superseded，检索只认 document.published_version。
"""

from __future__ import annotations

from enum import StrEnum


class KnowledgeBaseStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


class DocumentStatus(StrEnum):
    DRAFT = "draft"
    INGESTING = "ingesting"
    ACTIVE = "active"
    FAILED = "failed"
    ARCHIVED = "archived"
    DELETED = "deleted"


class DocumentVersionStatus(StrEnum):
    PENDING = "pending"
    PARSING = "parsing"
    CHUNKING = "chunking"
    EMBEDDING = "embedding"
    INDEXING = "indexing"
    PUBLISHED = "published"
    FAILED = "failed"
    SUPERSEDED = "superseded"
    DELETED = "deleted"


class IngestionJobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class IngestionStage(StrEnum):
    QUEUED = "queued"
    PARSING = "parsing"
    CHUNKING = "chunking"
    EMBEDDING = "embedding"
    INDEXING = "indexing"
    PUBLISHING = "publishing"
    DONE = "done"


class ChunkIndexStatus(StrEnum):
    PENDING_SYNC = "pending_sync"
    SYNCED = "synced"
    DELETE_PENDING = "delete_pending"
    DELETED = "deleted"


class KnowledgeReviewStatus(StrEnum):
    """内容审核状态（阶段 6）：只有 approved 且已发布的文档可被检索。

    状态机：draft -> pending -> approved / rejected；新版本发布后必须重新审核。
    """

    DRAFT = "draft"
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class RetrievalQuality(StrEnum):
    """检索质量分级：只有 ok/high 才允许把结果作为引用依据。"""

    NONE = "none"
    LOW = "low"
    OK = "ok"
    HIGH = "high"


# 检索可见性 = 已发布（active）+ 审核通过；两者缺一不可。
RETRIEVABLE_DOCUMENT_STATUSES = (DocumentStatus.ACTIVE,)
RETRIEVABLE_REVIEW_STATUSES = (KnowledgeReviewStatus.APPROVED,)
CITATION_QUALITIES = (RetrievalQuality.OK, RetrievalQuality.HIGH)
TERMINAL_INGESTION_STATUSES = (
    IngestionJobStatus.SUCCEEDED,
    IngestionJobStatus.FAILED,
    IngestionJobStatus.CANCELLED,
)


def allows_citation(quality: RetrievalQuality) -> bool:
    """低质量/无结果一律不得生成引用（§4.5 低质量处理）。"""
    return quality in CITATION_QUALITIES


def quality_level(score: float, *, min_relevance: float, high_relevance: float) -> RetrievalQuality:
    """按 rerank 分数映射质量等级；阈值来自配置，便于评估集调参。"""
    if score >= high_relevance:
        return RetrievalQuality.HIGH
    if score >= min_relevance:
        return RetrievalQuality.OK
    return RetrievalQuality.LOW

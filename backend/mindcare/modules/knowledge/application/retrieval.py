"""知识检索应用服务（V2.3 §4.5 RAG 流程 / 阶段 7 验收）。

链路：
  查询归一化 -> 知识域与版本过滤 -> 向量召回 -> 回表校验（MySQL 权威）
  -> 本地词面重排 -> 质量门限 -> 低质量降级 / 生成带定位的引用。

不可伪造引用的保证：
  - 只有 MySQL 中 `document=active` 且 `version=published=published_version`
    的 Chunk 才可能进入上下文；
  - 质量等级为 none/low 时 citations 为空，调用方不得生成引用；
  - Milvus 不可用时降级为「无检索结果」，不阻塞对话，也不假装有依据。
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from mindcare.ai.bge_m3 import EmbeddingUnavailableError
from mindcare.ai.embeddings import RERANK_MODEL, current_embedding_model, embed_text
from mindcare.core.config import get_settings
from mindcare.core.logging import get_logger
from mindcare.modules.knowledge.domain.enums import (
    RETRIEVABLE_DOCUMENT_STATUSES,
    RETRIEVABLE_REVIEW_STATUSES,
    ChunkIndexStatus,
    DocumentVersionStatus,
    KnowledgeBaseStatus,
    RetrievalQuality,
    allows_citation,
)
from mindcare.modules.knowledge.domain.ranking import (
    RankedCandidate,
    decide_quality,
    rank_candidates,
)
from mindcare.modules.knowledge.infrastructure.models import (
    KnowledgeBase,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeDocumentVersion,
    RetrievalRun,
    RetrievalRunItem,
)
from mindcare.modules.knowledge.infrastructure.vector_store import (
    MilvusKnowledgeIndex,
    VectorIndexError,
)

log = get_logger("knowledge.retrieval")

MAX_QUERY_LENGTH = 500
MAX_SCOPE_EXPRESSION_VERSIONS = 200
MAX_CANDIDATES = 200
SNIPPET_LENGTH = 280
CONTEXT_INSTRUCTION = (
    "以下是从知识库检索到的资料。仅依据资料回答；资料不足时明确说明，"
    "不得编造来源或页码。引用时使用方括号编号（如 [K1]）。"
)


@dataclass(frozen=True)
class Citation:
    rank: int
    marker: str
    chunk_public_id: str
    document_public_id: str
    document_title: str
    knowledge_base_public_id: str
    version: int
    page_from: int | None
    page_to: int | None
    section_path: str | None
    snippet: str
    vector_score: float
    rerank_score: float

    def payload(self, *, message_id: str | None = None) -> dict:
        payload: dict = {
            "rank": self.rank,
            "marker": self.marker,
            "source_type": "knowledge",
            "source_id": self.chunk_public_id,
            "document_id": self.document_public_id,
            "title": self.document_title,
            "knowledge_base_id": self.knowledge_base_public_id,
            "version": self.version,
            "page_from": self.page_from,
            "page_to": self.page_to,
            "section_path": self.section_path,
            "snippet": self.snippet,
            "vector_score": self.vector_score,
            "rerank_score": self.rerank_score,
        }
        if message_id is not None:
            payload["message_id"] = message_id
        return payload


@dataclass(frozen=True)
class RankedHit:
    chunk: KnowledgeChunk
    document: KnowledgeDocument
    version: KnowledgeDocumentVersion
    knowledge_base: KnowledgeBase
    vector_score: float
    lexical_score: float
    rerank_score: float


@dataclass
class RetrievalOutcome:
    quality: RetrievalQuality
    reason: str
    citations: list[Citation] = field(default_factory=list)
    context_block: str | None = None
    candidate_count: int = 0
    latency_ms: int = 0
    run: RetrievalRun | None = None

    @property
    def can_cite(self) -> bool:
        return allows_citation(self.quality) and bool(self.citations)


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _query_hash(query: str) -> str:
    return hashlib.sha256(query.encode("utf-8")).hexdigest()


def _scope(
    session: Session, knowledge_base_public_ids: list[str] | None
) -> tuple[list[KnowledgeBase], dict[str, tuple[KnowledgeDocumentVersion, KnowledgeDocument, KnowledgeBase]]]:
    stmt = (
        select(KnowledgeDocumentVersion, KnowledgeDocument, KnowledgeBase)
        .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeDocumentVersion.document_id)
        .join(KnowledgeBase, KnowledgeBase.id == KnowledgeDocument.knowledge_base_id)
        .where(
            KnowledgeBase.status == KnowledgeBaseStatus.ACTIVE,
            KnowledgeDocument.status.in_(RETRIEVABLE_DOCUMENT_STATUSES),
            KnowledgeDocument.review_status.in_(RETRIEVABLE_REVIEW_STATUSES),
            KnowledgeDocumentVersion.status == DocumentVersionStatus.PUBLISHED,
            KnowledgeDocumentVersion.version == KnowledgeDocument.published_version,
        )
    )
    if knowledge_base_public_ids:
        stmt = stmt.where(KnowledgeBase.public_id.in_(knowledge_base_public_ids))
    rows = session.execute(stmt).all()
    bases: dict[str, KnowledgeBase] = {}
    versions: dict[str, tuple[KnowledgeDocumentVersion, KnowledgeDocument, KnowledgeBase]] = {}
    for version, document, base in rows:
        bases[base.public_id] = base
        versions[version.public_id] = (version, document, base)
    return list(bases.values()), versions


def retrievable_version_public_ids(
    session: Session, knowledge_base_public_ids: list[str] | None = None
) -> set[str]:
    """当前可被检索的版本文档集合（已发布 + 审核通过）。

    供检索门禁测试与运维排查使用：未审核/已下架/已删除的文档不会出现在结果中。
    """
    _, versions = _scope(session, knowledge_base_public_ids)
    return set(versions)


def _milvus_expression(
    versions: dict[str, tuple[KnowledgeDocumentVersion, KnowledgeDocument, KnowledgeBase]],
) -> str:
    version_ids = sorted(versions)
    if len(version_ids) <= MAX_SCOPE_EXPRESSION_VERSIONS:
        joined = ", ".join(f'"{item}"' for item in version_ids)
        return f"version_id in [{joined}]"
    base_ids = sorted({base.public_id for _, _, base in versions.values()})
    joined = ", ".join(f'"{item}"' for item in base_ids)
    return f"knowledge_base_id in [{joined}]"


def search_ranked(
    session: Session,
    *,
    query: str,
    knowledge_base_public_ids: list[str] | None = None,
    top_k: int | None = None,
    store: MilvusKnowledgeIndex | None = None,
) -> tuple[list[RankedHit], int]:
    """返回合法的重排结果与向量候选数；Milvus 失败抛 VectorIndexError。"""
    settings = get_settings()
    normalized = query.strip()[:MAX_QUERY_LENGTH]
    if not normalized:
        return [], 0
    limit = top_k or settings.knowledge_retrieval_top_k
    _, versions = _scope(session, knowledge_base_public_ids)
    if not versions:
        return [], 0

    index = store or MilvusKnowledgeIndex()
    try:
        query_vector = embed_text(normalized, dim=settings.embedding_dim)
    except EmbeddingUnavailableError as exc:
        # 本地模型不可用：显式降级，不伪造引用
        raise VectorIndexError("embedding_unavailable", exc.reason) from exc
    raw_hits = index.search(
        query_vector,
        expression=_milvus_expression(versions),
        limit=min(MAX_CANDIDATES, max(limit * 4, limit + 10)),
    )
    if not raw_hits:
        return [], 0

    chunk_ids = [chunk_id for chunk_id, _ in raw_hits]
    chunks = {
        chunk.public_id: chunk
        for chunk in session.scalars(
            select(KnowledgeChunk).where(KnowledgeChunk.public_id.in_(chunk_ids))
        ).all()
    }
    valid: list[tuple[str, float, str, KnowledgeChunk, KnowledgeDocument, KnowledgeDocumentVersion, KnowledgeBase]] = []
    for chunk_id, score in raw_hits:
        chunk = chunks.get(chunk_id)
        if chunk is None or chunk.index_status == ChunkIndexStatus.DELETED:
            continue
        version = session.get(KnowledgeDocumentVersion, chunk.version_id)
        if version is None:
            continue
        scoped = versions.get(version.public_id)
        if scoped is None:
            continue
        document, base = scoped[1], scoped[2]
        if chunk.document_id != document.id:
            continue
        valid.append((chunk_id, score, chunk.content, chunk, document, version, base))

    ranked = rank_candidates(
        normalized,
        [(chunk_id, score, content) for chunk_id, score, content, *_ in valid],
        vector_weight=settings.knowledge_rerank_vector_weight,
    )
    by_id = {item[0]: item for item in valid}
    hits = [
        RankedHit(
            chunk=by_id[item.chunk_public_id][3],
            document=by_id[item.chunk_public_id][4],
            version=by_id[item.chunk_public_id][5],
            knowledge_base=by_id[item.chunk_public_id][6],
            vector_score=item.vector_score,
            lexical_score=item.lexical_score,
            rerank_score=item.rerank_score,
        )
        for item in ranked
    ]
    return hits, len(raw_hits)


def _build_context(citations: list[Citation]) -> str:
    blocks = [CONTEXT_INSTRUCTION]
    for citation in citations:
        location = []
        if citation.page_from:
            location.append(f"第{citation.page_from}页")
        if citation.section_path:
            location.append(citation.section_path)
        header = f"[{citation.marker}] 《{citation.document_title}》"
        if location:
            header += " · " + " · ".join(location)
        blocks.append(f"{header}\n{citation.snippet}")
    return "\n\n".join(blocks)


def retrieve(
    session: Session,
    *,
    query: str,
    user_id: int | None = None,
    conversation_id: int | None = None,
    knowledge_base_public_ids: list[str] | None = None,
    top_k: int | None = None,
    trace_id: str | None = None,
    persist: bool = True,
    store: MilvusKnowledgeIndex | None = None,
) -> RetrievalOutcome:
    settings = get_settings()
    normalized = query.strip()[:MAX_QUERY_LENGTH]
    started = time.perf_counter()

    quality = RetrievalQuality.NONE
    reason = "empty_query"
    hits: list[RankedHit] = []
    candidate_count = 0
    if normalized:
        try:
            hits, candidate_count = search_ranked(
                session,
                query=normalized,
                knowledge_base_public_ids=knowledge_base_public_ids,
                top_k=top_k,
                store=store,
            )
            if not hits:
                reason = "no_candidates"
            else:
                decision = decide_quality(
                    [
                        RankedCandidate(
                            chunk_public_id=hit.chunk.public_id,
                            vector_score=hit.vector_score,
                            lexical_score=hit.lexical_score,
                            rerank_score=hit.rerank_score,
                        )
                        for hit in hits
                    ],
                    min_relevance=settings.knowledge_min_relevance,
                    high_relevance=settings.knowledge_high_relevance,
                )
                quality, reason = decision.quality, decision.reason
        except VectorIndexError as exc:
            quality = RetrievalQuality.NONE
            reason = "index_unavailable"
            log.warning("knowledge.retrieval.degraded", error_code=exc.code, trace_id=trace_id)

    citations: list[Citation] = []
    if allows_citation(quality):
        for rank, hit in enumerate(hits[: settings.knowledge_context_max_chunks], start=1):
            citations.append(
                Citation(
                    rank=rank,
                    marker=f"K{rank}",
                    chunk_public_id=hit.chunk.public_id,
                    document_public_id=hit.document.public_id,
                    document_title=hit.document.title,
                    knowledge_base_public_id=hit.knowledge_base.public_id,
                    version=hit.version.version,
                    page_from=hit.chunk.page_from,
                    page_to=hit.chunk.page_to,
                    section_path=hit.chunk.section_path,
                    snippet=hit.chunk.content[:SNIPPET_LENGTH],
                    vector_score=hit.vector_score,
                    rerank_score=hit.rerank_score,
                )
            )
    latency_ms = int((time.perf_counter() - started) * 1000)
    run = None
    if persist:
        run = _persist_run(
            session,
            query=normalized,
            user_id=user_id,
            conversation_id=conversation_id,
            knowledge_base_public_ids=knowledge_base_public_ids,
            top_k=top_k or settings.knowledge_retrieval_top_k,
            candidate_count=candidate_count,
            quality=quality,
            reason=reason,
            latency_ms=latency_ms,
            trace_id=trace_id,
            hits=hits,
            citations=citations,
        )
    return RetrievalOutcome(
        quality=quality,
        reason=reason,
        citations=citations,
        context_block=_build_context(citations) if citations else None,
        candidate_count=candidate_count,
        latency_ms=latency_ms,
        run=run,
    )


def _persist_run(
    session: Session,
    *,
    query: str,
    user_id: int | None,
    conversation_id: int | None,
    knowledge_base_public_ids: list[str] | None,
    top_k: int,
    candidate_count: int,
    quality: RetrievalQuality,
    reason: str,
    latency_ms: int,
    trace_id: str | None,
    hits: list[RankedHit],
    citations: list[Citation],
) -> RetrievalRun:
    settings = get_settings()
    run = RetrievalRun(
        user_id=user_id,
        conversation_id=conversation_id,
        query_text=query,
        query_hash=_query_hash(query),
        knowledge_base_ids=knowledge_base_public_ids,
        filters={"top_k": top_k},
        top_k=top_k,
        candidate_count=candidate_count,
        result_count=len(citations),
        quality=quality,
        quality_reason=reason,
        embedding_model=current_embedding_model(),
        embedding_dim=settings.embedding_dim,
        rerank_model=RERANK_MODEL,
        latency_ms=latency_ms,
        trace_id=trace_id,
    )
    session.add(run)
    session.flush()
    cited = {citation.chunk_public_id for citation in citations}
    for rank, hit in enumerate(hits[:top_k], start=1):
        session.add(
            RetrievalRunItem(
                run_id=run.id,
                chunk_id=hit.chunk.id,
                document_id=hit.document.id,
                version_id=hit.version.id,
                rank=rank,
                vector_score=Decimal(str(hit.vector_score)),
                lexical_score=Decimal(str(hit.lexical_score)),
                rerank_score=Decimal(str(hit.rerank_score)),
                used=hit.chunk.public_id in cited,
            )
        )
    return run


def attach_run_to_message(session: Session, outcome: RetrievalOutcome, message_id: int) -> None:
    """回复消息落库后回填 retrieval_runs.message_id（引用可追溯）。"""
    if outcome.run is not None:
        outcome.run.message_id = message_id
        session.flush()


def attach_run_by_public_id(
    session: Session, run_public_id: str | None, message_id: int
) -> None:
    """按检索记录 public_id 回填 message_id。

    图执行把检索结果序列化进 Checkpoint，跨节点/跨进程不再持有 ORM 对象，
    因此回复消息落库后用 public_id 反查回填。
    """
    if not run_public_id:
        return
    run = session.scalar(select(RetrievalRun).where(RetrievalRun.public_id == run_public_id))
    if run is not None:
        run.message_id = message_id
        session.flush()


def list_runs(
    session: Session, *, limit: int = 50, quality: RetrievalQuality | None = None
) -> list[RetrievalRun]:
    stmt = select(RetrievalRun)
    if quality is not None:
        stmt = stmt.where(RetrievalRun.quality == quality)
    stmt = stmt.order_by(RetrievalRun.created_at.desc(), RetrievalRun.id.desc()).limit(limit)
    return list(session.scalars(stmt).all())

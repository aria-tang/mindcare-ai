"""RAG 评估应用服务（阶段 7 验收：Recall@K / MRR / nDCG@K）。

评估集为人工标注的 `(query, relevant_documents)` 样本；本服务把真实检索结果
映射为文档标题序列，复用 `domain.evaluation` 的指标实现，并可选落库
`retrieval_evaluations` 供对比不同 embedding / 阈值版本。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from mindcare.ai.embeddings import RERANK_MODEL, current_embedding_model
from mindcare.core.config import get_settings
from mindcare.modules.knowledge.application import retrieval
from mindcare.modules.knowledge.domain.evaluation import EvalMetrics, EvalSample, evaluate
from mindcare.modules.knowledge.infrastructure.models import RetrievalEvaluation


@dataclass(frozen=True)
class EvalDocument:
    title: str
    content: str


@dataclass(frozen=True)
class EvalQuery:
    query: str
    relevant_documents: list[str]
    human_top1_relevant: bool | None = None


@dataclass(frozen=True)
class EvalDataset:
    name: str
    version: str
    documents: list[EvalDocument]
    queries: list[EvalQuery]

    def samples(self) -> list[EvalSample]:
        return [
            EvalSample(
                query=item.query,
                relevant_ids=item.relevant_documents,
                human_top1_relevant=item.human_top1_relevant,
            )
            for item in self.queries
        ]


def load_dataset(path: str | Path) -> EvalDataset:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    return EvalDataset(
        name=payload["name"],
        version=str(payload["version"]),
        documents=[
            EvalDocument(title=item["title"], content=item["content"])
            for item in payload["documents"]
        ],
        queries=[
            EvalQuery(
                query=item["query"],
                relevant_documents=list(item["relevant_documents"]),
                human_top1_relevant=item.get("human_top1_relevant"),
            )
            for item in payload["queries"]
        ],
    )


def _document_titles(
    session: Session,
    query: str,
    *,
    knowledge_base_public_ids: list[str] | None,
    k: int,
) -> list[str]:
    hits, _ = retrieval.search_ranked(
        session,
        query=query,
        knowledge_base_public_ids=knowledge_base_public_ids,
        top_k=k,
    )
    titles: list[str] = []
    for hit in hits:
        if hit.document.title not in titles:
            titles.append(hit.document.title)
        if len(titles) >= k:
            break
    return titles


def evaluate_live(
    session: Session,
    dataset: EvalDataset,
    *,
    k: int = 3,
    knowledge_base_public_ids: list[str] | None = None,
    persist: bool = True,
) -> tuple[EvalMetrics, RetrievalEvaluation | None]:
    """在线评估：真实走 Milvus + MySQL 校验 + 重排，再计算指标。"""
    metrics = evaluate(
        dataset.samples(),
        lambda query: _document_titles(
            session, query, knowledge_base_public_ids=knowledge_base_public_ids, k=k
        ),
        k=k,
    )
    if not persist:
        return metrics, None
    settings = get_settings()
    row = RetrievalEvaluation(
        dataset_name=dataset.name,
        dataset_version=dataset.version,
        k=metrics.k,
        sample_count=metrics.sample_count,
        recall_at_k=Decimal(str(metrics.recall_at_k)),
        mrr=Decimal(str(metrics.mrr)),
        ndcg_at_k=Decimal(str(metrics.ndcg_at_k)),
        human_relevance_rate=(
            Decimal(str(metrics.human_relevance_rate))
            if metrics.human_relevance_rate is not None
            else None
        ),
        embedding_model=current_embedding_model(),
        rerank_model=RERANK_MODEL,
        details_json={
            "knowledge_base_ids": knowledge_base_public_ids,
            "min_relevance": settings.knowledge_min_relevance,
            "high_relevance": settings.knowledge_high_relevance,
            "vector_weight": settings.knowledge_rerank_vector_weight,
        },
    )
    session.add(row)
    session.flush()
    return metrics, row


def list_evaluations(session: Session, *, limit: int = 20) -> list[RetrievalEvaluation]:
    return list(
        session.scalars(
            select(RetrievalEvaluation)
            .order_by(RetrievalEvaluation.created_at.desc(), RetrievalEvaluation.id.desc())
            .limit(limit)
        ).all()
    )

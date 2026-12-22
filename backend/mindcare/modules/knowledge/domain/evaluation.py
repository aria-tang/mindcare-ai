"""RAG 检索评估指标（V2.3 阶段 7 验收：Recall@K、MRR / nDCG）。

评估集为人工标注（`relevant_ids` 即人工判定相关的结果集合），
检索器以 `retrieve(query) -> ranked_ids` 注入，因此同一套指标既能跑
离线性评估（本地 embedding），也能跑真实 Milvus 检索。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class EvalSample:
    query: str
    relevant_ids: list[str]
    # 人工对 top1 的相关性判定；None 表示未标注，不计入 human_relevance_rate
    human_top1_relevant: bool | None = None


@dataclass(frozen=True)
class EvalMetrics:
    k: int
    sample_count: int
    recall_at_k: float
    mrr: float
    ndcg_at_k: float
    human_relevance_rate: float | None


def recall_at_k(retrieved: Iterable[str], relevant: Iterable[str], k: int) -> float:
    relevant_set = {item for item in relevant}
    if not relevant_set:
        return 0.0
    hits = len(relevant_set.intersection(list(retrieved)[:k]))
    return hits / len(relevant_set)


def reciprocal_rank(retrieved: Iterable[str], relevant: Iterable[str]) -> float:
    relevant_set = {item for item in relevant}
    for rank, item in enumerate(retrieved, start=1):
        if item in relevant_set:
            return 1.0 / rank
    return 0.0


def ndcg_at_k(retrieved: Iterable[str], relevant: Iterable[str], k: int) -> float:
    """二值增益 nDCG@K（评估集未提供分级相关性时的标准做法）。"""
    relevant_set = {item for item in relevant}
    if not relevant_set:
        return 0.0
    ranked = list(retrieved)[:k]
    dcg = sum(
        1.0 / math.log2(rank + 1)
        for rank, item in enumerate(ranked, start=1)
        if item in relevant_set
    )
    ideal_hits = min(len(relevant_set), k)
    idcg = sum(1.0 / math.log2(rank + 1) for rank in range(1, ideal_hits + 1))
    return dcg / idcg if idcg else 0.0


def evaluate(
    samples: list[EvalSample],
    retrieve: Callable[[str], list[str]],
    *,
    k: int,
) -> EvalMetrics:
    if k <= 0:
        raise ValueError("k 必须为正数")
    if not samples:
        raise ValueError("评估集不能为空")

    recalls: list[float] = []
    rrs: list[float] = []
    ndcgs: list[float] = []
    human: list[bool] = []
    for sample in samples:
        ranked = retrieve(sample.query)
        recalls.append(recall_at_k(ranked, sample.relevant_ids, k))
        rrs.append(reciprocal_rank(ranked, sample.relevant_ids))
        ndcgs.append(ndcg_at_k(ranked, sample.relevant_ids, k))
        if sample.human_top1_relevant is not None:
            human.append(sample.human_top1_relevant)

    return EvalMetrics(
        k=k,
        sample_count=len(samples),
        recall_at_k=round(sum(recalls) / len(recalls), 4),
        mrr=round(sum(rrs) / len(rrs), 4),
        ndcg_at_k=round(sum(ndcgs) / len(ndcgs), 4),
        human_relevance_rate=round(sum(1 for item in human if item) / len(human), 4)
        if human
        else None,
    )

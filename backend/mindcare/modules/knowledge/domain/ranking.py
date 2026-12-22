"""检索重排与质量门限（V2.3 §4.5 RAG 流程：候选融合 -> Rerank -> 质量评估 -> 降级）。

本地词面重排（ADR-024）：
  - 向量分来自 Milvus 余弦相似度（已归一化到 [0, 1] 近似区间）；
  - 词面分 = 查询 token 在 Chunk 中的覆盖率与命中强度；
  - 加权融合后按阈值分级，低质量不允许生成引用。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from mindcare.ai.embeddings import RERANK_MODEL, tokenize
from mindcare.modules.knowledge.domain.enums import RetrievalQuality, quality_level

DEFAULT_VECTOR_WEIGHT = 0.6
WEAK_LEXICAL_THRESHOLD = 0.2


@dataclass(frozen=True)
class RankedCandidate:
    chunk_public_id: str
    vector_score: float
    lexical_score: float
    rerank_score: float


def lexical_score(query_tokens: list[str], text: str) -> float:
    """查询词在文本中的覆盖情况，输出 [0, 1]。"""
    unique = {token for token in query_tokens if token}
    if not unique:
        return 0.0
    document_counts = Counter(tokenize(text))
    if not document_counts:
        return 0.0
    hits = sum(1 for token in unique if token in document_counts)
    coverage = hits / len(unique)
    # 二元组/单字会被重复统计，用命中强度做轻微加权，避免覆盖率饱和后无法区分
    strength = min(1.0, hits / max(1, min(len(unique), 6)))
    return round(min(1.0, 0.8 * coverage + 0.2 * strength), 6)


def fused_score(
    vector_score: float, lexical: float, *, vector_weight: float = DEFAULT_VECTOR_WEIGHT
) -> float:
    weight = min(1.0, max(0.0, vector_weight))
    cosine = min(1.0, max(0.0, vector_score))
    return round(weight * cosine + (1.0 - weight) * max(0.0, min(1.0, lexical)), 6)


def rank_candidates(
    query: str,
    candidates: list[tuple[str, float, str]],
    *,
    vector_weight: float = DEFAULT_VECTOR_WEIGHT,
) -> list[RankedCandidate]:
    """`candidates` 为 (chunk_public_id, vector_score, content)。"""
    tokens = tokenize(query)
    ranked: list[RankedCandidate] = []
    for chunk_id, vector_score, content in candidates:
        lexical = lexical_score(tokens, content)
        ranked.append(
            RankedCandidate(
                chunk_public_id=chunk_id,
                vector_score=round(max(0.0, min(1.0, vector_score)), 6),
                lexical_score=lexical,
                rerank_score=fused_score(vector_score, lexical, vector_weight=vector_weight),
            )
        )
    ranked.sort(key=lambda item: (item.rerank_score, item.vector_score), reverse=True)
    return ranked


@dataclass(frozen=True)
class QualityDecision:
    quality: RetrievalQuality
    reason: str


def decide_quality(
    ranked: list[RankedCandidate],
    *,
    min_relevance: float,
    high_relevance: float,
) -> QualityDecision:
    """无结果/低质量必须可解释：原因码写入 retrieval_runs，便于评估与调参。"""
    if not ranked:
        return QualityDecision(RetrievalQuality.NONE, "no_candidates")
    top = ranked[0]
    if top.lexical_score < WEAK_LEXICAL_THRESHOLD:
        return QualityDecision(RetrievalQuality.LOW, "weak_lexical_match")
    if top.rerank_score < min_relevance:
        return QualityDecision(RetrievalQuality.LOW, "below_threshold")
    quality = quality_level(
        top.rerank_score, min_relevance=min_relevance, high_relevance=high_relevance
    )
    reason = "high_relevance" if quality == RetrievalQuality.HIGH else "matched"
    return QualityDecision(quality, reason)


__all__ = [
    "DEFAULT_VECTOR_WEIGHT",
    "RERANK_MODEL",
    "QualityDecision",
    "RankedCandidate",
    "decide_quality",
    "fused_score",
    "lexical_score",
    "rank_candidates",
]

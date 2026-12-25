"""长期记忆向量召回（Milvus 只负责召回，不承担事实判定）。

约束：
  - 只接受当前用户维度的检索，过滤表达式固定带 `user_id`；
  - Embedding 或 Milvus 不可用时返回 `degraded=True`，由调用方降级为关键词检索，
    绝不跳过权限检查、也不伪造结果；
  - 返回的只是「记忆 ID + 余弦相似度」，命中结果必须回 MySQL 回查后才能使用。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from mindcare.ai.bge_m3 import EmbeddingUnavailableError
from mindcare.ai.embeddings import embed_text
from mindcare.core.config import get_settings
from mindcare.core.logging import get_logger
from mindcare.modules.knowledge.infrastructure.vector_store import (
    MilvusKnowledgeIndex,
    VectorIndexError,
)

log = get_logger("memory.vector_retriever")

MAX_QUERY_LENGTH = 500


@dataclass(frozen=True)
class VectorHit:
    memory_public_id: str
    score: float


@dataclass(frozen=True)
class VectorRecall:
    hits: list[VectorHit] = field(default_factory=list)
    degraded: bool = False
    reason: str | None = None
    latency_ms: int = 0


def recall(
    *,
    user_id: int,
    query: str,
    limit: int | None = None,
    store: MilvusKnowledgeIndex | None = None,
) -> VectorRecall:
    """向量召回：返回当前用户的记忆 ID 与相似度；失败显式降级。"""
    settings = get_settings()
    text = (query or "").strip()[:MAX_QUERY_LENGTH]
    if not text or not settings.memory_hybrid_enabled:
        return VectorRecall(reason="vector_disabled" if text else "empty_query")

    started = time.perf_counter()
    try:
        vector = embed_text(text, dim=settings.embedding_dim)
    except EmbeddingUnavailableError:
        return VectorRecall(
            degraded=True,
            reason="embedding_unavailable",
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
    except Exception as exc:  # noqa: BLE001 - Embedding 故障一律降级，不阻断对话
        log.warning("memory.vector.embedding_failed", error_type=type(exc).__name__)
        return VectorRecall(degraded=True, reason="embedding_failed")

    index = store or MilvusKnowledgeIndex()
    try:
        raw_hits = index.search_memories(
            vector,
            user_id=str(user_id),
            limit=max(1, limit or settings.memory_vector_top_k),
        )
    except VectorIndexError as exc:
        log.warning("memory.vector.degraded", error_code=exc.code)
        return VectorRecall(
            degraded=True,
            reason=exc.code,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
    except Exception as exc:  # noqa: BLE001 - 未预期异常同样降级
        log.warning("memory.vector.failed", error_type=type(exc).__name__)
        return VectorRecall(degraded=True, reason="vector_failed")

    hits = [
        VectorHit(memory_public_id=memory_id, score=round(min(1.0, max(0.0, score)), 6))
        for memory_id, score in raw_hits
        if memory_id
    ]
    return VectorRecall(
        hits=hits,
        degraded=False,
        reason=None,
        latency_ms=int((time.perf_counter() - started) * 1000),
    )


__all__ = ["VectorHit", "VectorRecall", "recall"]

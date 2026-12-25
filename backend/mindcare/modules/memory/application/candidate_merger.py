"""关键词与向量候选合并去重（按 Memory public_id 唯一）。

合并只做「同一记忆取两路最高分」，不做事实判定：
  - 关键词候选来自 MySQL（已按 user_id 与状态过滤）；
  - 向量候选必须先回查 MySQL 才有 Memory 对象，回查不到的一律丢弃
    （Milvus 残留向量不得注入）。
"""

from __future__ import annotations

from dataclasses import dataclass

from mindcare.modules.memory.infrastructure.models import Memory

MATCHED_KEYWORD = "keyword"
MATCHED_VECTOR = "vector"
MATCHED_BOTH = "both"


@dataclass(frozen=True)
class MemoryCandidate:
    memory: Memory
    keyword_score: float
    vector_score: float
    matched_by: str


def merge(
    keyword_scores: dict[str, float],
    vector_scores: dict[str, float],
    memories: dict[str, Memory],
) -> list[MemoryCandidate]:
    """合并两路候选：缺失的一路按 0 计分，重复 ID 只保留一条。"""
    candidates: list[MemoryCandidate] = []
    for memory_id in dict.fromkeys([*keyword_scores, *vector_scores]):
        memory = memories.get(memory_id)
        if memory is None:
            # 向量命中但 MySQL 回查不到：已删除/越权/脏索引，直接丢弃
            continue
        keyword_score = min(1.0, max(0.0, keyword_scores.get(memory_id, 0.0)))
        vector_score = min(1.0, max(0.0, vector_scores.get(memory_id, 0.0)))
        if keyword_score > 0 and vector_score > 0:
            matched_by = MATCHED_BOTH
        elif vector_score > 0:
            matched_by = MATCHED_VECTOR
        else:
            matched_by = MATCHED_KEYWORD
        candidates.append(
            MemoryCandidate(
                memory=memory,
                keyword_score=round(keyword_score, 6),
                vector_score=round(vector_score, 6),
                matched_by=matched_by,
            )
        )
    return candidates


__all__ = [
    "MATCHED_BOTH",
    "MATCHED_KEYWORD",
    "MATCHED_VECTOR",
    "MemoryCandidate",
    "merge",
]

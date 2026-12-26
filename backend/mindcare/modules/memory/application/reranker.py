"""记忆相关性评分与分级（初始实验参数，评估集就绪后继续校准）。

score = 0.35 × keyword + 0.50 × vector + 0.10 × type + 0.05 × freshness
（向量信号缺失时按剩余权重归一化，避免降级后分数被 0.50 上限压死）

  - keyword：查询词面与记忆正文（含来源证据摘录）的匹配度（字符覆盖 + 关键词命中）；
  - vector：Milvus 余弦相似度（已夹到 [0, 1]）；
  - type：记忆分类先验（偏好/目标通常是稳定的长期背景）；
  - freshness：距最近确认时间的指数衰减，越久越不确定；
  - 证据门槛：两路信号都偏弱时直接丢弃，避免 type/freshness 基线把无关记忆
    推进 Prompt；
  - 分级：>= high 高相关注入；>= cautious 谨慎注入；其余丢弃。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime

from mindcare.core.config import get_settings
from mindcare.modules.memory.application.candidate_merger import MemoryCandidate
from mindcare.modules.memory.domain import policy
from mindcare.modules.memory.domain.enums import MemoryType
from mindcare.modules.memory.infrastructure.models import Memory

TIER_HIGH = "high"
TIER_CAUTIOUS = "cautious"
TIER_DROPPED = "dropped"

# 分类先验：偏好/目标更可能长期有效，居住/关系信息变化更快
TYPE_PRIORS: dict[MemoryType, float] = {
    MemoryType.PREFERENCE: 1.0,
    MemoryType.GOAL: 0.9,
    MemoryType.RELATIONSHIP: 0.8,
    MemoryType.CONTEXT: 0.7,
}
DEFAULT_TYPE_PRIOR = 0.5

_CJK = re.compile(r"[\u4e00-\u9fff]")


@dataclass(frozen=True)
class RankedMemory:
    memory: Memory
    keyword_score: float
    vector_score: float
    type_score: float
    freshness_score: float
    score: float
    tier: str
    matched_by: str

    @property
    def injected(self) -> bool:
        return self.tier != TIER_DROPPED


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def lexical_score(query: str, content: str) -> float:
    """查询词面匹配度：CJK 字符覆盖率为主，关键词命中率为辅，输出 [0, 1]。"""
    normalized_query = policy.normalize(query)
    normalized_content = policy.normalize(content)
    if not normalized_query or not normalized_content:
        return 0.0
    chars = [
        char for char in normalized_query if _CJK.match(char) or char.isalnum()
    ]
    if not chars:
        return 0.0
    coverage = sum(1 for char in chars if char in normalized_content) / len(chars)
    tokens = policy.keywords(query)
    hit_ratio = (
        sum(1 for token in tokens if token in normalized_content) / len(tokens)
        if tokens
        else 0.0
    )
    return round(min(1.0, 0.7 * coverage + 0.3 * hit_ratio), 6)


def freshness_score(
    memory: Memory, *, now: datetime, half_life_days: int
) -> float:
    anchor = memory.last_confirmed_at or memory.created_at or memory.updated_at
    if anchor is None or half_life_days <= 0:
        return 1.0
    age_days = max(0.0, (now - anchor).total_seconds() / 86400)
    return round(0.5 ** (age_days / half_life_days), 6)


def type_score(memory: Memory) -> float:
    return TYPE_PRIORS.get(memory.memory_type, DEFAULT_TYPE_PRIOR)


def score_of(candidate: MemoryCandidate, *, now: datetime) -> RankedMemory:
    settings = get_settings()
    type_value = type_score(candidate.memory)
    freshness_value = freshness_score(
        candidate.memory, now=now, half_life_days=settings.memory_freshness_half_life_days
    )
    # 向量信号缺失（Milvus/Embedding 不可用或记忆尚未建索引）时不参与融合，
    # 权重在剩余信号上归一化：否则关键词单路上限只有 0.35，降级时的真实召回
    # 会被门限直接丢弃，表现为「明明有共同说法却永远想不起来」。
    weighted: list[tuple[float, float]] = [
        (settings.memory_score_weight_keyword, candidate.keyword_score)
    ]
    if candidate.vector_score > 0.0:
        weighted.append((settings.memory_score_weight_vector, candidate.vector_score))
    weighted.append((settings.memory_score_weight_type, type_value))
    weighted.append((settings.memory_score_weight_freshness, freshness_value))
    total_weight = sum(weight for weight, _ in weighted) or 1.0
    score = sum(weight * value for weight, value in weighted) / total_weight
    strong = (
        candidate.keyword_score >= settings.memory_strong_keyword_threshold
        or candidate.vector_score >= settings.memory_strong_vector_threshold
    )
    if not strong:
        tier = TIER_DROPPED
    elif score >= settings.memory_inject_high_threshold:
        tier = TIER_HIGH
    elif score >= settings.memory_inject_cautious_threshold:
        tier = TIER_CAUTIOUS
    else:
        tier = TIER_DROPPED
    return RankedMemory(
        memory=candidate.memory,
        keyword_score=candidate.keyword_score,
        vector_score=candidate.vector_score,
        type_score=type_value,
        freshness_score=freshness_value,
        score=round(score, 6),
        tier=tier,
        matched_by=candidate.matched_by,
    )


def rank(
    candidates: list[MemoryCandidate], *, now: datetime | None = None
) -> list[RankedMemory]:
    """按综合分降序返回（含 dropped，便于 Trace 解释丢弃原因）。"""
    clock = now or utcnow()
    ranked = [score_of(candidate, now=clock) for candidate in candidates]
    ranked.sort(key=lambda item: (item.score, item.vector_score), reverse=True)
    return ranked


__all__ = [
    "DEFAULT_TYPE_PRIOR",
    "TIER_CAUTIOUS",
    "TIER_DROPPED",
    "TIER_HIGH",
    "TYPE_PRIORS",
    "RankedMemory",
    "freshness_score",
    "lexical_score",
    "rank",
    "score_of",
    "type_score",
]

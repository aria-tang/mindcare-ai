"""本地 Embedding 与词面工具。

默认走本地 **BGE-M3 dense**（Phase 2，`ai/bge_m3.py`）；`local-hash-v1` 保留为
确定性哈希词袋实现，仅供离线单测与回退验证，不再作为真实环境默认模型。

  - 哈希实现：ASCII 词 + CJK 单字 + CJK 二元组，blake2b 稳定哈希，1+log(tf) 加权后 L2 归一化；
  - BGE-M3：本地推理，维度由模型输出校验（当前 1024），失败降级为 unavailable。

向量只是 MySQL 事实的派生索引，可随时由 Chunk 文本重建。
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter

from mindcare.ai import bge_m3
from mindcare.core.config import get_settings

# 哈希回退实现（离线/单测）
HASH_EMBEDDING_MODEL = "local-hash-v1"
HASH_EMBEDDING_DIM = 256
RERANK_MODEL = "local-lexical-v1"

_CJK = re.compile(r"[\u4e00-\u9fff]")
_WORD = re.compile(r"[a-z0-9_]+")


def current_embedding_model() -> str:
    return get_settings().embedding_model


def current_embedding_dim() -> int:
    return get_settings().embedding_dim


def tokenize(text: str) -> list[str]:
    """返回用于哈希与词面打分的 token 序列（保留重复，便于统计 tf）。"""
    lowered = (text or "").lower()
    words = _WORD.findall(lowered)
    chars = _CJK.findall(lowered)
    bigrams = [first + second for first, second in zip(chars, chars[1:], strict=False)]
    return words + chars + bigrams


def _hash_vector(token: str, dim: int) -> tuple[int, float]:
    digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
    index = int.from_bytes(digest[:4], "big") % dim
    sign = 1.0 if digest[4] & 1 else -1.0
    return index, sign


def hash_embed_text(text: str, *, dim: int = HASH_EMBEDDING_DIM) -> list[float]:
    """确定性哈希向量；空文本返回全零向量（检索侧会直接判为无结果）。"""
    if dim <= 0:
        raise ValueError("embedding 维度必须为正数")
    counts = Counter(tokenize(text))
    vector = [0.0] * dim
    for token, count in counts.items():
        index, sign = _hash_vector(token, dim)
        vector[index] += sign * (1.0 + math.log(count))
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0.0:
        return vector
    return [value / norm for value in vector]


def hash_embed_texts(texts: list[str], *, dim: int = HASH_EMBEDDING_DIM) -> list[list[float]]:
    return [hash_embed_text(text, dim=dim) for text in texts]


def embed_text(text: str, *, dim: int | None = None) -> list[float]:
    """单条文本向量；`dim` 用于校验历史数据维度（默认取配置维度）。"""
    if current_embedding_model() == HASH_EMBEDDING_MODEL:
        return hash_embed_text(text, dim=dim or HASH_EMBEDDING_DIM)
    return embed_texts([text], dim=dim)[0]


def embed_texts(texts: list[str], *, dim: int | None = None) -> list[list[float]]:
    """批量文本向量；BGE-M3 走批处理，哈希回退逐条计算。"""
    if current_embedding_model() == HASH_EMBEDDING_MODEL:
        return hash_embed_texts(texts, dim=dim or HASH_EMBEDDING_DIM)
    return bge_m3.encode_dense(texts, expected_dim=dim or current_embedding_dim())


def cosine(left: list[float], right: list[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    return float(sum(a * b for a, b in zip(left, right, strict=True)))

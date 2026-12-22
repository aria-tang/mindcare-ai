"""本地确定性 Embedding 与词面工具（ADR-023）。

开发期硬约束：不调用外部 embedding 服务（沿用 ADR-019 的数据本地化红线）。
因此这里实现**确定性哈希词袋向量**：

  - 分词：ASCII 词 + CJK 单字 + CJK 二元组；
  - 哈希：blake2b（跨进程稳定，禁用 Python 内置 hash 的随机化）；
  - 加权：1 + log(tf)，再 L2 归一化，余弦相似度即点积。

它不是语义模型：同义改写召回有限，但可完全离线复现，且向量能由 Chunk 文本
重建（Milvus 只是派生索引）。替换为真实 embedding 服务时，只需实现同名
`embed_text`/`embed_texts` 并升级 `EMBEDDING_MODEL` 版本号。
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter

EMBEDDING_MODEL = "local-hash-v1"
EMBEDDING_DIM = 256
RERANK_MODEL = "local-lexical-v1"

_CJK = re.compile(r"[\u4e00-\u9fff]")
_WORD = re.compile(r"[a-z0-9_]+")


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


def embed_text(text: str, *, dim: int = EMBEDDING_DIM) -> list[float]:
    """确定性文本向量；空文本返回全零向量（检索侧会直接判为无结果）。"""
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


def embed_texts(texts: list[str], *, dim: int = EMBEDDING_DIM) -> list[list[float]]:
    return [embed_text(text, dim=dim) for text in texts]


def cosine(left: list[float], right: list[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    return float(sum(a * b for a, b in zip(left, right, strict=True)))

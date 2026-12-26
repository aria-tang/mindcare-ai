"""Memory 领域策略 v0：候选提取、敏感性识别、冲突判定（V2.3 §4.4 / §4.6）。

开发期约束（ADR-021）：
  - Extractor 为本地确定性规则，不调用外部模型（数据本地化红线）；
  - 只从用户自有陈述提取，助手输出不参与提取，模型推断不得成为用户事实；
  - 规则阈值与词表须由产品与隐私评审后替换为可配置版本。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from mindcare.modules.memory.domain.enums import (
    MemorySensitivity,
    MemorySourceType,
    MemoryType,
)

MEMORY_POLICY_VERSION = "memory-policy-2026.12-v0"

# 冲突判定：同一分类下字符二元组 Jaccard 相似度达到该阈值视为同一条记忆
CONFLICT_SIMILARITY_THRESHOLD = 0.6
# 单条记忆正文上限（API 与 DDL 一致）
MAX_MEMORY_CONTENT_LENGTH = 200

_SENTENCE_SPLIT = re.compile(r"[。！？!?；;\n]+")
_SPACE = re.compile(r"\s+")
_CJK = re.compile(r"[\u4e00-\u9fff]")

# 主语与谓语之间常插入时间/程度副词（"我最近喜欢…""我很喜欢…"），
# 只写死「我喜欢」会漏掉绝大多数真实表达，因此单独抽出来做可选片段。
_LEAD_ADVERBS = r"(?:最近|现在|目前|平时|一直|以前|后来|这阵子)?"
_DEGREE_ADVERBS = r"(?:很|更|最|比较|挺|蛮|真的|特别|超|有点儿)?"
_OBJECT = r"(?P<obj>[^，,。！？!?；;\n]{2,40})"

# 提取规则：只命中用户明确的第一人称陈述
_EXTRACTION_RULES: tuple[tuple[MemoryType, re.Pattern[str], str], ...] = (
    (
        MemoryType.PREFERENCE,
        re.compile(r"我" + _LEAD_ADVERBS + _DEGREE_ADVERBS + r"喜欢" + _OBJECT),
        "用户喜欢{obj}",
    ),
    (
        MemoryType.PREFERENCE,
        re.compile(r"我" + _LEAD_ADVERBS + r"(?:不喜欢|讨厌|受不了)" + _OBJECT),
        "用户不喜欢{obj}",
    ),
    (
        MemoryType.PREFERENCE,
        re.compile(r"我" + _LEAD_ADVERBS + r"(?:习惯|通常|总是)" + _OBJECT),
        "用户习惯{obj}",
    ),
    (
        MemoryType.GOAL,
        re.compile(r"(?:我的目标|我计划|我打算)(?:是)?(?P<obj>[^，,。！？!?；;\n]{2,40})"),
        "用户目标：{obj}",
    ),
    (
        MemoryType.CONTEXT,
        re.compile(r"我(?:住在|居住在|搬到)(?P<obj>[^，,。！？!?；;\n]{2,30})"),
        "用户居住情况：{obj}",
    ),
    (
        MemoryType.RELATIONSHIP,
        re.compile(
            r"我的(?P<obj>(?:妈妈|爸爸|母亲|父亲|伴侣|丈夫|妻子|女儿|儿子|同事|朋友)"
            r"[^，,。！？!?；;\n]{0,30})"
        ),
        "用户提到：{obj}",
    ),
)

_RESTRICTED_PATTERNS = (
    "自杀",
    "自残",
    "不想活",
    "轻生",
    "结束生命",
    "伤害自己",
    "割腕",
    "跳楼",
)

_HEALTH_PATTERNS = (
    "抑郁",
    "焦虑症",
    "双相",
    "PTSD",
    "创伤",
    "虐待",
    "家暴",
    "诊断",
    "服药",
    "药物",
    "住院",
    "精神病",
    "癌症",
    "手术",
    "怀孕",
    "流产",
    "性取向",
)

_CONTACT_PATTERNS = ("身份证", "手机号", "微信号", "住址", "邮箱", "银行卡")
_PHONE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_FINANCIAL_PATTERNS = ("负债", "欠债", "贷款", "工资", "收入")

_CORRECTION_MARKERS = ("其实", "不对", "不是的", "更正", "说错了", "改主意", "改成", "重新说")


@dataclass(frozen=True)
class SensitivityVerdict:
    level: MemorySensitivity
    reason_codes: tuple[str, ...]


@dataclass(frozen=True)
class MemoryCandidate:
    """候选记忆（尚未落库）。"""

    memory_type: MemoryType
    content: str
    sensitivity: MemorySensitivity
    reason_codes: tuple[str, ...]
    source_type: MemorySourceType = MemorySourceType.USER_STATED
    confidence: float = 0.8


def detect_sensitivity(text: str) -> SensitivityVerdict:
    """敏感性识别：命中即默认不自动保存（§4.4 / §21.5）。"""
    value = text or ""
    reason_codes: list[str] = []
    level = MemorySensitivity.NORMAL

    if any(token in value for token in _RESTRICTED_PATTERNS):
        level = MemorySensitivity.RESTRICTED
        reason_codes.append("sensitivity.self_harm")
    if any(token in value for token in _HEALTH_PATTERNS):
        level = MemorySensitivity.SENSITIVE
        reason_codes.append("sensitivity.health")
    if any(token in value for token in _CONTACT_PATTERNS) or _PHONE.search(value):
        level = MemorySensitivity.SENSITIVE
        reason_codes.append("sensitivity.contact")
    if any(token in value for token in _FINANCIAL_PATTERNS):
        level = MemorySensitivity.SENSITIVE
        reason_codes.append("sensitivity.financial")

    if level == MemorySensitivity.RESTRICTED:
        # 受限级别保留全部命中编码，便于审计与后续策略调优
        reason_codes = list(dict.fromkeys(reason_codes))
    return SensitivityVerdict(level=level, reason_codes=tuple(reason_codes))


def has_correction_marker(text: str) -> bool:
    """用户显式纠正标记：纠正优先于旧记忆与模型推断（§4.6）。"""
    return any(marker in (text or "") for marker in _CORRECTION_MARKERS)


def extract_candidates(text: str) -> list[MemoryCandidate]:
    """从用户消息提取候选记忆；同一分句只取最具体的一条。"""
    candidates: list[MemoryCandidate] = []
    seen: set[str] = set()

    for sentence in _SENTENCE_SPLIT.split(text or ""):
        if not sentence.strip():
            continue
        for memory_type, pattern, template in _EXTRACTION_RULES:
            match = pattern.search(sentence)
            if match is None:
                continue
            obj = match.group("obj").strip(" ，,、")
            if len(obj) < 2:
                continue
            content = template.format(obj=obj)[:MAX_MEMORY_CONTENT_LENGTH]
            if content in seen:
                continue
            seen.add(content)
            verdict = detect_sensitivity(sentence)
            candidates.append(
                MemoryCandidate(
                    memory_type=memory_type,
                    content=content,
                    sensitivity=verdict.level,
                    reason_codes=verdict.reason_codes,
                )
            )
            break
    return candidates


def normalize(text: str) -> str:
    return _SPACE.sub("", (text or "").strip()).lower()


def _bigrams(text: str) -> set[str]:
    normalized = normalize(text)
    if len(normalized) < 2:
        return {normalized} if normalized else set()
    return {normalized[index : index + 2] for index in range(len(normalized) - 1)}


def similarity(left: str, right: str) -> float:
    """字符二元组 Jaccard 相似度：用于判断是否指向同一条记忆。"""
    left_grams = _bigrams(left)
    right_grams = _bigrams(right)
    if not left_grams or not right_grams:
        return 0.0
    return len(left_grams & right_grams) / len(left_grams | right_grams)


def keywords(text: str, *, limit: int = 8) -> list[str]:
    """检索关键词（MVP 为 MySQL 结构化 + 关键词，见 §4.6）。

    中文没有分词器时以「整词 + 二元组」作为关键词，保证"每天早上跑步"能命中
    "用户习惯每天早上七点跑步"；命中的记忆仍需按 user_id 与状态二次过滤。
    """
    tokens = [token for token in re.split(r"[^\w\u4e00-\u9fff]+", text or "") if token]
    result: list[str] = []

    def add(token: str) -> None:
        if not token or token in result:
            return
        if len(token) < 2 and not token.isdigit():
            return
        result.append(token)

    for token in tokens:
        add(token)
        if _CJK.search(token) and len(token) > 2:
            for index in range(len(token) - 1):
                add(token[index : index + 2])
    # 长词优先，避免"我""的"等噪声占满检索条件
    result.sort(key=len, reverse=True)
    return result[:limit]

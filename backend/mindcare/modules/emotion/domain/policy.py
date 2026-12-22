"""情绪候选提取策略（规则式、可解释、可回退）。

约束：
  - 只产生「候选」：不诊断、不给临床结论，未确认不写入情绪记录；
  - 规则可解释：标签命中、极性词与强度词共同决定 1~5 的情绪分值；
  - 只保留短摘要，不整段复制对话内容；
  - 命中为空即放弃，不凭空生成情绪。
"""

from __future__ import annotations

from dataclasses import dataclass

from mindcare.modules.emotion.domain.enums import (
    NEGATIVE_TAGS,
    POSITIVE_TAGS,
    EmotionTag,
)

POLICY_VERSION = "emotion-policy-v1"
MAX_SUMMARY_LENGTH = 200
MIN_TEXT_LENGTH = 4
DEFAULT_MOOD_SCORE = 3
MAX_CONFIDENCE = 0.85

TREND_DISCLAIMER = (
    "趋势仅基于你确认过的情绪记录，用于自我观察，不构成临床评估或诊断。"
)
CANDIDATE_NOTE = "情绪记录需你确认后才会保存并可查询、修改或删除。"

TAG_KEYWORDS: dict[EmotionTag, tuple[str, ...]] = {
    EmotionTag.ANXIOUS: ("焦虑", "紧张", "担心", "害怕", "不安", "慌"),
    EmotionTag.DOWN: ("难过", "低落", "沮丧", "失望", "委屈", "空虚", "想哭"),
    EmotionTag.TIRED: ("疲惫", "很累", "好累", "乏力", "没精神", "撑不住", "透支"),
    EmotionTag.ANGRY: ("生气", "愤怒", "火大", "烦躁", "烦死"),
    EmotionTag.STRESSED: ("压力", "忙不过来", "做不完", "加班", "赶工"),
    EmotionTag.LONELY: ("孤独", "没人理解", "没人陪", "一个人"),
    EmotionTag.CALM: ("平静", "放松", "踏实", "还好"),
    EmotionTag.HAPPY: ("开心", "高兴", "愉快", "满足", "感激", "有希望"),
}

INTENSITY_MARKERS = (
    "很",
    "非常",
    "特别",
    "太",
    "极其",
    "十分",
    "超级",
    "严重",
    "一直",
    "总是",
    "每天",
    "根本",
)

NEGATIONS = ("不", "没", "没有", "别", "并不", "从未")


@dataclass(frozen=True)
class EmotionCandidate:
    mood_score: int
    emotion_tags: list[str]
    summary: str
    confidence: float


def _negated(text: str, index: int) -> bool:
    """判断关键词前两字内是否存在否定词（避免「不焦虑」被判成焦虑）。"""
    window = text[max(0, index - 2) : index]
    return any(window.endswith(word) for word in NEGATIONS)


def find_tags(text: str) -> list[EmotionTag]:
    """按首次出现位置返回命中的情绪标签（去重、保序）。"""
    hits: list[tuple[int, EmotionTag]] = []
    for tag, words in TAG_KEYWORDS.items():
        positions = [
            text.find(word)
            for word in words
            if text.find(word) >= 0 and not _negated(text, text.find(word))
        ]
        if positions:
            hits.append((min(positions), tag))
    hits.sort(key=lambda item: item[0])
    return [tag for _, tag in hits]


def _count(text: str, tags: tuple[EmotionTag, ...]) -> int:
    total = 0
    for tag in tags:
        for word in TAG_KEYWORDS[tag]:
            start = text.find(word)
            while start >= 0:
                if not _negated(text, start):
                    total += 1
                start = text.find(word, start + len(word))
    return total


def score_of(text: str, tags: list[EmotionTag]) -> int:
    """1（很糟）~5（很好）的情绪分值；极性词净差 + 强度词共同决定。"""
    if not tags:
        return DEFAULT_MOOD_SCORE
    positive = _count(text, POSITIVE_TAGS)
    negative = _count(text, NEGATIVE_TAGS)
    net = positive - negative
    value = DEFAULT_MOOD_SCORE + max(-2, min(2, net))
    if net < 0 and any(marker in text for marker in INTENSITY_MARKERS):
        value -= 1
    return max(1, min(5, value))


def summarize(text: str) -> str:
    flat = " ".join(text.split())
    return flat[:MAX_SUMMARY_LENGTH]


def detect(text: str) -> EmotionCandidate | None:
    """从用户文本提取情绪候选；无有效信号返回 None。"""
    content = (text or "").strip()
    if len(content) < MIN_TEXT_LENGTH:
        return None
    tags = find_tags(content)
    if not tags:
        return None
    return EmotionCandidate(
        mood_score=score_of(content, tags),
        emotion_tags=[tag.value for tag in tags],
        summary=summarize(content),
        confidence=min(MAX_CONFIDENCE, 0.4 + 0.1 * len(tags)),
    )

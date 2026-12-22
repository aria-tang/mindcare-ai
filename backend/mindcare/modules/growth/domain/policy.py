"""成长目标提取与进度策略（规则式、可解释）。

约束：
  - 对话只生成 draft 候选，用户确认后才成为进行中的目标；
  - 目标标题只截取用户原话，不由模型编造目标或行动项；
  - 进度只按行动项完成比例计算，不引入未经用户确认的推断值。
"""

from __future__ import annotations

from dataclasses import dataclass

MAX_TITLE_LENGTH = 120
MAX_DESCRIPTION_LENGTH = 500
MIN_TEXT_LENGTH = 6
MAX_ACTIONS = 20

GOAL_MARKERS = (
    "我想",
    "我希望",
    "我要",
    "我的目标",
    "目标是",
    "打算",
    "计划",
    "坚持",
    "养成",
    "改善",
    "想要",
)

NOISE_SUFFIXES = ("。", "！", "？", ".", "!", "?")

GOAL_DISCLAIMER = "成长目标与行动项由你确认后生效，进度只反映你标记完成的行动项。"
PROGRESS_NOTE = "进度按行动项完成比例计算，不代表疗效或临床改善。"


@dataclass(frozen=True)
class GoalCandidate:
    title: str
    description: str | None
    confidence: float


def _clean(text: str) -> str:
    flat = " ".join(text.split())
    return flat.strip().rstrip("".join(NOISE_SUFFIXES))


def summarize_title(text: str) -> str:
    """截取第一句作为目标标题，不生成用户没有表达过的内容。"""
    content = _clean(text)
    for sep in ("。", "！", "？", "；", ";", "\n"):
        if sep in content:
            content = content.split(sep)[0]
            break
    return content[:MAX_TITLE_LENGTH]


def detect(text: str) -> GoalCandidate | None:
    """命中目标表达且长度足够时生成候选目标，否则返回 None。"""
    content = _clean(text)
    if len(content) < MIN_TEXT_LENGTH:
        return None
    if not any(marker in content for marker in GOAL_MARKERS):
        return None
    title = summarize_title(content)
    if not title:
        return None
    return GoalCandidate(
        title=title,
        description=content[:MAX_DESCRIPTION_LENGTH],
        confidence=0.5,
    )


def progress_of(total_actions: int, completed_actions: int) -> float:
    if total_actions <= 0:
        return 0.0
    value = completed_actions / total_actions * 100
    return round(max(0.0, min(100.0, value)), 2)

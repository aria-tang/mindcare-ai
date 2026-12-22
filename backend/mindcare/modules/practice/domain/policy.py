"""实践领域策略：量表口径、状态迁移判定与统计免责声明（V2.3 §5.12 / 阶段 9）。

关键约束：
  - 自评量表范围与方向必须在 API 契约与 UI 中一致，服务端统一校验；
  - 自评变化只代表主观报告，不等同临床疗效或因果证明；
  - 历史统计必须标注样本量与时间范围，禁止据此推断治疗效果。
"""

from __future__ import annotations

from dataclasses import dataclass

from mindcare.modules.practice.domain.enums import (
    ACTION_EVENTS,
    ACTION_SOURCES,
    ACTION_TARGETS,
    ALLOWED_TRANSITIONS,
    TERMINAL_STATUSES,
    PracticeEventType,
    PracticeSessionStatus,
)

POLICY_VERSION = "practice-policy-2026.12-v1"


@dataclass(frozen=True)
class ScaleDefinition:
    """单个自评量表的口径定义（范围闭区间 + 方向说明）。"""

    key: str
    label: str
    min_value: int
    max_value: int
    direction: str
    description: str


# 反馈量表：1–5 分整数。方向只描述数值含义，不表示改善或疗效。
SCALE_DEFINITIONS: dict[str, ScaleDefinition] = {
    "usefulness_score": ScaleDefinition(
        key="usefulness_score",
        label="有用性",
        min_value=1,
        max_value=5,
        direction="higher_more_useful",
        description="1=完全没有帮助，5=非常有帮助（主观感受）。",
    ),
    "difficulty_score": ScaleDefinition(
        key="difficulty_score",
        label="难度",
        min_value=1,
        max_value=5,
        direction="higher_more_difficult",
        description="1=非常容易，5=非常困难（主观感受）。",
    ),
    "mood_before": ScaleDefinition(
        key="mood_before",
        label="练习前心情",
        min_value=1,
        max_value=5,
        direction="higher_better",
        description="1=非常低落，5=非常好（练习开始前的自评）。",
    ),
    "mood_after": ScaleDefinition(
        key="mood_after",
        label="练习后心情",
        min_value=1,
        max_value=5,
        direction="higher_better",
        description="1=非常低落，5=非常好（练习结束后的自评）。",
    ),
}

# 统计与反馈的固定免责声明（API 与 UI 必须透传，不得改写为疗效结论）。
FEEDBACK_DISCLAIMER = (
    "以上均为你的主观自评，仅用于记录当次体验；自评变化不等同于临床疗效或因果证明。"
)
STATISTICS_DISCLAIMER = (
    "统计基于你在所选时间范围内记录的练习样本，样本量与时间范围已在结果中标注；"
    "结果仅反映使用情况与主观自评，不代表治疗效果，也不能外推到其他人群。"
)


def scale_specs() -> list[dict]:
    """返回可序列化的量表定义，供 API 契约与前端展示。"""
    return [
        {
            "key": spec.key,
            "label": spec.label,
            "min": spec.min_value,
            "max": spec.max_value,
            "direction": spec.direction,
            "description": spec.description,
        }
        for spec in SCALE_DEFINITIONS.values()
    ]


def validate_score(key: str, value: int | None) -> None:
    """校验单个量表取值；None 表示未填写，允许跳过。"""
    if value is None:
        return
    spec = SCALE_DEFINITIONS[key]
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{spec.label} 必须是整数")
    if value < spec.min_value or value > spec.max_value:
        raise ValueError(
            f"{spec.label} 取值范围为 {spec.min_value}–{spec.max_value}"
        )


def can_transition(
    current: PracticeSessionStatus, target: PracticeSessionStatus
) -> bool:
    return target in ALLOWED_TRANSITIONS.get(current, frozenset())


def is_terminal(status: PracticeSessionStatus) -> bool:
    return status in TERMINAL_STATUSES


def action_target(action: str) -> PracticeSessionStatus:
    try:
        return ACTION_TARGETS[action]
    except KeyError as exc:  # pragma: no cover - 由路由层白名单约束
        raise ValueError(f"未知练习动作：{action}") from exc


def action_event(action: str) -> PracticeEventType:
    return ACTION_EVENTS[action]


def action_allowed_from(action: str, current: PracticeSessionStatus) -> bool:
    """动作是否允许从当前状态发起（终态一律不在来源集合内）。"""
    return current in ACTION_SOURCES.get(action, frozenset())


__all__ = [
    "FEEDBACK_DISCLAIMER",
    "POLICY_VERSION",
    "SCALE_DEFINITIONS",
    "STATISTICS_DISCLAIMER",
    "ScaleDefinition",
    "action_allowed_from",
    "action_event",
    "action_target",
    "can_transition",
    "is_terminal",
    "scale_specs",
    "validate_score",
]

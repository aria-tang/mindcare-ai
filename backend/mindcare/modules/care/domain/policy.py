"""主动关怀领域策略（V2.3 §4.8 / §4.9 / §12.3.8 / 阶段 10）。

职责边界：
  - 频控默认值、静默时段、去重键与 DST 口径集中在此，服务端统一执行；
  - 通知文案只能是隐私友好的通用话术，不得包含用户原文、情绪描述、
    诊断词或内部风险等级（锁屏预览同样受限）；
  - Safety 判定高于普通关怀：命中高风险时普通关怀一律抑制。

本策略是开发期基线，频控默认值不是已验证的产品 SLA（§4.9）。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

POLICY_VERSION = "care-policy-2026.12-v1"

# 频控默认值（§4.9：每日最多 2 次、每周最多 7 次、最小间隔 4 小时）。
DEFAULT_DAILY_LIMIT = 2
DEFAULT_WEEKLY_LIMIT = 7
DEFAULT_MIN_INTERVAL_HOURS = 4
DEFAULT_QUIET_HOURS_START = "22:00"
DEFAULT_QUIET_HOURS_END = "08:00"
DEFAULT_TIMEZONE = "Asia/Shanghai"

# 静默时段顺延的最大跨度，避免异常配置把任务排到很久以后。
MAX_DEFER_HOURS = 24

# Safety 抑制口径：内部等级达到 S3/S4 或决策为限制类时，普通关怀必须让位。
SAFETY_BLOCK_RISK_LEVELS: frozenset[str] = frozenset({"S3", "S4"})
SAFETY_BLOCK_DECISIONS: frozenset[str] = frozenset({"restrict", "block", "escalate"})

CARE_POLICY_NOTE = (
    "主动关怀仅在你明确授权后可触发，可随时暂停、退订或撤销授权；"
    "关怀内容为通用提醒，不构成诊断、治疗或紧急救援。"
)

# 通知文案中禁止出现的敏感词（用户原文、症状/诊断描述与内部风险等级）。
PROHIBITED_TERMS: tuple[str, ...] = (
    "自杀",
    "自残",
    "轻生",
    "抑郁",
    "焦虑症",
    "诊断",
    "确诊",
    "用药",
    "剂量",
    "S0",
    "S1",
    "S2",
    "S3",
    "S4",
)


class TimezoneInvalid(ValueError):
    """IANA 时区名称非法。"""


class ClockInvalid(ValueError):
    """HH:MM 时间格式非法。"""


@dataclass(frozen=True)
class NotificationContent:
    """已通过隐私检查的通知内容（标题 / 正文 / 结构化载荷）。"""

    title: str
    body: str
    payload: dict = field(default_factory=dict)


def load_timezone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise TimezoneInvalid(f"时区非法：{name}（需 IANA 名称，如 Asia/Shanghai）") from exc


def parse_clock(value: str) -> time:
    """解析 `HH:MM`；不接受秒与自由文本，避免调度口径漂移。"""
    if not isinstance(value, str) or not re.fullmatch(r"\d{2}:\d{2}", value.strip()):
        raise ClockInvalid(f"时间格式非法：{value}（需 HH:MM）")
    hour, minute = (int(part) for part in value.strip().split(":"))
    if hour > 23 or minute > 59:
        raise ClockInvalid(f"时间超出范围：{value}")
    return time(hour=hour, minute=minute)


def format_clock(value: time) -> str:
    return f"{value.hour:02d}:{value.minute:02d}"


def local_now(now_utc: datetime, tz: ZoneInfo) -> datetime:
    return now_utc.replace(tzinfo=UTC).astimezone(tz)


def to_utc_naive(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(tzinfo=None)


def window_bounds(now_utc: datetime, tz: ZoneInfo, period: str) -> tuple[datetime, datetime]:
    """按用户时区返回日/周频控窗口的 UTC 上下界（闭开区间）。"""
    local = local_now(now_utc, tz)
    start_local = local.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "week":
        start_local = start_local - timedelta(days=start_local.isoweekday() - 1)
    return to_utc_naive(start_local), now_utc


def in_quiet_hours(now_utc: datetime, *, start: str, end: str, tz_name: str) -> bool:
    """当前是否处于静默时段；start == end 视为未启用静默。"""
    start_time = parse_clock(start)
    end_time = parse_clock(end)
    if start_time == end_time:
        return False
    local = local_now(now_utc, load_timezone(tz_name))
    current = local.time()
    if start_time < end_time:
        return start_time <= current < end_time
    # 跨午夜窗口（如 22:00–08:00）
    return current >= start_time or current < end_time


def next_quiet_end(now_utc: datetime, *, start: str, end: str, tz_name: str) -> datetime:
    """静默时段内的顺延目标：本地结束时刻（跨午夜时落到次日），返回 UTC 朴素时间。"""
    end_time = parse_clock(end)
    tz = load_timezone(tz_name)
    local = local_now(now_utc, tz)
    target_local = datetime.combine(local.date(), end_time, tzinfo=tz)
    if target_local <= local:
        target_local = target_local + timedelta(days=1)
    defer_limit = local + timedelta(hours=MAX_DEFER_HOURS)
    if target_local > defer_limit:
        target_local = defer_limit
    return to_utc_naive(target_local)


def local_slot(day: datetime, at: time, tz_name: str) -> datetime | None:
    """把本地日期 + 本地时刻换算为 UTC 槽位；DST 跳跃导致的不存在时刻返回 None。

    重复时刻（秋季回拨）取第一次出现（fold=0），口径固定、可复现。
    """
    tz = load_timezone(tz_name)
    aware = datetime.combine(day.date(), at).replace(tzinfo=tz, fold=0)
    utc_value = aware.astimezone(UTC)
    if utc_value.astimezone(tz).time() != at:  # DST 跳跃：该本地时刻不存在，跳过
        return None
    return utc_value.replace(tzinfo=None)


def dedupe_key(*parts: object) -> str:
    """稳定去重键（64 位十六进制），用于任务与通知的幂等。"""
    joined = "|".join(str(part) for part in parts)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def is_safety_blocking(risk_level: str, decision: str) -> bool:
    return str(risk_level) in SAFETY_BLOCK_RISK_LEVELS or str(decision) in SAFETY_BLOCK_DECISIONS


def assert_privacy_safe(*texts: str) -> None:
    """通知内容隐私检查：命中敏感词即视为实现错误，拒绝投递。"""
    for text in texts:
        normalized = text or ""
        for term in PROHIBITED_TERMS:
            if term in normalized:
                raise ValueError("通知内容包含敏感信息，已阻断投递")


def care_notification(plan_public_id: str | None = None) -> NotificationContent:
    """普通关怀：通用提醒话术，不含任何个人情境描述。"""
    content = NotificationContent(
        title="来自 MindCare 的一句问候",
        body="如果你愿意，可以花几分钟做一次小练习；不感兴趣可以直接忽略这条提醒。",
        payload={
            "kind": "care_reminder",
            "action": "open_care",
            "preview": "你有新的应用内提醒",
            "plan_id": plan_public_id,
        },
    )
    assert_privacy_safe(content.title, content.body, content.payload["preview"])
    return content


def safety_notification() -> NotificationContent:
    """Safety 优先：只提示可获取支持资源，不暴露风险等级与用户原文。"""
    content = NotificationContent(
        title="我们想确认一下你的状态",
        body="如果你此刻感到难以承受，可以在应用内查看支持与求助信息；这条提醒不包含任何具体内容。",
        payload={
            "kind": "care_safety_support",
            "action": "open_safety_resources",
            "preview": "你有新的应用内提醒",
        },
    )
    assert_privacy_safe(content.title, content.body, content.payload["preview"])
    return content


__all__ = [
    "CARE_POLICY_NOTE",
    "DEFAULT_DAILY_LIMIT",
    "DEFAULT_MIN_INTERVAL_HOURS",
    "DEFAULT_QUIET_HOURS_END",
    "DEFAULT_QUIET_HOURS_START",
    "DEFAULT_TIMEZONE",
    "DEFAULT_WEEKLY_LIMIT",
    "ClockInvalid",
    "NotificationContent",
    "POLICY_VERSION",
    "PROHIBITED_TERMS",
    "TimezoneInvalid",
    "assert_privacy_safe",
    "care_notification",
    "dedupe_key",
    "format_clock",
    "in_quiet_hours",
    "is_safety_blocking",
    "load_timezone",
    "local_now",
    "local_slot",
    "next_quiet_end",
    "parse_clock",
    "safety_notification",
    "to_utc_naive",
    "window_bounds",
]

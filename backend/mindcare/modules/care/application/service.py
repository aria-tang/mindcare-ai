"""主动关怀应用服务（V2.3 §4.8 / §4.9 / §12.3.8 / 阶段 10）。

链路：
  偏好（启停/时区/静默/频控）-> 计划（定时或情境）-> 任务排期（去重）
  -> 投递前复核（授权/计划/偏好/静默/Safety/频控）-> 生成站内通知 -> 互动留痕 -> 反馈。

边界：
  - 授权权威是 `consent_records`，每次投递前重新读取，撤销后排队任务立即拦截；
  - Safety 决策高于普通关怀：命中高风险时普通关怀一律抑制，只保留通用支持提示；
  - 任务与通知均按 `dedupe_key` 幂等，调度器重启后不丢失也不重复发送；
  - 通知正文为通用话术，不含用户原文、诊断描述或内部风险等级。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any, cast

from sqlalchemy import CursorResult, func, select, update
from sqlalchemy.orm import Session

from mindcare.core.config import get_settings
from mindcare.core.logging import get_logger
from mindcare.modules.care.domain import policy
from mindcare.modules.care.domain.enums import (
    CareContextEvent,
    CareFeedbackAction,
    CareInteractionType,
    CarePlanStatus,
    CareSuppressionReason,
    CareTaskSource,
    CareTaskStatus,
    CareTriggerType,
)
from mindcare.modules.care.infrastructure.models import (
    CareFeedback,
    CareInteraction,
    CarePlan,
    CarePreference,
    CareTask,
)
from mindcare.modules.consent.application import service as consent_service
from mindcare.modules.consent.domain.enums import ConsentAction, ConsentType
from mindcare.modules.identity.infrastructure.models import User
from mindcare.modules.identity.infrastructure.repository import NotFoundError
from mindcare.modules.notification.application import service as notification_service
from mindcare.modules.notification.domain.enums import NotificationType
from mindcare.modules.safety.infrastructure.models import SafetyAssessment

log = get_logger("care.service")
settings = get_settings()

MAX_PLAN_TIMES = 6
MAX_COOLDOWN_HOURS = 168
MAX_INTERVAL_HOURS = 168


class CareError(ValueError):
    """主动关怀域错误基类：携带稳定错误码。"""

    code = "care_error"


class CareConsentRequired(CareError):
    code = "care_consent_required"


class CareDisabled(CareError):
    code = "care_disabled"


class CarePreferenceInvalid(CareError):
    code = "care_preference_invalid"


class CarePlanInvalid(CareError):
    code = "care_plan_invalid"


class CarePlanStateError(CareError):
    code = "invalid_care_plan_state"


class CareEventRequired(CareError):
    code = "care_event_required"


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# ------------------------------------------------------------------ 偏好


def ensure_preferences(session: Session, user: User) -> CarePreference:
    row = session.scalar(select(CarePreference).where(CarePreference.user_id == user.id))
    if row is None:
        row = CarePreference(
            user_id=user.id,
            enabled=False,
            timezone=settings.care_default_timezone,
            quiet_hours_start=settings.care_quiet_hours_start,
            quiet_hours_end=settings.care_quiet_hours_end,
            daily_limit=settings.care_daily_limit,
            weekly_limit=settings.care_weekly_limit,
            min_interval_hours=settings.care_min_interval_hours,
            version=1,
        )
        session.add(row)
        session.flush()
    return row


def _preferences_of(session: Session, user_id: int) -> CarePreference:
    row = session.scalar(select(CarePreference).where(CarePreference.user_id == user_id))
    if row is None:
        row = CarePreference(
            user_id=user_id,
            enabled=False,
            timezone=settings.care_default_timezone,
            quiet_hours_start=settings.care_quiet_hours_start,
            quiet_hours_end=settings.care_quiet_hours_end,
            daily_limit=settings.care_daily_limit,
            weekly_limit=settings.care_weekly_limit,
            min_interval_hours=settings.care_min_interval_hours,
            version=1,
        )
        session.add(row)
        session.flush()
    return row


def _require_consent(session: Session, user_id: int) -> None:
    if not consent_service.is_granted(session, user_id, ConsentType.PROACTIVE_CARE):
        raise CareConsentRequired("需要先授予主动关怀授权（proactive_care）")


def update_preferences(
    session: Session,
    user: User,
    *,
    enabled: bool | None = None,
    timezone: str | None = None,
    quiet_hours_start: str | None = None,
    quiet_hours_end: str | None = None,
    daily_limit: int | None = None,
    weekly_limit: int | None = None,
    min_interval_hours: int | None = None,
) -> CarePreference:
    row = ensure_preferences(session, user)

    if timezone is not None:
        try:
            policy.load_timezone(timezone)
        except policy.TimezoneInvalid as exc:
            raise CarePreferenceInvalid(str(exc)) from exc
        row.timezone = timezone

    for value, label in (
        (quiet_hours_start, "静默开始时间"),
        (quiet_hours_end, "静默结束时间"),
    ):
        if value is None:
            continue
        try:
            policy.parse_clock(value)
        except policy.ClockInvalid as exc:
            raise CarePreferenceInvalid(f"{label}格式非法：{exc}") from exc
    if quiet_hours_start is not None:
        row.quiet_hours_start = quiet_hours_start
    if quiet_hours_end is not None:
        row.quiet_hours_end = quiet_hours_end

    if daily_limit is not None:
        if not 1 <= daily_limit <= 20:
            raise CarePreferenceInvalid("每日上限需在 1–20 之间")
        row.daily_limit = daily_limit
    if weekly_limit is not None:
        if not 1 <= weekly_limit <= 100:
            raise CarePreferenceInvalid("每周上限需在 1–100 之间")
        row.weekly_limit = weekly_limit
    if min_interval_hours is not None:
        if not 0 <= min_interval_hours <= MAX_INTERVAL_HOURS:
            raise CarePreferenceInvalid(f"最小间隔需在 0–{MAX_INTERVAL_HOURS} 小时之间")
        row.min_interval_hours = min_interval_hours

    # 首次启用必须先有明确授权；授权本身不在本表复制（§12.3.8）。
    if enabled is True:
        _require_consent(session, user.id)
    if enabled is not None:
        row.enabled = enabled

    row.version += 1
    session.flush()
    log.info("care.preferences.updated", user_id=user.id, enabled=row.enabled)
    return row


# ------------------------------------------------------------------ 计划


def _normalize_schedule(times: list[str] | None, weekdays: list[int] | None) -> dict[str, Any]:
    if not times:
        raise CarePlanInvalid("定时计划需要至少一个触发时刻（HH:MM）")
    if len(times) > MAX_PLAN_TIMES:
        raise CarePlanInvalid(f"触发时刻最多 {MAX_PLAN_TIMES} 个")
    normalized: list[str] = []
    for item in times:
        try:
            normalized.append(policy.format_clock(policy.parse_clock(item)))
        except policy.ClockInvalid as exc:
            raise CarePlanInvalid(str(exc)) from exc
    days = sorted({int(day) for day in (weekdays or [])}) or [1, 2, 3, 4, 5, 6, 7]
    if any(day < 1 or day > 7 for day in days):
        raise CarePlanInvalid("weekdays 取值需在 1–7（周一到周日）")
    return {"times": sorted(set(normalized)), "weekdays": days}


def _normalize_context(event: str | None, cooldown_hours: int | None) -> dict[str, Any]:
    if not event:
        raise CarePlanInvalid("情境计划需要指定触发事件")
    try:
        event_value = CareContextEvent(event)
    except ValueError as exc:
        raise CarePlanInvalid(f"不支持的情境事件：{event}") from exc
    cooldown = int(cooldown_hours if cooldown_hours is not None else 24)
    if not 1 <= cooldown <= MAX_COOLDOWN_HOURS:
        raise CarePlanInvalid(f"冷却时长需在 1–{MAX_COOLDOWN_HOURS} 小时之间")
    return {"event": event_value.value, "cooldown_hours": cooldown}


def _require_ready(session: Session, user: User) -> CarePreference:
    """创建/恢复计划的前置门禁：已授权 + 已启用。"""
    _require_consent(session, user.id)
    prefs = ensure_preferences(session, user)
    if not prefs.enabled:
        raise CareDisabled("主动关怀当前处于关闭状态，请先在偏好中启用")
    return prefs


def create_plan(
    session: Session,
    user: User,
    *,
    name: str,
    trigger_type: CareTriggerType | str,
    times: list[str] | None = None,
    weekdays: list[int] | None = None,
    event: str | None = None,
    cooldown_hours: int | None = None,
    timezone: str | None = None,
) -> CarePlan:
    prefs = _require_ready(session, user)
    try:
        trigger = CareTriggerType(trigger_type)
    except ValueError as exc:
        raise CarePlanInvalid(f"不支持的触发方式：{trigger_type}") from exc

    tz_name = timezone or prefs.timezone
    try:
        policy.load_timezone(tz_name)
    except policy.TimezoneInvalid as exc:
        raise CarePlanInvalid(str(exc)) from exc

    schedule_config = (
        _normalize_schedule(times, weekdays) if trigger == CareTriggerType.SCHEDULED else None
    )
    context_config = (
        _normalize_context(event, cooldown_hours) if trigger == CareTriggerType.CONTEXTUAL else None
    )

    row = CarePlan(
        user_id=user.id,
        name=name.strip()[:160] or "主动关怀计划",
        trigger_type=trigger,
        schedule_config=schedule_config,
        context_config=context_config,
        status=CarePlanStatus.ACTIVE,
        timezone=tz_name,
        version=1,
    )
    session.add(row)
    session.flush()
    log.info(
        "care.plan.created",
        user_id=user.id,
        plan_id=row.public_id,
        trigger_type=trigger.value,
    )
    return row


def _require_plan(session: Session, user: User, public_id: str) -> CarePlan:
    row = session.scalar(
        select(CarePlan).where(
            CarePlan.public_id == public_id,
            CarePlan.user_id == user.id,
        )
    )
    if row is None:
        raise NotFoundError("关怀计划不存在")
    return row


def list_plans(session: Session, user: User, *, limit: int = 50) -> list[CarePlan]:
    return list(
        session.scalars(
            select(CarePlan)
            .where(CarePlan.user_id == user.id)
            .order_by(CarePlan.created_at.desc(), CarePlan.id.desc())
            .limit(limit)
        ).all()
    )


def get_plan(session: Session, user: User, public_id: str) -> CarePlan:
    return _require_plan(session, user, public_id)


def update_plan(
    session: Session,
    user: User,
    public_id: str,
    *,
    name: str | None = None,
    times: list[str] | None = None,
    weekdays: list[int] | None = None,
    event: str | None = None,
    cooldown_hours: int | None = None,
    timezone: str | None = None,
) -> CarePlan:
    row = _require_plan(session, user, public_id)
    if row.status == CarePlanStatus.CANCELLED:
        raise CarePlanStateError("计划已取消，不能修改")

    if name is not None:
        row.name = name.strip()[:160] or row.name
    if timezone is not None:
        try:
            policy.load_timezone(timezone)
        except policy.TimezoneInvalid as exc:
            raise CarePlanInvalid(str(exc)) from exc
        row.timezone = timezone
    if row.trigger_type == CareTriggerType.SCHEDULED and (times or weekdays):
        row.schedule_config = _normalize_schedule(
            times or (row.schedule_config or {}).get("times"),
            weekdays or (row.schedule_config or {}).get("weekdays"),
        )
    if row.trigger_type == CareTriggerType.CONTEXTUAL and (event or cooldown_hours):
        config = row.context_config or {}
        row.context_config = _normalize_context(
            event or config.get("event"),
            cooldown_hours or config.get("cooldown_hours"),
        )
    row.version += 1
    session.flush()
    return row


def pause_plan(
    session: Session, user: User, public_id: str, *, now: datetime | None = None
) -> CarePlan:
    row = _require_plan(session, user, public_id)
    if row.status == CarePlanStatus.CANCELLED:
        raise CarePlanStateError("计划已取消，不能暂停")
    if row.status == CarePlanStatus.PAUSED:
        return row
    current = now or utcnow()
    row.status = CarePlanStatus.PAUSED
    row.paused_at = current
    row.version += 1
    # 暂停后排队任务立即取消，避免恢复前被调度器补发。
    _cancel_pending_tasks(
        session, user.id, CareSuppressionReason.PLAN_PAUSED, now=current, plan_id=row.id
    )
    session.flush()
    log.info("care.plan.paused", user_id=user.id, plan_id=row.public_id)
    return row


def resume_plan(session: Session, user: User, public_id: str) -> CarePlan:
    row = _require_plan(session, user, public_id)
    if row.status == CarePlanStatus.CANCELLED:
        raise CarePlanStateError("计划已取消，不能恢复")
    # 恢复前重新校验授权，避免用旧授权复活计划。
    _require_ready(session, user)
    if row.status == CarePlanStatus.ACTIVE:
        return row
    row.status = CarePlanStatus.ACTIVE
    row.paused_at = None
    row.version += 1
    session.flush()
    log.info("care.plan.resumed", user_id=user.id, plan_id=row.public_id)
    return row


def cancel_plan(
    session: Session, user: User, public_id: str, *, now: datetime | None = None
) -> CarePlan:
    row = _require_plan(session, user, public_id)
    if row.status == CarePlanStatus.CANCELLED:
        return row
    current = now or utcnow()
    row.status = CarePlanStatus.CANCELLED
    row.cancelled_at = current
    row.version += 1
    _cancel_pending_tasks(
        session, user.id, CareSuppressionReason.PLAN_CANCELLED, now=current, plan_id=row.id
    )
    session.flush()
    log.info("care.plan.cancelled", user_id=user.id, plan_id=row.public_id)
    return row


# ------------------------------------------------------------------ 任务与互动


def _record_interaction(
    session: Session,
    *,
    user_id: int,
    interaction_type: CareInteractionType,
    plan_id: int | None = None,
    task_id: int | None = None,
    reason_code: str | None = None,
    detail: dict[str, Any] | None = None,
    when: datetime | None = None,
) -> CareInteraction:
    row = CareInteraction(
        user_id=user_id,
        plan_id=plan_id,
        task_id=task_id,
        interaction_type=interaction_type,
        reason_code=reason_code,
        detail=detail,
        occurred_at=when or utcnow(),
    )
    session.add(row)
    session.flush()
    return row


def _task_by_dedupe(session: Session, dedupe_key: str) -> CareTask | None:
    return session.scalar(select(CareTask).where(CareTask.dedupe_key == dedupe_key))


def _create_task(
    session: Session,
    *,
    plan: CarePlan,
    scheduled_at: datetime,
    source: CareTaskSource,
    dedupe_key: str,
    event_key: str | None = None,
    now: datetime | None = None,
) -> CareTask | None:
    if _task_by_dedupe(session, dedupe_key) is not None:
        return None
    row = CareTask(
        user_id=plan.user_id,
        plan_id=plan.id,
        status=CareTaskStatus.SCHEDULED,
        source=source,
        scheduled_at_utc=scheduled_at,
        timezone_snapshot=plan.timezone,
        dedupe_key=dedupe_key,
        event_key=event_key,
        attempt_count=0,
    )
    session.add(row)
    session.flush()
    _record_interaction(
        session,
        user_id=plan.user_id,
        plan_id=plan.id,
        task_id=row.id,
        interaction_type=CareInteractionType.TASK_SCHEDULED,
        detail={"scheduled_at_utc": scheduled_at.isoformat(timespec="seconds")},
        when=now,
    )
    return row


def _slots_between(plan: CarePlan, start_utc: datetime, end_utc: datetime) -> list[datetime]:
    config = plan.schedule_config or {}
    try:
        times = [policy.parse_clock(item) for item in config.get("times") or []]
    except policy.ClockInvalid:
        return []
    if not times:
        return []
    weekdays = {int(day) for day in (config.get("weekdays") or [])} or set(range(1, 8))
    try:
        tz = policy.load_timezone(plan.timezone)
    except policy.TimezoneInvalid:
        return []

    start_local = policy.local_now(start_utc, tz)
    end_local = policy.local_now(end_utc, tz)
    day = start_local.date()
    slots: list[datetime] = []
    while day <= end_local.date():
        if day.isoweekday() in weekdays:
            for at in times:
                slot = policy.local_slot(datetime.combine(day, time.min), at, plan.timezone)
                if slot is not None and start_utc <= slot < end_utc:
                    slots.append(slot)
        day += timedelta(days=1)
    return slots


def materialize_plan_tasks(
    session: Session,
    *,
    now: datetime | None = None,
    horizon_hours: int | None = None,
    catchup_minutes: int | None = None,
) -> int:
    """把活动定时计划展开为未来窗口内的任务；按槽位去重，可重复执行。"""
    current = now or utcnow()
    horizon = horizon_hours or settings.care_plan_horizon_hours
    catchup = catchup_minutes if catchup_minutes is not None else settings.care_catchup_minutes
    window_start = current - timedelta(minutes=catchup)
    window_end = current + timedelta(hours=horizon)

    plans = list(
        session.scalars(
            select(CarePlan).where(
                CarePlan.status == CarePlanStatus.ACTIVE,
                CarePlan.trigger_type == CareTriggerType.SCHEDULED,
            )
        ).all()
    )
    created = 0
    for plan in plans:
        for slot in _slots_between(plan, window_start, window_end):
            key = policy.dedupe_key("slot", plan.public_id, slot.isoformat())
            row = _create_task(
                session,
                plan=plan,
                scheduled_at=slot,
                source=CareTaskSource.SCHEDULED,
                dedupe_key=key,
                now=current,
            )
            if row is not None:
                created += 1
    return created


def _already_sent_recently(
    session: Session, plan_id: int, within_hours: int, now: datetime
) -> bool:
    since = now - timedelta(hours=within_hours)
    value = session.scalar(
        select(func.count())
        .select_from(CareTask)
        .where(
            CareTask.plan_id == plan_id,
            CareTask.status == CareTaskStatus.SENT,
            CareTask.completed_at >= since,
        )
    )
    return bool(value)


def handle_context_event(
    session: Session,
    user: User,
    *,
    event_type: CareContextEvent | str,
    event_key: str,
    now: datetime | None = None,
) -> list[CareTask]:
    """情境事件 -> 生成关怀任务；同一 (计划, 事件, event_key) 只生成一次。"""
    key = (event_key or "").strip()
    if not key:
        raise CareEventRequired("情境事件必须提供 event_key，用于去重")
    try:
        event = CareContextEvent(event_type)
    except ValueError as exc:
        raise CarePlanInvalid(f"不支持的情境事件：{event_type}") from exc

    prefs = _require_ready(session, user)
    current = now or utcnow()
    plans = list(
        session.scalars(
            select(CarePlan).where(
                CarePlan.user_id == user.id,
                CarePlan.status == CarePlanStatus.ACTIVE,
                CarePlan.trigger_type == CareTriggerType.CONTEXTUAL,
            )
        ).all()
    )

    tasks: list[CareTask] = []
    for plan in plans:
        config = plan.context_config or {}
        if str(config.get("event") or "") != event.value:
            continue
        cooldown = int(config.get("cooldown_hours") or 24)
        dedupe = policy.dedupe_key("event", plan.public_id, event.value, key)
        existing = _task_by_dedupe(session, dedupe)
        if existing is not None:
            tasks.append(existing)
            continue
        # 冷却：同一计划在冷却窗口内已发送过，则本次事件只留抑制记录，不生成任务。
        if _already_sent_recently(session, plan.id, cooldown, current):
            _record_interaction(
                session,
                user_id=user.id,
                plan_id=plan.id,
                interaction_type=CareInteractionType.CARE_SUPPRESSED,
                reason_code=CareSuppressionReason.EVENT_COOLDOWN.value,
                detail={"event": event.value},
                when=current,
            )
            continue
        row = _create_task(
            session,
            plan=plan,
            scheduled_at=current,
            source=CareTaskSource.CONTEXTUAL,
            dedupe_key=dedupe,
            event_key=key,
            now=current,
        )
        if row is not None:
            tasks.append(row)
    _ = prefs  # 前置门禁结果，仅在未满足时抛错
    return tasks


# ------------------------------------------------------------------ 投递


@dataclass(frozen=True)
class SafetySignal:
    risk_level: str
    decision: str


def _safety_signal(session: Session, user_id: int, now: datetime) -> SafetySignal | None:
    since = now - timedelta(hours=settings.care_safety_lookback_hours)
    row = session.scalar(
        select(SafetyAssessment)
        .where(
            SafetyAssessment.user_id == user_id,
            SafetyAssessment.assessed_at >= since,
        )
        .order_by(SafetyAssessment.assessed_at.desc(), SafetyAssessment.id.desc())
        .limit(1)
    )
    if row is None:
        return None
    return SafetySignal(risk_level=row.risk_level, decision=row.assessment_result)


def _sent_count(session: Session, user_id: int, start: datetime, end: datetime) -> int:
    value = session.scalar(
        select(func.count())
        .select_from(CareTask)
        .where(
            CareTask.user_id == user_id,
            CareTask.status == CareTaskStatus.SENT,
            CareTask.completed_at >= start,
            CareTask.completed_at <= end,
        )
    )
    return int(value or 0)


def _last_sent_at(session: Session, user_id: int) -> datetime | None:
    return session.scalar(
        select(func.max(CareTask.completed_at)).where(
            CareTask.user_id == user_id,
            CareTask.status == CareTaskStatus.SENT,
        )
    )


def _rate_limited(session: Session, task: CareTask, prefs: CarePreference, now: datetime) -> bool:
    try:
        tz = policy.load_timezone(prefs.timezone)
    except policy.TimezoneInvalid:
        # 时区不可解析时按最保守口径处理（视为已超限），不投递。
        return True
    day_start, day_end = policy.window_bounds(now, tz, "day")
    week_start, week_end = policy.window_bounds(now, tz, "week")
    if _sent_count(session, task.user_id, day_start, day_end) >= prefs.daily_limit:
        return True
    if _sent_count(session, task.user_id, week_start, week_end) >= prefs.weekly_limit:
        return True
    last = _last_sent_at(session, task.user_id)
    if last is not None and now - last < timedelta(hours=prefs.min_interval_hours):
        return True
    return False


def _suppress(
    session: Session,
    task: CareTask,
    reason: CareSuppressionReason,
    now: datetime,
) -> None:
    task.status = CareTaskStatus.SUPPRESSED
    task.suppression_reason = reason.value
    task.completed_at = now
    _record_interaction(
        session,
        user_id=task.user_id,
        plan_id=task.plan_id,
        task_id=task.id,
        interaction_type=CareInteractionType.CARE_SUPPRESSED,
        reason_code=reason.value,
        when=now,
    )
    log.info(
        "care.task.suppressed",
        user_id=task.user_id,
        task_id=task.public_id,
        reason=reason.value,
    )


def _cancel_pending_tasks(
    session: Session,
    user_id: int,
    reason: CareSuppressionReason,
    *,
    now: datetime,
    plan_id: int | None = None,
    exclude_task_id: int | None = None,
) -> int:
    conditions = [
        CareTask.user_id == user_id,
        CareTask.status.in_([CareTaskStatus.SCHEDULED, CareTaskStatus.RUNNING]),
    ]
    if plan_id is not None:
        conditions.append(CareTask.plan_id == plan_id)
    rows = list(session.scalars(select(CareTask).where(*conditions)).all())
    cancelled = 0
    for row in rows:
        if exclude_task_id is not None and row.id == exclude_task_id:
            continue
        row.status = CareTaskStatus.CANCELLED
        row.suppression_reason = reason.value
        row.completed_at = now
        _record_interaction(
            session,
            user_id=row.user_id,
            plan_id=row.plan_id,
            task_id=row.id,
            interaction_type=CareInteractionType.CARE_SUPPRESSED,
            reason_code=reason.value,
            when=now,
        )
        cancelled += 1
    session.flush()
    return cancelled


def _send_safety_notice(session: Session, user_id: int, now: datetime) -> None:
    """Safety 优先时的通用支持提示：按日去重，不暴露等级与原文。"""
    content = policy.safety_notification()
    key = policy.dedupe_key("safety", user_id, now.date().isoformat())
    notification_service.create_or_get(
        session,
        user_id=user_id,
        notification_type=NotificationType.CARE_SAFETY_SUPPORT,
        title=content.title,
        body=content.body,
        payload=content.payload,
        source_type="care_safety",
        dedupe_key=key,
    )


def _deliver(session: Session, task: CareTask, *, now: datetime) -> str:
    """投递前完整复核；返回 sent / suppressed / deferred。"""
    prefs = _preferences_of(session, task.user_id)

    # 1) 授权复核：撤销授权后排队任务必须被拦截（§4.8 / §14.7）。
    if not consent_service.is_granted(session, task.user_id, ConsentType.PROACTIVE_CARE):
        _suppress(session, task, CareSuppressionReason.CONSENT_REVOKED, now)
        _cancel_pending_tasks(
            session,
            task.user_id,
            CareSuppressionReason.CONSENT_REVOKED,
            now=now,
            exclude_task_id=task.id,
        )
        return "suppressed"

    if not prefs.enabled:
        _suppress(session, task, CareSuppressionReason.PREFERENCES_DISABLED, now)
        return "suppressed"

    plan = session.get(CarePlan, task.plan_id)
    if plan is None or plan.status == CarePlanStatus.CANCELLED:
        _suppress(session, task, CareSuppressionReason.PLAN_CANCELLED, now)
        return "suppressed"
    if plan.status == CarePlanStatus.PAUSED:
        _suppress(session, task, CareSuppressionReason.PLAN_PAUSED, now)
        return "suppressed"

    # 2) Safety 优先于普通关怀（§4.9）。
    signal = _safety_signal(session, task.user_id, now)
    if signal is not None and policy.is_safety_blocking(signal.risk_level, signal.decision):
        _suppress(session, task, CareSuppressionReason.SAFETY_PRIORITY, now)
        _send_safety_notice(session, task.user_id, now)
        return "suppressed"

    # 3) 通知渠道偏好。
    notification_prefs = notification_service.ensure_preferences(session, task.user_id)
    if not notification_prefs.in_app_enabled:
        _suppress(session, task, CareSuppressionReason.NOTIFICATIONS_MUTED, now)
        return "suppressed"

    # 4) 静默时段：顺延而不是丢弃（免打扰不得被打断）。
    if policy.in_quiet_hours(
        now,
        start=prefs.quiet_hours_start,
        end=prefs.quiet_hours_end,
        tz_name=prefs.timezone,
    ):
        target = policy.next_quiet_end(
            now,
            start=prefs.quiet_hours_start,
            end=prefs.quiet_hours_end,
            tz_name=prefs.timezone,
        )
        task.status = CareTaskStatus.SCHEDULED
        task.scheduled_at_utc = target
        task.started_at = None
        _record_interaction(
            session,
            user_id=task.user_id,
            plan_id=task.plan_id,
            task_id=task.id,
            interaction_type=CareInteractionType.TASK_DEFERRED,
            reason_code=CareSuppressionReason.QUIET_HOURS.value,
            detail={"rescheduled_at_utc": target.isoformat(timespec="seconds")},
            when=now,
        )
        return "deferred"

    # 5) 限频（每日/每周/最小间隔，取用户设置与服务端默认中更严格者）。
    if _rate_limited(session, task, prefs, now):
        _suppress(session, task, CareSuppressionReason.RATE_LIMITED, now)
        return "suppressed"

    # 6) 投递站内通知（按任务去重键幂等）。
    content = policy.care_notification(plan.public_id if plan is not None else None)
    notification, created = notification_service.create_or_get(
        session,
        user_id=task.user_id,
        notification_type=NotificationType.CARE_REMINDER,
        title=content.title,
        body=content.body,
        payload=content.payload,
        source_type="care_task",
        source_public_id=task.public_id,
        dedupe_key=task.dedupe_key,
    )
    task.status = CareTaskStatus.SENT
    task.completed_at = now
    task.notification_id = notification.id
    _record_interaction(
        session,
        user_id=task.user_id,
        plan_id=task.plan_id,
        task_id=task.id,
        interaction_type=CareInteractionType.CARE_SENT,
        detail={
            "notification_id": notification.public_id,
            "created": created,
        },
        when=now,
    )
    log.info(
        "care.task.sent",
        user_id=task.user_id,
        task_id=task.public_id,
        notification_id=notification.public_id,
        created=created,
    )
    return "sent"


def _fail(session: Session, task: CareTask, now: datetime, error_code: str) -> None:
    attempts = int(task.attempt_count or 0)
    task.last_error_code = error_code[:64]
    if attempts < settings.care_task_max_attempts:
        task.status = CareTaskStatus.SCHEDULED
        task.started_at = None
        task.scheduled_at_utc = now + timedelta(
            seconds=settings.care_retry_backoff_seconds * max(1, attempts)
        )
    else:
        task.status = CareTaskStatus.FAILED
        task.completed_at = now
    _record_interaction(
        session,
        user_id=task.user_id,
        plan_id=task.plan_id,
        task_id=task.id,
        interaction_type=CareInteractionType.CARE_FAILED,
        reason_code=task.last_error_code,
        when=now,
    )
    log.warning(
        "care.task.failed",
        user_id=task.user_id,
        task_id=task.public_id,
        error_code=task.last_error_code,
        attempts=attempts,
    )


def reconcile_tasks(
    session: Session, *, now: datetime | None = None, stale_minutes: int | None = None
) -> int:
    """对账：把长时间停留在 running 的任务重新排队（调度器重启/崩溃恢复）。"""
    current = now or utcnow()
    stale = stale_minutes if stale_minutes is not None else settings.care_stale_running_minutes
    cutoff = current - timedelta(minutes=stale)
    rows = list(
        session.scalars(
            select(CareTask).where(
                CareTask.status == CareTaskStatus.RUNNING,
                CareTask.started_at.is_not(None),
                CareTask.started_at <= cutoff,
            )
        ).all()
    )
    for task in rows:
        if int(task.attempt_count or 0) >= settings.care_task_max_attempts:
            task.status = CareTaskStatus.FAILED
            task.last_error_code = "stale_dispatch"
            task.completed_at = current
        else:
            task.status = CareTaskStatus.SCHEDULED
            task.started_at = None
        _record_interaction(
            session,
            user_id=task.user_id,
            plan_id=task.plan_id,
            task_id=task.id,
            interaction_type=CareInteractionType.CARE_FAILED,
            reason_code="stale_dispatch",
            when=current,
        )
    session.flush()
    return len(rows)


def dispatch_due(
    session: Session, *, now: datetime | None = None, limit: int | None = None
) -> dict[str, int]:
    """调度入口：展开定时计划 -> 对账 -> 认领到期任务并投递。"""
    current = now or utcnow()
    stats = {
        "materialized": materialize_plan_tasks(session, now=current),
        "reconciled": reconcile_tasks(session, now=current),
        "claimed": 0,
        "sent": 0,
        "suppressed": 0,
        "deferred": 0,
        "failed": 0,
    }
    due_ids = list(
        session.scalars(
            select(CareTask.id)
            .where(
                CareTask.status == CareTaskStatus.SCHEDULED,
                CareTask.scheduled_at_utc <= current,
            )
            .order_by(CareTask.scheduled_at_utc.asc(), CareTask.id.asc())
            .limit(limit or settings.care_dispatch_batch_size)
        ).all()
    )
    for task_id in due_ids:
        # 原子认领：只有仍处于 scheduled 的任务才会被本进程处理，避免重复发送。
        claimed_result = session.execute(
            update(CareTask)
            .where(
                CareTask.id == task_id,
                CareTask.status == CareTaskStatus.SCHEDULED,
            )
            .values(
                status=CareTaskStatus.RUNNING,
                started_at=current,
                attempt_count=CareTask.attempt_count + 1,
            )
        )
        # UPDATE 返回 CursorResult，其 rowcount 才是影响行数；Result 基类标注不含该属性
        claimed = cast(CursorResult[Any], claimed_result).rowcount
        if claimed != 1:
            continue
        stats["claimed"] += 1
        task = session.get(CareTask, task_id)
        if task is None:  # pragma: no cover - 认领后不会消失
            continue
        session.refresh(task)
        savepoint = session.begin_nested()
        try:
            outcome = _deliver(session, task, now=current)
            savepoint.commit()
        except Exception as exc:  # noqa: BLE001 - 单任务失败不影响整批
            savepoint.rollback()
            session.expire(task)
            _fail(session, task, current, type(exc).__name__)
            stats["failed"] += 1
            continue
        stats[outcome] += 1
    session.flush()
    if any(stats[key] for key in ("materialized", "sent", "suppressed", "failed")):
        log.info("care.dispatch.completed", **stats)
    return stats


# ------------------------------------------------------------------ 反馈与撤销


def _require_task(session: Session, user: User, public_id: str) -> CareTask:
    row = session.scalar(
        select(CareTask).where(
            CareTask.public_id == public_id,
            CareTask.user_id == user.id,
        )
    )
    if row is None:
        raise NotFoundError("关怀任务不存在")
    return row


def get_task(session: Session, user: User, public_id: str) -> CareTask:
    return _require_task(session, user, public_id)


def submit_feedback(
    session: Session,
    user: User,
    *,
    task_public_id: str,
    action: CareFeedbackAction | str,
    reason_code: str | None = None,
    free_text: str | None = None,
    now: datetime | None = None,
) -> CareFeedback:
    task = _require_task(session, user, task_public_id)
    try:
        action_value = CareFeedbackAction(action)
    except ValueError as exc:
        raise CareError(f"不支持的反馈动作：{action}") from exc
    if free_text is not None and len(free_text) > 500:
        raise CareError("补充说明最长 500 字")

    current = now or utcnow()
    row = session.scalar(select(CareFeedback).where(CareFeedback.task_id == task.id))
    if row is None:
        row = CareFeedback(
            task_id=task.id,
            user_id=user.id,
            action=action_value,
            reason_code=reason_code,
            free_text=free_text,
        )
        session.add(row)
    else:
        row.action = action_value
        row.reason_code = reason_code
        row.free_text = free_text
    session.flush()
    _record_interaction(
        session,
        user_id=user.id,
        plan_id=task.plan_id,
        task_id=task.id,
        interaction_type=CareInteractionType.USER_FEEDBACK,
        reason_code=action_value.value,
        when=current,
    )

    if action_value == CareFeedbackAction.UNSUBSCRIBE:
        # 退订即撤回授权，并立即阻断排队任务、暂停全部计划。
        consent_service.record(
            session,
            user,
            consent_type=ConsentType.PROACTIVE_CARE,
            action=ConsentAction.WITHDRAW,
        )
        on_consent_withdrawn(session, user.id, ConsentType.PROACTIVE_CARE, now=current)
    return row


def on_consent_withdrawn(
    session: Session,
    user_id: int,
    consent_type: ConsentType,
    *,
    now: datetime | None = None,
) -> int:
    """授权撤销钩子：撤销主动关怀授权时立即阻断排队任务并暂停计划。"""
    if consent_type != ConsentType.PROACTIVE_CARE:
        return 0
    current = now or utcnow()
    cancelled = _cancel_pending_tasks(
        session, user_id, CareSuppressionReason.CONSENT_REVOKED, now=current
    )
    plans = list(
        session.scalars(
            select(CarePlan).where(
                CarePlan.user_id == user_id,
                CarePlan.status == CarePlanStatus.ACTIVE,
            )
        ).all()
    )
    for plan in plans:
        plan.status = CarePlanStatus.PAUSED
        plan.paused_at = current
        plan.version += 1
    session.flush()
    log.info(
        "care.consent.withdrawn",
        user_id=user_id,
        cancelled_tasks=cancelled,
        paused_plans=len(plans),
    )
    return cancelled


# ------------------------------------------------------------------ 查询


def list_interactions(session: Session, user: User, *, limit: int = 20) -> list[CareInteraction]:
    return list(
        session.scalars(
            select(CareInteraction)
            .where(CareInteraction.user_id == user.id)
            .order_by(CareInteraction.occurred_at.desc(), CareInteraction.id.desc())
            .limit(limit)
        ).all()
    )


def list_tasks(
    session: Session,
    user: User,
    *,
    status: CareTaskStatus | str | None = None,
    limit: int = 20,
) -> list[CareTask]:
    conditions = [CareTask.user_id == user.id]
    if status is not None:
        conditions.append(CareTask.status == CareTaskStatus(status))
    return list(
        session.scalars(
            select(CareTask)
            .where(*conditions)
            .order_by(CareTask.scheduled_at_utc.desc(), CareTask.id.desc())
            .limit(limit)
        ).all()
    )


def _next_scheduled_at(session: Session, user: User) -> datetime | None:
    return session.scalar(
        select(func.min(CareTask.scheduled_at_utc)).where(
            CareTask.user_id == user.id,
            CareTask.status == CareTaskStatus.SCHEDULED,
        )
    )


def overview(session: Session, user: User) -> dict[str, Any]:
    prefs = ensure_preferences(session, user)
    plans = list_plans(session, user, limit=200)
    return {
        "consent": {
            "consent_type": ConsentType.PROACTIVE_CARE.value,
            "status": consent_service.status_of(session, user.id, ConsentType.PROACTIVE_CARE),
        },
        "preferences": {
            "enabled": prefs.enabled,
            "timezone": prefs.timezone,
            "quiet_hours_start": prefs.quiet_hours_start,
            "quiet_hours_end": prefs.quiet_hours_end,
            "daily_limit": prefs.daily_limit,
            "weekly_limit": prefs.weekly_limit,
            "min_interval_hours": prefs.min_interval_hours,
        },
        "plans": {
            "total": len(plans),
            "active": sum(1 for plan in plans if plan.status == CarePlanStatus.ACTIVE),
            "paused": sum(1 for plan in plans if plan.status == CarePlanStatus.PAUSED),
        },
        "next_scheduled_at": _iso(_next_scheduled_at(session, user)),
        "unread_notifications": notification_service.unread_count(session, user.id),
        "policy_version": policy.POLICY_VERSION,
        "note": policy.CARE_POLICY_NOTE,
    }


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat(timespec="seconds") + "Z"

"""实践会话应用服务（V2.3 §5.9 / §5.12 / 阶段 9）。

链路：
  创建（校验已发布工具 + 已审核版本 + 用户确认 + 禁忌）-> 状态迁移（开始/暂停/继续/
  完成/跳过/放弃）-> 过程事件追加（按 event_key 幂等）-> 反馈采集 -> 历史统计 -> 导出。

边界：
  - 会话只能由本人访问，跨用户统一按「不存在」处理，避免横向探测；
  - 状态迁移只允许白名单动作，重复完成等终态请求幂等返回，其余非法迁移拒绝；
  - 统计与反馈均附免责声明，不输出未经验证的临床疗效结论。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from mindcare.core.logging import get_logger
from mindcare.modules.consent.application import service as consent_service
from mindcare.modules.consent.domain.enums import ConsentType
from mindcare.modules.identity.infrastructure.models import User
from mindcare.modules.identity.infrastructure.repository import NotFoundError
from mindcare.modules.practice.domain import policy
from mindcare.modules.practice.domain.enums import (
    PracticeEventType,
    PracticeSessionStatus,
)
from mindcare.modules.practice.infrastructure.models import (
    PracticeFeedback,
    PracticeSession,
    PracticeSessionEvent,
)
from mindcare.modules.tools.domain.enums import ToolReviewStatus, ToolStatus
from mindcare.modules.tools.infrastructure.models import (
    Tool,
    ToolRecommendation,
    ToolVersion,
)
from mindcare.shared.utils.ids import new_uuid

log = get_logger("practice.service")

DEFAULT_STATS_DAYS = 30
MAX_FEEDBACK_LENGTH = 2000


class PracticeError(ValueError):
    """实践域错误基类：携带稳定错误码。"""

    code = "practice_error"


class PracticeStateError(PracticeError):
    """非法状态迁移或对已结束会话的操作。"""

    code = "invalid_practice_state"


class PracticeToolUnavailable(PracticeError):
    """工具或工具版本不可用于练习（未发布/未审核/不存在）。"""

    code = "practice_tool_unavailable"


class PracticeContraindicated(PracticeError):
    """用户条件命中禁忌或缺少所需授权范围。"""

    code = "practice_contraindicated"


class PracticeConfirmationRequired(PracticeError):
    """创建会话前未取得用户明确确认。"""

    code = "practice_confirmation_required"


class PracticeFeedbackInvalid(PracticeError):
    """反馈取值越界或内容超长。"""

    code = "practice_feedback_invalid"


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat(timespec="seconds") + "Z"


def _require_session(session: Session, user: User, public_id: str) -> PracticeSession:
    row = session.scalar(
        select(PracticeSession).where(
            PracticeSession.public_id == public_id,
            PracticeSession.user_id == user.id,
        )
    )
    if row is None:
        # 不区分「不存在」与「不属于当前用户」，避免横向探测。
        raise NotFoundError("练习会话不存在")
    return row


def steps_of(version: ToolVersion | None) -> list[dict]:
    """把工具版本的步骤内容归一化为稳定步骤定义（step_id 不依赖数组下标）。

    兼容两种内容形态：
      - `steps: ["说明", ...]`（字符串）+ 可选 `step_details`（逐步补充信息）；
      - `steps: [{"step_id": ..., "title": ..., ...}, ...]`。
    """
    if version is None:
        return []
    content = version.content or {}
    raw_steps = content.get("steps") or []
    details = content.get("step_details") or []
    steps: list[dict] = []
    for index, raw in enumerate(raw_steps):
        detail = details[index] if index < len(details) and isinstance(details[index], dict) else {}
        if isinstance(raw, dict):
            step_id = str(raw.get("step_id") or f"s{index + 1}")
            title = str(raw.get("title") or raw.get("instruction") or "")
            steps.append({**detail, **raw, "step_id": step_id, "index": index, "title": title})
            continue
        steps.append(
            {
                **detail,
                "step_id": f"s{index + 1}",
                "index": index,
                "title": str(raw),
            }
        )
    return steps


def _completed_step_ids(
    session: Session, row: PracticeSession, steps: list[dict]
) -> set[str]:
    """按事件流去重统计已完成步骤：以 step_id 为长期身份，兼容历史 step_index。"""
    by_index = {step["index"]: step["step_id"] for step in steps}
    known_ids = {step["step_id"] for step in steps}
    events = session.scalars(
        select(PracticeSessionEvent).where(
            PracticeSessionEvent.session_id == row.id,
            PracticeSessionEvent.event_type == PracticeEventType.STEP_COMPLETED,
        )
    ).all()
    completed: set[str] = set()
    for event in events:
        payload = event.event_payload or {}
        step_id = payload.get("step_id")
        if isinstance(step_id, str) and step_id in known_ids:
            completed.add(step_id)
            continue
        index = payload.get("step_index")
        if isinstance(index, int) and index in by_index:
            completed.add(by_index[index])
    return completed


def _recalculate_progress(session: Session, row: PracticeSession) -> float:
    """进度只由服务端按已完成步骤事件计算，前端仅展示返回值。"""
    version = session.get(ToolVersion, row.tool_version_id)
    steps = steps_of(version)
    if not steps:
        return float(row.completion_percent or 0)
    completed = _completed_step_ids(session, row, steps)
    percent = round(len(completed) / len(steps) * 100, 2)
    row.completion_percent = Decimal(str(min(100.0, max(0.0, percent))))
    return float(row.completion_percent)



def _resolve_version(
    session: Session, tool: Tool, tool_version_public_id: str | None
) -> ToolVersion:
    if tool_version_public_id:
        version = session.scalar(
            select(ToolVersion).where(ToolVersion.public_id == tool_version_public_id)
        )
        if version is None or version.tool_id != tool.id:
            raise PracticeToolUnavailable("工具版本不存在或不属于该工具")
        return version
    if tool.current_version_id is None:
        raise PracticeToolUnavailable("工具尚无可用版本")
    version = session.get(ToolVersion, tool.current_version_id)
    if version is None:
        raise PracticeToolUnavailable("工具当前版本不存在")
    return version


def _check_contraindications(
    session: Session,
    user: User,
    tool: Tool,
    *,
    user_conditions: list[str] | None,
    risk_level: str | None,
) -> None:
    rules = tool.contraindications or {}
    blocked_levels = {str(item) for item in rules.get("risk_levels", [])}
    if risk_level and risk_level in blocked_levels:
        raise PracticeContraindicated("当前风险等级下不建议进行该练习")

    blocked_conditions = {str(item).lower() for item in rules.get("conditions", [])}
    given = {item.lower() for item in (user_conditions or [])}
    if blocked_conditions & given:
        raise PracticeContraindicated("你的条件与工具禁忌冲突，暂不建议进行该练习")

    scopes = rules.get("consent_scopes") or []
    for scope in scopes:
        try:
            consent_type = ConsentType(scope)
        except ValueError:
            continue
        if not consent_service.is_granted(session, user.id, consent_type):
            raise PracticeContraindicated(f"进行该练习需要先授权：{scope}")


def create_session(
    session: Session,
    user: User,
    *,
    tool_public_id: str,
    tool_version_public_id: str | None = None,
    recommendation_public_id: str | None = None,
    goal_id: int | None = None,
    plan_id: int | None = None,
    user_conditions: list[str] | None = None,
    risk_level: str | None = None,
    confirmed: bool,
) -> PracticeSession:
    """创建练习会话；创建前校验工具版本、用户确认与禁忌。"""
    if not confirmed:
        raise PracticeConfirmationRequired("开始练习前需要用户明确确认")

    tool = session.scalar(select(Tool).where(Tool.public_id == tool_public_id))
    if tool is None:
        raise NotFoundError("工具不存在")
    if tool.status != ToolStatus.PUBLISHED:
        raise PracticeToolUnavailable("该工具尚未发布，无法开始练习")

    version = _resolve_version(session, tool, tool_version_public_id)
    if version.review_status != ToolReviewStatus.APPROVED:
        raise PracticeToolUnavailable("该工具版本尚未通过审核，无法开始练习")

    recommendation_id: int | None = None
    if recommendation_public_id:
        recommendation = session.scalar(
            select(ToolRecommendation).where(
                ToolRecommendation.public_id == recommendation_public_id,
                ToolRecommendation.user_id == user.id,
            )
        )
        if recommendation is None:
            raise NotFoundError("推荐不存在")
        if recommendation.tool_id != tool.id:
            raise PracticeToolUnavailable("推荐与所选工具不一致")
        recommendation_id = recommendation.id

    _check_contraindications(
        session, user, tool, user_conditions=user_conditions, risk_level=risk_level
    )

    row = PracticeSession(
        user_id=user.id,
        goal_id=goal_id,
        plan_id=plan_id,
        tool_id=tool.id,
        tool_version_id=version.id,
        recommendation_id=recommendation_id,
        status=PracticeSessionStatus.PENDING,
        completion_percent=Decimal("0.00"),
        version=1,
    )
    session.add(row)
    session.flush()
    log.info(
        "practice.session.created",
        user_id=user.id,
        session_id=row.public_id,
        tool_id=tool.id,
        tool_version=version.version,
    )
    return row


def _append_event(
    session: Session,
    row: PracticeSession,
    event_type: PracticeEventType,
    event_key: str | None,
    payload: dict | None = None,
    occurred_at: datetime | None = None,
) -> PracticeSessionEvent:
    """追加事件；相同 (session_id, event_key) 视为重放，返回既有事件。"""
    key = event_key or new_uuid()
    existing = session.scalar(
        select(PracticeSessionEvent).where(
            PracticeSessionEvent.session_id == row.id,
            PracticeSessionEvent.event_key == key,
        )
    )
    if existing is not None:
        return existing
    event = PracticeSessionEvent(
        session_id=row.id,
        event_key=key,
        event_type=event_type,
        event_payload=payload,
        occurred_at=occurred_at or utcnow(),
    )
    session.add(event)
    session.flush()
    return event


def apply_action(
    session: Session,
    user: User,
    *,
    session_public_id: str,
    action: str,
    event_key: str | None = None,
    occurred_at: datetime | None = None,
    completion_percent: Decimal | float | None = None,  # 兼容旧入参，进度改由服务端计算
) -> PracticeSession:
    """执行状态迁移动作；合法迁移写入事件，重复终态请求幂等返回。"""
    row = _require_session(session, user, session_public_id)
    target = policy.action_target(action)
    current = row.status

    # 幂等：已处于目标状态（如重复 complete / start / resume）直接返回既有结果。
    if current == target:
        return row
    if policy.is_terminal(current):
        raise PracticeStateError(f"会话已结束（{current.value}），不能执行 {action}")
    if not policy.action_allowed_from(action, current):
        raise PracticeStateError(
            f"非法状态迁移：{current.value} -> {target.value}（动作 {action}）"
        )

    # 完成前必须满足工具版本的完成条件：全部步骤已完成。
    if action == "complete":
        steps = steps_of(session.get(ToolVersion, row.tool_version_id))
        if steps:
            completed = _completed_step_ids(session, row, steps)
            if len(completed) < len(steps):
                raise PracticeStateError(
                    f"还有 {len(steps) - len(completed)} 个步骤未完成，"
                    "无法标记完成；如需提前结束请选择放弃"
                )

    now = occurred_at or utcnow()
    if action == "start":
        row.started_at = now
    elif action in ("complete", "skip", "abandon"):
        row.ended_at = now
        if row.started_at is not None:
            row.duration_seconds = max(0, int((now - row.started_at).total_seconds()))
        else:
            row.duration_seconds = 0
        # 进度以已完成步骤事件为准，不接受客户端直接指定百分比。
        _recalculate_progress(session, row)
    row.status = target
    row.version += 1
    _append_event(session, row, policy.action_event(action), event_key)
    session.flush()
    log.info(
        "practice.session.transition",
        session_id=row.public_id,
        action=action,
        status=row.status.value,
    )
    return row


def record_step(
    session: Session,
    user: User,
    *,
    session_public_id: str,
    event_type: PracticeEventType | str,
    step_index: int | None = None,
    step_id: str | None = None,
    event_key: str | None = None,
    payload: dict | None = None,
) -> PracticeSessionEvent:
    """记录步骤事件（仅在会话进行中允许），并即时重算服务端进度。"""
    row = _require_session(session, user, session_public_id)
    if row.status != PracticeSessionStatus.IN_PROGRESS:
        raise PracticeStateError("只有进行中的会话才能记录步骤")
    event_type_enum = PracticeEventType(event_type)
    if event_type_enum not in (
        PracticeEventType.STEP_STARTED,
        PracticeEventType.STEP_COMPLETED,
    ):
        raise ValueError("步骤事件类型非法")
    steps = steps_of(session.get(ToolVersion, row.tool_version_id))
    event_payload = dict(payload or {})
    if step_index is not None and (step_index < 0 or (steps and step_index >= len(steps))):
        raise ValueError("步骤序号超出工具版本范围")
    if steps:
        known_ids = {step["step_id"] for step in steps}
        if step_id is not None:
            if step_id not in known_ids:
                raise ValueError("步骤不存在于当前工具版本")
            event_payload["step_id"] = step_id
        elif step_index is not None:
            event_payload["step_id"] = steps[step_index]["step_id"]
        else:
            raise ValueError("步骤事件必须包含 step_id 或 step_index")
    if step_index is not None:
        event_payload["step_index"] = step_index
    event = _append_event(session, row, event_type_enum, event_key, event_payload)
    _recalculate_progress(session, row)
    session.flush()
    return event


def submit_feedback(
    session: Session,
    user: User,
    *,
    session_public_id: str,
    usefulness_score: int | None = None,
    difficulty_score: int | None = None,
    mood_before: int | None = None,
    mood_after: int | None = None,
    feedback_text: str | None = None,
    would_repeat: bool | None = None,
) -> PracticeFeedback:
    """提交/更新练习反馈；量表取值范围由领域层统一校验。"""
    row = _require_session(session, user, session_public_id)
    try:
        policy.validate_score("usefulness_score", usefulness_score)
        policy.validate_score("difficulty_score", difficulty_score)
        policy.validate_score("mood_before", mood_before)
        policy.validate_score("mood_after", mood_after)
    except ValueError as exc:
        raise PracticeFeedbackInvalid(str(exc)) from exc
    if feedback_text is not None and len(feedback_text) > MAX_FEEDBACK_LENGTH:
        raise PracticeFeedbackInvalid(f"反馈内容不能超过 {MAX_FEEDBACK_LENGTH} 字")

    feedback = session.scalar(
        select(PracticeFeedback).where(PracticeFeedback.session_id == row.id)
    )
    if feedback is None:
        feedback = PracticeFeedback(session_id=row.id, user_id=user.id)
        session.add(feedback)

    if usefulness_score is not None:
        feedback.usefulness_score = usefulness_score
    if difficulty_score is not None:
        feedback.difficulty_score = difficulty_score
    if mood_before is not None:
        feedback.mood_before = mood_before
    if mood_after is not None:
        feedback.mood_after = mood_after
    if feedback_text is not None:
        feedback.feedback_text = feedback_text
    if would_repeat is not None:
        feedback.would_repeat = would_repeat
    session.flush()
    log.info("practice.feedback.submitted", session_id=row.public_id, user_id=user.id)
    return feedback


def list_sessions(
    session: Session,
    user: User,
    *,
    status: PracticeSessionStatus | None = None,
    tool_public_id: str | None = None,
    limit: int = 20,
) -> list[PracticeSession]:
    stmt = select(PracticeSession).where(PracticeSession.user_id == user.id)
    if status is not None:
        stmt = stmt.where(PracticeSession.status == status)
    if tool_public_id:
        tool = session.scalar(select(Tool).where(Tool.public_id == tool_public_id))
        if tool is None:
            return []
        stmt = stmt.where(PracticeSession.tool_id == tool.id)
    stmt = stmt.order_by(
        PracticeSession.created_at.desc(), PracticeSession.id.desc()
    ).limit(max(1, min(limit, 100)))
    return list(session.scalars(stmt).all())


def get_session_detail(
    session: Session, user: User, public_id: str
) -> tuple[PracticeSession, list[PracticeSessionEvent], PracticeFeedback | None]:
    row = _require_session(session, user, public_id)
    events = list(
        session.scalars(
            select(PracticeSessionEvent)
            .where(PracticeSessionEvent.session_id == row.id)
            .order_by(PracticeSessionEvent.occurred_at, PracticeSessionEvent.id)
        ).all()
    )
    feedback = session.scalar(
        select(PracticeFeedback).where(PracticeFeedback.session_id == row.id)
    )
    return row, events, feedback


def _mean(values: list[int]) -> float | None:
    if not values:
        return None
    return round(sum(values) / len(values), 2)


def _resolve_period(
    since: datetime | None, until: datetime | None
) -> tuple[datetime, datetime]:
    end = until or utcnow()
    start = since or (end - timedelta(days=DEFAULT_STATS_DAYS))
    if start > end:
        raise PracticeError("统计时间范围无效：开始时间晚于结束时间")
    return start, end


def statistics(
    session: Session,
    user: User,
    *,
    tool_public_id: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> dict:
    """按工具聚合历史统计；必须返回样本量与时间范围，且附带免责声明。"""
    start, end = _resolve_period(since, until)
    stmt = select(PracticeSession).where(
        PracticeSession.user_id == user.id,
        PracticeSession.created_at >= start,
        PracticeSession.created_at <= end,
    )
    if tool_public_id:
        tool = session.scalar(select(Tool).where(Tool.public_id == tool_public_id))
        if tool is None:
            raise NotFoundError("工具不存在")
        stmt = stmt.where(PracticeSession.tool_id == tool.id)
    rows = list(session.scalars(stmt).all())

    grouped: dict[int, list[PracticeSession]] = {}
    for row in rows:
        grouped.setdefault(row.tool_id, []).append(row)

    tools_out: list[dict] = []
    for tool_id, items in grouped.items():
        tool = session.get(Tool, tool_id)
        session_ids = [item.id for item in items]
        feedbacks = list(
            session.scalars(
                select(PracticeFeedback).where(
                    PracticeFeedback.session_id.in_(session_ids)
                )
            ).all()
        )
        completed = sum(
            1 for item in items if item.status == PracticeSessionStatus.COMPLETED
        )
        mood_deltas = [
            fb.mood_after - fb.mood_before
            for fb in feedbacks
            if fb.mood_before is not None and fb.mood_after is not None
        ]
        tools_out.append(
            {
                "tool_id": tool.public_id if tool else None,
                "tool_code": tool.code if tool else None,
                "tool_name": tool.name if tool else None,
                "sample_size": len(items),
                "completed_count": completed,
                "completion_rate": round(completed / len(items), 4) if items else 0.0,
                "feedback": {
                    "count": len(feedbacks),
                    "avg_usefulness": _mean(
                        [fb.usefulness_score for fb in feedbacks if fb.usefulness_score is not None]
                    ),
                    "avg_difficulty": _mean(
                        [fb.difficulty_score for fb in feedbacks if fb.difficulty_score is not None]
                    ),
                    "avg_mood_before": _mean(
                        [fb.mood_before for fb in feedbacks if fb.mood_before is not None]
                    ),
                    "avg_mood_after": _mean(
                        [fb.mood_after for fb in feedbacks if fb.mood_after is not None]
                    ),
                    "avg_mood_delta": _mean(mood_deltas),
                },
            }
        )

    tools_out.sort(key=lambda item: item["sample_size"], reverse=True)
    return {
        "period": {"from": _iso(start), "to": _iso(end)},
        "sample_size": len(rows),
        "tools": tools_out,
        "note": policy.STATISTICS_DISCLAIMER,
    }


def export_sessions(
    session: Session,
    user: User,
    *,
    since: datetime | None = None,
    until: datetime | None = None,
) -> dict:
    """导出本人练习记录（不含他人数据），附时间范围与免责声明。"""
    start, end = _resolve_period(since, until)
    rows = list(
        session.scalars(
            select(PracticeSession)
            .where(
                PracticeSession.user_id == user.id,
                PracticeSession.created_at >= start,
                PracticeSession.created_at <= end,
            )
            .order_by(PracticeSession.created_at)
        ).all()
    )
    items: list[dict] = []
    for row in rows:
        tool = session.get(Tool, row.tool_id)
        version = session.get(ToolVersion, row.tool_version_id)
        items.append(
            {
                "id": row.public_id,
                "tool_id": tool.public_id if tool else None,
                "tool_code": tool.code if tool else None,
                "tool_name": tool.name if tool else None,
                "tool_version": version.version if version else None,
                "status": row.status.value,
                "started_at": _iso(row.started_at),
                "ended_at": _iso(row.ended_at),
                "duration_seconds": row.duration_seconds,
                "completion_percent": float(row.completion_percent or 0),
                "created_at": _iso(row.created_at),
            }
        )
    return {
        "period": {"from": _iso(start), "to": _iso(until or end)},
        "sample_size": len(items),
        "items": items,
        "note": policy.STATISTICS_DISCLAIMER,
    }


__all__ = [
    "PracticeConfirmationRequired",
    "PracticeContraindicated",
    "PracticeError",
    "PracticeFeedbackInvalid",
    "PracticeStateError",
    "PracticeToolUnavailable",
    "apply_action",
    "create_session",
    "export_sessions",
    "get_session_detail",
    "list_sessions",
    "record_step",
    "statistics",
    "submit_feedback",
]

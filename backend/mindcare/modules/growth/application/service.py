"""成长目标应用服务（V2.3 §5.13 / 阶段 3）。

关键约束：
  - 对话只生成 draft 候选，用户确认后才成为 active 目标；
  - 行动项若关联工具，必须是「已发布工具 + 已审核版本」，禁止模型编造工具；
  - 进度只按行动项完成比例计算，并随行动项变化重算；
  - 所有读写以当前用户为作用域，跨用户访问统一按「不存在」返回；
  - `(user_id, idempotency_key)` 唯一，重复提交不产生重复目标。
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from mindcare.core.logging import get_logger
from mindcare.modules.growth.domain import policy
from mindcare.modules.growth.domain.enums import (
    ALLOWED_TRANSITIONS,
    OPEN_STATUSES,
    ActorType,
    GrowthActionStatus,
    GrowthEventType,
    GrowthGoalStatus,
    GrowthSourceType,
)
from mindcare.modules.growth.infrastructure.models import (
    GrowthGoal,
    GrowthGoalAction,
    GrowthGoalEvent,
)
from mindcare.modules.identity.infrastructure.models import User
from mindcare.modules.identity.infrastructure.repository import NotFoundError
from mindcare.modules.tools.application import recommendation as tools_recommendation
from mindcare.modules.tools.domain.enums import (
    RECOMMENDABLE_TOOL_STATUSES,
    RECOMMENDABLE_VERSION_STATUSES,
    RecommendationSurface,
)
from mindcare.modules.tools.infrastructure.models import Tool, ToolVersion

log = get_logger("growth.service")

MAX_LIST_LIMIT = 50
DEFAULT_SUGGESTION_LIMIT = 3


class GrowthError(ValueError):
    """成长目标业务错误（携带机器可读 code）。"""

    code = "growth_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class GrowthStateError(GrowthError):
    code = "growth_invalid_state"


class GrowthConfirmationRequired(GrowthError):
    code = "growth_confirmation_required"


class GrowthToolUnavailable(GrowthError):
    code = "growth_tool_unavailable"


class GrowthVersionConflict(GrowthError):
    code = "growth_version_conflict"


class GrowthLimitExceeded(GrowthError):
    code = "growth_limit_exceeded"


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# ------------------------------------------------------------------ 内部工具


def _require_goal(session: Session, user: User, public_id: str) -> GrowthGoal:
    goal = session.scalar(
        select(GrowthGoal).where(GrowthGoal.public_id == public_id)
    )
    if goal is None or goal.user_id != user.id:
        # 不区分「不存在」与「不属于当前用户」，避免横向探测。
        raise NotFoundError("成长目标不存在")
    return goal


def _require_action(session: Session, goal: GrowthGoal, public_id: str) -> GrowthGoalAction:
    action = session.scalar(
        select(GrowthGoalAction).where(
            GrowthGoalAction.public_id == public_id,
            GrowthGoalAction.goal_id == goal.id,
        )
    )
    if action is None:
        raise NotFoundError("行动项不存在")
    return action


def _add_event(
    session: Session,
    goal: GrowthGoal,
    *,
    event_type: GrowthEventType,
    actor_type: ActorType,
    actor_id: str | None = None,
    reason: str | None = None,
    before: dict | None = None,
    after: dict | None = None,
) -> None:
    session.add(
        GrowthGoalEvent(
            goal_id=goal.id,
            user_id=goal.user_id,
            event_type=event_type.value,
            before_json=before,
            after_json=after,
            actor_type=actor_type.value,
            actor_id=actor_id,
            reason=(reason or "")[:200] or None,
        )
    )


def _ensure_version(goal: GrowthGoal, expected_version: int | None) -> None:
    if expected_version is not None and goal.version != expected_version:
        raise GrowthVersionConflict("成长目标已被更新，请刷新后重试")


def _by_idempotency(
    session: Session, user_id: int, idempotency_key: str | None
) -> GrowthGoal | None:
    if not idempotency_key:
        return None
    return session.scalar(
        select(GrowthGoal).where(
            GrowthGoal.user_id == user_id,
            GrowthGoal.idempotency_key == idempotency_key,
        )
    )


def _clean_title(title: str) -> str:
    text = " ".join((title or "").split())
    if not text:
        raise GrowthError("目标标题不能为空")
    return text[: policy.MAX_TITLE_LENGTH]


def _clean_description(description: str | None) -> str | None:
    if description is None:
        return None
    text = description.strip()
    return text[: policy.MAX_DESCRIPTION_LENGTH] or None


def _resolve_tool(
    session: Session,
    tool_public_id: str,
    tool_version_public_id: str | None,
) -> tuple[Tool, ToolVersion]:
    """行动项只允许关联「已发布工具 + 已审核版本」。"""
    tool = session.scalar(select(Tool).where(Tool.public_id == tool_public_id))
    if tool is None:
        raise NotFoundError("工具不存在")
    if tool.status not in RECOMMENDABLE_TOOL_STATUSES:
        raise GrowthToolUnavailable("该工具未发布，不能作为行动项")

    if tool_version_public_id:
        version = session.scalar(
            select(ToolVersion).where(ToolVersion.public_id == tool_version_public_id)
        )
        if version is None or version.tool_id != tool.id:
            raise GrowthToolUnavailable("工具版本不存在或不属于该工具")
    elif tool.current_version_id is not None:
        version = session.get(ToolVersion, tool.current_version_id)
    else:
        raise GrowthToolUnavailable("工具尚无可用版本")
    if version is None or version.review_status not in RECOMMENDABLE_VERSION_STATUSES:
        raise GrowthToolUnavailable("该工具版本尚未通过审核，不能作为行动项")
    return tool, version


def _actions_of(session: Session, goal: GrowthGoal) -> list[GrowthGoalAction]:
    return list(
        session.scalars(
            select(GrowthGoalAction)
            .where(GrowthGoalAction.goal_id == goal.id)
            .order_by(GrowthGoalAction.order_index.asc(), GrowthGoalAction.id.asc())
        ).all()
    )


def _recalculate_progress(
    session: Session, goal: GrowthGoal, actions: list[GrowthGoalAction] | None = None
) -> float:
    rows = actions if actions is not None else _actions_of(session, goal)
    effective = [row for row in rows if row.status != GrowthActionStatus.SKIPPED]
    completed = [
        row for row in effective if row.status == GrowthActionStatus.COMPLETED
    ]
    value = policy.progress_of(len(effective), len(completed))
    goal.progress_percent = Decimal(str(value))
    return value


# ------------------------------------------------------------------ 写入


def create_goal(
    session: Session,
    user: User,
    *,
    title: str,
    confirmed: bool,
    description: str | None = None,
    target_date: date | None = None,
    idempotency_key: str | None = None,
) -> GrowthGoal:
    """用户手动创建目标：确认即进入 active。"""
    if not confirmed:
        raise GrowthConfirmationRequired("创建成长目标前需要用户明确确认")

    existing = _by_idempotency(session, user.id, idempotency_key)
    if existing is not None:
        return existing

    now = utcnow()
    goal = GrowthGoal(
        user_id=user.id,
        title=_clean_title(title),
        description=_clean_description(description),
        status=GrowthGoalStatus.ACTIVE,
        progress_percent=Decimal("0.00"),
        target_date=target_date,
        source_type=GrowthSourceType.MANUAL,
        idempotency_key=idempotency_key,
        version=1,
        confirmed_at=now,
        started_at=now,
    )
    session.add(goal)
    session.flush()
    _add_event(
        session,
        goal,
        event_type=GrowthEventType.CREATED,
        actor_type=ActorType.USER,
        actor_id=user.public_id,
        after={"status": goal.status.value, "title": goal.title},
    )
    session.flush()
    log.info(
        "growth.goal.created", user_id=user.id, goal_id=goal.public_id, source="manual"
    )
    return goal


def capture_turn(
    session: Session,
    *,
    user_id: int,
    conversation_id: int | None,
    text: str,
    trace_id: str | None = None,
) -> GrowthGoal | None:
    """从对话提取目标候选（draft）；同一会话同一标题不重复创建。"""
    if conversation_id is None:
        return None
    candidate = policy.detect(text)
    if candidate is None:
        return None

    duplicated = session.scalar(
        select(GrowthGoal).where(
            GrowthGoal.user_id == user_id,
            GrowthGoal.source_conversation_id == conversation_id,
            GrowthGoal.status == GrowthGoalStatus.DRAFT,
            GrowthGoal.title == candidate.title,
        )
    )
    if duplicated is not None:
        return duplicated

    goal = GrowthGoal(
        user_id=user_id,
        title=candidate.title,
        description=candidate.description,
        status=GrowthGoalStatus.DRAFT,
        progress_percent=Decimal("0.00"),
        source_type=GrowthSourceType.CONVERSATION,
        source_conversation_id=conversation_id,
        version=1,
    )
    session.add(goal)
    session.flush()
    _add_event(
        session,
        goal,
        event_type=GrowthEventType.CAPTURED,
        actor_type=ActorType.SYSTEM,
        reason="conversation_candidate",
        after={"status": goal.status.value, "title": goal.title},
    )
    session.flush()
    log.info(
        "growth.goal.captured",
        user_id=user_id,
        conversation_id=conversation_id,
        goal_id=goal.public_id,
        trace_id=trace_id,
    )
    return goal


def confirm(
    session: Session,
    user: User,
    public_id: str,
    *,
    expected_version: int | None = None,
) -> GrowthGoal:
    goal = _require_goal(session, user, public_id)
    if goal.status == GrowthGoalStatus.ACTIVE:
        return goal
    if goal.status != GrowthGoalStatus.DRAFT:
        raise GrowthStateError("该目标不在待确认状态")
    _ensure_version(goal, expected_version)

    now = utcnow()
    before = {"status": goal.status.value, "version": goal.version}
    goal.status = GrowthGoalStatus.ACTIVE
    goal.version += 1
    goal.confirmed_at = now
    goal.started_at = now
    _add_event(
        session,
        goal,
        event_type=GrowthEventType.CONFIRMED,
        actor_type=ActorType.USER,
        actor_id=user.public_id,
        before=before,
        after={"status": goal.status.value, "version": goal.version},
    )
    session.flush()
    log.info("growth.goal.confirmed", user_id=user.id, goal_id=goal.public_id)
    return goal


def change_status(
    session: Session,
    user: User,
    public_id: str,
    *,
    target: GrowthGoalStatus,
    expected_version: int | None = None,
    reason: str | None = None,
) -> GrowthGoal:
    goal = _require_goal(session, user, public_id)
    if goal.status == target:
        return goal
    if target not in ALLOWED_TRANSITIONS[goal.status]:
        raise GrowthStateError(
            f"目标状态不允许从 {goal.status.value} 变更为 {target.value}"
        )
    _ensure_version(goal, expected_version)

    now = utcnow()
    before = {"status": goal.status.value, "version": goal.version}
    reopened = target == GrowthGoalStatus.ACTIVE and goal.status in (
        GrowthGoalStatus.COMPLETED,
        GrowthGoalStatus.ABANDONED,
    )
    goal.status = target
    goal.version += 1
    if target == GrowthGoalStatus.COMPLETED:
        goal.completed_at = now
    if target in (GrowthGoalStatus.COMPLETED, GrowthGoalStatus.ABANDONED):
        goal.closed_at = now
    if reopened:
        # 重新开启：清除结束标记，保留历史完成时间语义前先归档到事件中。
        goal.closed_at = None
        goal.completed_at = None
        goal.started_at = goal.started_at or now
        reason = reason or "reopened"
    _add_event(
        session,
        goal,
        event_type=GrowthEventType.STATUS_CHANGED,
        actor_type=ActorType.USER,
        actor_id=user.public_id,
        reason=reason,
        before=before,
        after={
            "status": goal.status.value,
            "version": goal.version,
            "reopened": reopened,
        },
    )
    session.flush()
    log.info(
        "growth.goal.status_changed",
        user_id=user.id,
        goal_id=goal.public_id,
        status=goal.status.value,
    )
    return goal


def update_goal(
    session: Session,
    user: User,
    public_id: str,
    *,
    expected_version: int | None = None,
    title: str | None = None,
    description: str | None = None,
    target_date: date | None = None,
) -> GrowthGoal:
    goal = _require_goal(session, user, public_id)
    if goal.status in (GrowthGoalStatus.COMPLETED, GrowthGoalStatus.ABANDONED):
        raise GrowthStateError("已结束的目标不能再修改；如仍需调整，请先重新开启目标")
    _ensure_version(goal, expected_version)

    before = {
        "title": goal.title,
        "description": goal.description,
        "target_date": goal.target_date.isoformat() if goal.target_date else None,
        "version": goal.version,
    }
    if title is not None:
        goal.title = _clean_title(title)
    if description is not None:
        goal.description = _clean_description(description)
    if target_date is not None:
        goal.target_date = target_date
    goal.version += 1
    _add_event(
        session,
        goal,
        event_type=GrowthEventType.UPDATED,
        actor_type=ActorType.USER,
        actor_id=user.public_id,
        before=before,
        after={
            "title": goal.title,
            "description": goal.description,
            "target_date": goal.target_date.isoformat() if goal.target_date else None,
            "version": goal.version,
        },
    )
    session.flush()
    return goal


def add_action(
    session: Session,
    user: User,
    public_id: str,
    *,
    title: str,
    description: str | None = None,
    tool_public_id: str | None = None,
    tool_version_public_id: str | None = None,
    order_index: int | None = None,
) -> GrowthGoalAction:
    goal = _require_goal(session, user, public_id)
    if goal.status not in OPEN_STATUSES:
        raise GrowthStateError("只有进行中或已暂停的目标可以添加行动项")

    actions = _actions_of(session, goal)
    if len(actions) >= policy.MAX_ACTIONS:
        raise GrowthLimitExceeded(f"单个目标最多 {policy.MAX_ACTIONS} 个行动项")

    tool: Tool | None = None
    version: ToolVersion | None = None
    if tool_public_id:
        tool, version = _resolve_tool(session, tool_public_id, tool_version_public_id)

    action = GrowthGoalAction(
        goal_id=goal.id,
        user_id=user.id,
        title=_clean_title(title),
        description=_clean_description(description),
        tool_id=tool.id if tool else None,
        tool_version_id=version.id if version else None,
        order_index=order_index if order_index is not None else len(actions),
        status=GrowthActionStatus.PENDING,
    )
    session.add(action)
    session.flush()
    _recalculate_progress(session, goal, [*actions, action])
    goal.version += 1
    _add_event(
        session,
        goal,
        event_type=GrowthEventType.ACTION_ADDED,
        actor_type=ActorType.USER,
        actor_id=user.public_id,
        after={
            "action_id": action.public_id,
            "title": action.title,
            "tool_id": tool.public_id if tool else None,
            "tool_version": version.version if version else None,
            "progress_percent": float(goal.progress_percent),
        },
    )
    session.flush()
    log.info(
        "growth.action.added",
        user_id=user.id,
        goal_id=goal.public_id,
        action_id=action.public_id,
        with_tool=tool is not None,
    )
    return action


def set_action_status(
    session: Session,
    user: User,
    public_id: str,
    action_public_id: str,
    *,
    target: GrowthActionStatus,
    practice_session_public_id: str | None = None,
) -> GrowthGoalAction:
    goal = _require_goal(session, user, public_id)
    if goal.status in (GrowthGoalStatus.COMPLETED, GrowthGoalStatus.ABANDONED):
        raise GrowthStateError(
            "已结束的目标不能再变更行动项；如仍需调整，请先重新开启目标"
        )
    action = _require_action(session, goal, action_public_id)
    if action.status == target:
        return action
    if target == GrowthActionStatus.COMPLETED and action.status == GrowthActionStatus.SKIPPED:
        raise GrowthStateError("已跳过的行动项不能再标记完成")

    if practice_session_public_id:
        from mindcare.modules.practice.infrastructure.models import PracticeSession

        practice = session.scalar(
            select(PracticeSession).where(
                PracticeSession.public_id == practice_session_public_id,
                PracticeSession.user_id == user.id,
            )
        )
        if practice is None:
            raise NotFoundError("练习会话不存在")
        action.practice_session_id = practice.id

    before = {"status": action.status.value}
    action.status = target
    action.completed_at = utcnow() if target == GrowthActionStatus.COMPLETED else None
    actions = _actions_of(session, goal)
    progress = _recalculate_progress(session, goal, actions)
    goal.version += 1
    _add_event(
        session,
        goal,
        event_type=(
            GrowthEventType.ACTION_COMPLETED
            if target == GrowthActionStatus.COMPLETED
            else GrowthEventType.ACTION_SKIPPED
        ),
        actor_type=ActorType.USER,
        actor_id=user.public_id,
        before=before,
        after={
            "action_id": action.public_id,
            "status": action.status.value,
            "progress_percent": progress,
        },
    )
    session.flush()
    log.info(
        "growth.action.status_changed",
        user_id=user.id,
        goal_id=goal.public_id,
        action_id=action.public_id,
        status=action.status.value,
        progress_percent=progress,
    )
    return action


def update_action(
    session: Session,
    user: User,
    public_id: str,
    action_public_id: str,
    *,
    title: str | None = None,
    description: str | None = None,
    order_index: int | None = None,
) -> GrowthGoalAction:
    """编辑未完成行动项；已结束目标需先重新开启。"""
    goal = _require_goal(session, user, public_id)
    if goal.status not in OPEN_STATUSES:
        raise GrowthStateError(
            "已结束的目标不能再修改行动项；如仍需调整，请先重新开启目标"
        )
    action = _require_action(session, goal, action_public_id)
    if action.status in (GrowthActionStatus.COMPLETED, GrowthActionStatus.SKIPPED):
        raise GrowthStateError("已完成或已跳过的行动项不能修改")
    if title is None and description is None and order_index is None:
        raise GrowthError("没有需要更新的字段")

    before = {
        "action_id": action.public_id,
        "title": action.title,
        "description": action.description,
        "order_index": action.order_index,
    }
    if title is not None:
        action.title = _clean_title(title)
    if description is not None:
        action.description = _clean_description(description)
    if order_index is not None:
        ordered = [row for row in _actions_of(session, goal) if row.id != action.id]
        position = max(0, min(order_index, len(ordered)))
        ordered.insert(position, action)
        for index, row in enumerate(ordered):
            row.order_index = index

    goal.version += 1
    _add_event(
        session,
        goal,
        event_type=GrowthEventType.ACTION_UPDATED,
        actor_type=ActorType.USER,
        actor_id=user.public_id,
        before=before,
        after={
            "action_id": action.public_id,
            "title": action.title,
            "description": action.description,
            "order_index": action.order_index,
        },
    )
    session.flush()
    log.info(
        "growth.action.updated",
        user_id=user.id,
        goal_id=goal.public_id,
        action_id=action.public_id,
    )
    return action


def delete_action(
    session: Session,
    user: User,
    public_id: str,
    action_public_id: str,
) -> float:
    """删除未完成行动项并重算进度；返回删除后的进度百分比。"""
    goal = _require_goal(session, user, public_id)
    if goal.status not in OPEN_STATUSES:
        raise GrowthStateError(
            "已结束的目标不能再删除行动项；如仍需调整，请先重新开启目标"
        )
    action = _require_action(session, goal, action_public_id)
    if action.status == GrowthActionStatus.COMPLETED:
        raise GrowthStateError("已完成的行动项不能删除")

    remaining = [row for row in _actions_of(session, goal) if row.id != action.id]
    session.delete(action)
    for index, row in enumerate(remaining):
        row.order_index = index
    progress = _recalculate_progress(session, goal, remaining)
    goal.version += 1
    _add_event(
        session,
        goal,
        event_type=GrowthEventType.ACTION_DELETED,
        actor_type=ActorType.USER,
        actor_id=user.public_id,
        before={"action_id": action.public_id, "title": action.title},
        after={"progress_percent": progress},
    )
    session.flush()
    log.info(
        "growth.action.deleted",
        user_id=user.id,
        goal_id=goal.public_id,
        action_id=action_public_id,
    )
    return progress


# ------------------------------------------------------------------ 读取


def list_goals(
    session: Session,
    user: User,
    *,
    status: GrowthGoalStatus | None = None,
    limit: int = 20,
) -> list[GrowthGoal]:
    stmt = select(GrowthGoal).where(GrowthGoal.user_id == user.id)
    if status is not None:
        stmt = stmt.where(GrowthGoal.status == status)
    else:
        # 未确认的候选只出现在 /goals/candidates，不混入目标列表。
        stmt = stmt.where(GrowthGoal.status != GrowthGoalStatus.DRAFT)
    stmt = stmt.order_by(GrowthGoal.updated_at.desc(), GrowthGoal.id.desc()).limit(
        max(1, min(limit, MAX_LIST_LIMIT))
    )
    return list(session.scalars(stmt).all())


def list_candidates(session: Session, user: User, *, limit: int = 20) -> list[GrowthGoal]:
    return list_goals(session, user, status=GrowthGoalStatus.DRAFT, limit=limit)


def get_detail(
    session: Session, user: User, public_id: str
) -> tuple[GrowthGoal, list[GrowthGoalAction], list[GrowthGoalEvent]]:
    goal = _require_goal(session, user, public_id)
    actions = _actions_of(session, goal)
    events = list(
        session.scalars(
            select(GrowthGoalEvent)
            .where(GrowthGoalEvent.goal_id == goal.id)
            .order_by(GrowthGoalEvent.id.asc())
        ).all()
    )
    return goal, actions, events


def suggest_tools(
    session: Session,
    user: User,
    public_id: str,
    *,
    limit: int = DEFAULT_SUGGESTION_LIMIT,
) -> list[dict]:
    """按目标标题从「已发布 + 已审核」工具库推荐，模型不参与编造工具。"""
    goal = _require_goal(session, user, public_id)
    outcome = tools_recommendation.recommend(
        session,
        user,
        surface=RecommendationSurface.HOME,
        goal_text=goal.title,
        limit=limit,
    )
    result: list[dict] = []
    for item in outcome.items:
        tool = session.get(Tool, item.tool_id)
        version = session.get(ToolVersion, item.tool_version_id)
        result.append(
            {
                "recommendation_id": item.public_id,
                "tool_id": tool.public_id if tool else "",
                "tool_name": tool.name if tool else None,
                "tool_version": version.version if version else None,
                "reason_codes": list(item.reason_codes or []),
                "reason_text": item.reason_text,
                "estimated_duration_minutes": (
                    tool.estimated_duration_minutes if tool else None
                ),
            }
        )
    return result

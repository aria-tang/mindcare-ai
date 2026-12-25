"""成长目标接口（V2.3 §5.13 / 阶段 3）。

边界：
  - 对话产生的目标只作为 draft 候选返回，确认后才进入进行中；
  - 行动项若关联工具，必须是已发布且审核通过的工具版本；
  - 工具建议只来自结构化工具库，不接受客户端自行指定「推荐结果」；
  - 所有接口只作用于当前用户自己的目标，跨用户统一按「不存在」返回；
  - 进度由行动项完成比例推导，不输出疗效结论。
"""

from __future__ import annotations

from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from mindcare.modules.conversation.infrastructure.models import Conversation
from mindcare.modules.growth.application import service as growth_service
from mindcare.modules.growth.domain import policy
from mindcare.modules.growth.domain.enums import (
    GrowthActionStatus,
    GrowthGoalStatus,
)
from mindcare.modules.growth.infrastructure.models import (
    GrowthGoal,
    GrowthGoalAction,
    GrowthGoalEvent,
)
from mindcare.modules.identity.api.deps import current_user, db_session
from mindcare.modules.identity.infrastructure.models import User
from mindcare.modules.identity.infrastructure.repository import NotFoundError
from mindcare.modules.practice.infrastructure.models import PracticeSession
from mindcare.modules.tools.infrastructure.models import Tool, ToolVersion

router = APIRouter(prefix="/api/v1/growth", tags=["growth"])


# ------------------------------------------------------------------ Schemas


class GoalCreateIn(BaseModel):
    title: str = Field(min_length=1, max_length=policy.MAX_TITLE_LENGTH)
    description: str | None = Field(default=None, max_length=policy.MAX_DESCRIPTION_LENGTH)
    target_date: date | None = None
    idempotency_key: str | None = Field(default=None, max_length=64)
    # 创建目标前必须取得用户明确确认。
    confirmed: bool


class GoalUpdateIn(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=policy.MAX_TITLE_LENGTH)
    description: str | None = Field(default=None, max_length=policy.MAX_DESCRIPTION_LENGTH)
    target_date: date | None = None
    expected_version: int | None = Field(default=None, ge=1)


class ConfirmIn(BaseModel):
    expected_version: int | None = Field(default=None, ge=1)


class StatusIn(BaseModel):
    status: GrowthGoalStatus
    expected_version: int | None = Field(default=None, ge=1)
    reason: str | None = Field(default=None, max_length=200)


class ActionCreateIn(BaseModel):
    title: str = Field(min_length=1, max_length=policy.MAX_TITLE_LENGTH)
    description: str | None = Field(default=None, max_length=policy.MAX_DESCRIPTION_LENGTH)
    tool_id: str | None = None
    tool_version_id: str | None = None
    order_index: int | None = Field(default=None, ge=0)


class ActionUpdateIn(BaseModel):
    status: GrowthActionStatus | None = None
    practice_session_id: str | None = None
    title: str | None = Field(default=None, min_length=1, max_length=policy.MAX_TITLE_LENGTH)
    description: str | None = Field(default=None, max_length=policy.MAX_DESCRIPTION_LENGTH)
    order_index: int | None = Field(default=None, ge=0)


class ActionOut(BaseModel):
    id: str
    title: str
    description: str | None
    tool_id: str | None
    tool_name: str | None
    tool_version: str | None
    order_index: int
    status: str
    completed_at: str | None
    practice_session_id: str | None


class GoalOut(BaseModel):
    id: str
    title: str
    description: str | None
    status: str
    progress_percent: float
    target_date: str | None
    source_type: str
    source_conversation_id: str | None
    confirmed_at: str | None
    started_at: str | None
    completed_at: str | None
    version: int
    created_at: str | None
    updated_at: str | None


class GoalListOut(BaseModel):
    items: list[GoalOut]
    total: int
    note: str


class EventOut(BaseModel):
    id: str
    event_type: str
    actor_type: str
    reason: str | None
    before: dict | None
    after: dict | None
    created_at: str | None


class GoalDetailOut(BaseModel):
    goal: GoalOut
    actions: list[ActionOut]
    events: list[EventOut]
    note: str


class SuggestionOut(BaseModel):
    recommendation_id: str
    tool_id: str
    tool_name: str | None
    tool_version: str | None
    reason_codes: list[str]
    reason_text: str | None
    estimated_duration_minutes: int | None


class SuggestionListOut(BaseModel):
    goal_id: str
    items: list[SuggestionOut]
    note: str


class PolicyOut(BaseModel):
    policy_version: str
    progress_note: str
    candidate_note: str


# ------------------------------------------------------------------ Helpers


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat(timespec="seconds") + "Z"


def _error(exc: Exception) -> HTTPException:
    if isinstance(exc, NotFoundError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "not_found", "message": str(exc)},
        )
    if isinstance(exc, growth_service.GrowthError):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": exc.code, "message": str(exc)},
        )
    if isinstance(exc, ValueError):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "invalid_growth", "message": str(exc)},
        )
    raise exc


def _conversation_public_id(session: Session, goal: GrowthGoal) -> str | None:
    if goal.source_conversation_id is None:
        return None
    conversation = session.get(Conversation, goal.source_conversation_id)
    return conversation.public_id if conversation else None


def _goal_out(session: Session, goal: GrowthGoal) -> GoalOut:
    return GoalOut(
        id=goal.public_id,
        title=goal.title,
        description=goal.description,
        status=goal.status.value,
        progress_percent=float(goal.progress_percent or 0),
        target_date=goal.target_date.isoformat() if goal.target_date else None,
        source_type=goal.source_type.value,
        source_conversation_id=_conversation_public_id(session, goal),
        confirmed_at=_iso(goal.confirmed_at),
        started_at=_iso(goal.started_at),
        completed_at=_iso(goal.completed_at),
        version=goal.version,
        created_at=_iso(goal.created_at),
        updated_at=_iso(goal.updated_at),
    )


def _action_out(session: Session, action: GrowthGoalAction) -> ActionOut:
    tool = session.get(Tool, action.tool_id) if action.tool_id else None
    version = (
        session.get(ToolVersion, action.tool_version_id)
        if action.tool_version_id
        else None
    )
    practice = (
        session.get(PracticeSession, action.practice_session_id)
        if action.practice_session_id
        else None
    )
    return ActionOut(
        id=action.public_id,
        title=action.title,
        description=action.description,
        tool_id=tool.public_id if tool else None,
        tool_name=tool.name if tool else None,
        tool_version=version.version if version else None,
        order_index=action.order_index,
        status=action.status.value,
        completed_at=_iso(action.completed_at),
        practice_session_id=practice.public_id if practice else None,
    )


def _event_out(event: GrowthGoalEvent) -> EventOut:
    return EventOut(
        id=event.public_id,
        event_type=event.event_type,
        actor_type=event.actor_type,
        reason=event.reason,
        before=event.before_json,
        after=event.after_json,
        created_at=_iso(event.created_at),
    )


# ------------------------------------------------------------------ 契约


@router.get("/policy", response_model=PolicyOut)
def get_policy(_: User = Depends(current_user)) -> PolicyOut:
    return PolicyOut(
        policy_version="growth-policy-v1",
        progress_note=policy.PROGRESS_NOTE,
        candidate_note=policy.GOAL_DISCLAIMER,
    )


@router.post("/goals", response_model=GoalOut, status_code=status.HTTP_201_CREATED)
def create_goal(
    payload: GoalCreateIn,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> GoalOut:
    try:
        goal = growth_service.create_goal(
            session,
            user,
            title=payload.title,
            confirmed=payload.confirmed,
            description=payload.description,
            target_date=payload.target_date,
            idempotency_key=payload.idempotency_key,
        )
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        raise _error(exc) from exc
    body = _goal_out(session, goal)
    session.commit()
    return body


@router.get("/goals/candidates", response_model=GoalListOut)
def list_candidates(
    limit: int = Query(default=20, ge=1, le=50),
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> GoalListOut:
    rows = growth_service.list_candidates(session, user, limit=limit)
    return GoalListOut(
        items=[_goal_out(session, row) for row in rows],
        total=len(rows),
        note=policy.GOAL_DISCLAIMER,
    )


@router.get("/goals", response_model=GoalListOut)
def list_goals(
    goal_status: GrowthGoalStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=20, ge=1, le=50),
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> GoalListOut:
    rows = growth_service.list_goals(session, user, status=goal_status, limit=limit)
    return GoalListOut(
        items=[_goal_out(session, row) for row in rows],
        total=len(rows),
        note=policy.PROGRESS_NOTE,
    )


@router.get("/goals/{goal_id}", response_model=GoalDetailOut)
def get_goal(
    goal_id: str,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> GoalDetailOut:
    try:
        goal, actions, events = growth_service.get_detail(session, user, goal_id)
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc
    return GoalDetailOut(
        goal=_goal_out(session, goal),
        actions=[_action_out(session, action) for action in actions],
        events=[_event_out(event) for event in events],
        note=policy.PROGRESS_NOTE,
    )


@router.patch("/goals/{goal_id}", response_model=GoalOut)
def update_goal(
    goal_id: str,
    payload: GoalUpdateIn,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> GoalOut:
    try:
        goal = growth_service.update_goal(
            session,
            user,
            goal_id,
            expected_version=payload.expected_version,
            title=payload.title,
            description=payload.description,
            target_date=payload.target_date,
        )
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        raise _error(exc) from exc
    body = _goal_out(session, goal)
    session.commit()
    return body


@router.post("/goals/{goal_id}/confirm", response_model=GoalOut)
def confirm_goal(
    goal_id: str,
    payload: ConfirmIn | None = None,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> GoalOut:
    try:
        goal = growth_service.confirm(
            session,
            user,
            goal_id,
            expected_version=(payload or ConfirmIn()).expected_version,
        )
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        raise _error(exc) from exc
    body = _goal_out(session, goal)
    session.commit()
    return body


@router.post("/goals/{goal_id}/status", response_model=GoalOut)
def change_status(
    goal_id: str,
    payload: StatusIn,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> GoalOut:
    try:
        goal = growth_service.change_status(
            session,
            user,
            goal_id,
            target=payload.status,
            expected_version=payload.expected_version,
            reason=payload.reason,
        )
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        raise _error(exc) from exc
    body = _goal_out(session, goal)
    session.commit()
    return body


@router.post(
    "/goals/{goal_id}/actions", response_model=ActionOut, status_code=status.HTTP_201_CREATED
)
def add_action(
    goal_id: str,
    payload: ActionCreateIn,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> ActionOut:
    try:
        action = growth_service.add_action(
            session,
            user,
            goal_id,
            title=payload.title,
            description=payload.description,
            tool_public_id=payload.tool_id,
            tool_version_public_id=payload.tool_version_id,
            order_index=payload.order_index,
        )
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        raise _error(exc) from exc
    body = _action_out(session, action)
    session.commit()
    return body


@router.patch("/goals/{goal_id}/actions/{action_id}", response_model=ActionOut)
def change_action(
    goal_id: str,
    action_id: str,
    payload: ActionUpdateIn,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> ActionOut:
    try:
        if payload.status is not None:
            action = growth_service.set_action_status(
                session,
                user,
                goal_id,
                action_id,
                target=payload.status,
                practice_session_public_id=payload.practice_session_id,
            )
        elif (
            payload.title is not None
            or payload.description is not None
            or payload.order_index is not None
        ):
            action = growth_service.update_action(
                session,
                user,
                goal_id,
                action_id,
                title=payload.title,
                description=payload.description,
                order_index=payload.order_index,
            )
        else:
            raise growth_service.GrowthError("没有需要更新的字段")
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        raise _error(exc) from exc
    body = _action_out(session, action)
    session.commit()
    return body


@router.delete(
    "/goals/{goal_id}/actions/{action_id}", status_code=status.HTTP_204_NO_CONTENT
)
def delete_action(
    goal_id: str,
    action_id: str,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> None:
    try:
        growth_service.delete_action(session, user, goal_id, action_id)
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        raise _error(exc) from exc
    session.commit()


@router.get("/goals/{goal_id}/suggestions", response_model=SuggestionListOut)
def suggest_tools(
    goal_id: str,
    limit: int = Query(default=3, ge=1, le=10),
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> SuggestionListOut:
    try:
        items = growth_service.suggest_tools(session, user, goal_id, limit=limit)
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        raise _error(exc) from exc
    session.commit()
    return SuggestionListOut(
        goal_id=goal_id,
        items=[SuggestionOut(**item) for item in items],
        note="建议只来自已发布并审核通过的工具库，你可随时忽略或拒绝。",
    )

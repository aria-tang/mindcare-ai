"""主动关怀 API（V2.3 §12.3.8 / 阶段 10）。

路由：
  - GET  /care/overview            关怀总览（授权/偏好/计划/下次排期/未读）
  - GET  /care/preferences         关怀偏好
  - PATCH /care/preferences        更新启停、时区、静默时段与频控
  - GET/POST /care/plans           计划列表与创建
  - GET/PATCH /care/plans/{id}     计划详情与编辑
  - POST /care/plans/{id}/pause|resume|cancel  计划状态控制
  - POST /care/events              情境事件上报（业务模块调用，按 event_key 去重）
  - GET  /care/tasks/{id}          任务详情
  - POST /care/tasks/{id}/feedback 反馈（含退订即撤销授权）
  - GET  /care/interactions        互动历史

所有跨用户访问统一按「不存在」返回 404，避免横向探测。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from mindcare.modules.care.application import service
from mindcare.modules.care.domain import policy
from mindcare.modules.care.domain.enums import CareFeedbackAction, CareTaskStatus
from mindcare.modules.care.infrastructure.models import (
    CareFeedback,
    CareInteraction,
    CarePlan,
    CarePreference,
    CareTask,
)
from mindcare.modules.identity.api.deps import current_user, db_session
from mindcare.modules.identity.infrastructure.models import User
from mindcare.modules.identity.infrastructure.repository import NotFoundError

router = APIRouter(prefix="/api/v1/care", tags=["care"])


def _error(code: str, message: str, status_code: int = 422) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message})


def _handle(exc: Exception) -> HTTPException:
    if isinstance(exc, NotFoundError):
        return _error("not_found", str(exc), 404)
    if isinstance(exc, service.CareError):
        return _error(exc.code, str(exc))
    return _error("care_error", str(exc))


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat(timespec="seconds") + "Z"


# ------------------------------------------------------------------ 视图


def _preference_view(row: CarePreference) -> dict[str, Any]:
    return {
        "enabled": row.enabled,
        "timezone": row.timezone,
        "quiet_hours_start": row.quiet_hours_start,
        "quiet_hours_end": row.quiet_hours_end,
        "daily_limit": row.daily_limit,
        "weekly_limit": row.weekly_limit,
        "min_interval_hours": row.min_interval_hours,
        "version": row.version,
        "policy_version": policy.POLICY_VERSION,
        "note": policy.CARE_POLICY_NOTE,
    }


def _plan_view(row: CarePlan) -> dict[str, Any]:
    return {
        "id": row.public_id,
        "name": row.name,
        "trigger_type": row.trigger_type.value,
        "schedule": row.schedule_config,
        "context": row.context_config,
        "status": row.status.value,
        "timezone": row.timezone,
        "version": row.version,
        "paused_at": _iso(row.paused_at),
        "cancelled_at": _iso(row.cancelled_at),
        "created_at": _iso(row.created_at),
    }


def _task_view(row: CareTask) -> dict[str, Any]:
    return {
        "id": row.public_id,
        "status": row.status.value,
        "source": row.source.value,
        "scheduled_at": _iso(row.scheduled_at_utc),
        "timezone": row.timezone_snapshot,
        "attempt_count": row.attempt_count,
        "suppression_reason": row.suppression_reason,
        "last_error_code": row.last_error_code,
        "completed_at": _iso(row.completed_at),
    }


def _interaction_view(row: CareInteraction) -> dict[str, Any]:
    return {
        "id": row.public_id,
        "interaction_type": row.interaction_type.value,
        "reason_code": row.reason_code,
        "detail": row.detail,
        "occurred_at": _iso(row.occurred_at),
    }


def _feedback_view(row: CareFeedback, task_public_id: str) -> dict[str, Any]:
    return {
        "id": row.public_id,
        "task_id": task_public_id,
        "action": row.action.value,
        "reason_code": row.reason_code,
        "free_text": row.free_text,
        "created_at": _iso(row.created_at),
    }


# ------------------------------------------------------------------ 偏好


class PreferenceUpdate(BaseModel):
    enabled: bool | None = None
    timezone: str | None = Field(default=None, max_length=64)
    quiet_hours_start: str | None = Field(default=None, max_length=5)
    quiet_hours_end: str | None = Field(default=None, max_length=5)
    daily_limit: int | None = Field(default=None, ge=1, le=20)
    weekly_limit: int | None = Field(default=None, ge=1, le=100)
    min_interval_hours: int | None = Field(default=None, ge=0, le=168)


@router.get("/overview")
def get_overview(
    user: User = Depends(current_user), session: Session = Depends(db_session)
) -> dict[str, Any]:
    return service.overview(session, user)


@router.get("/preferences")
def get_preferences(
    user: User = Depends(current_user), session: Session = Depends(db_session)
) -> dict[str, Any]:
    return _preference_view(service.ensure_preferences(session, user))


@router.patch("/preferences")
def patch_preferences(
    payload: PreferenceUpdate,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> dict[str, Any]:
    try:
        row = service.update_preferences(session, user, **payload.model_dump(exclude_unset=True))
    except Exception as exc:  # noqa: BLE001 - 统一映射为稳定错误码
        raise _handle(exc) from exc
    session.commit()
    return _preference_view(row)


# ------------------------------------------------------------------ 计划


class PlanCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    trigger_type: Literal["scheduled", "contextual"]
    times: list[str] | None = None
    weekdays: list[int] | None = None
    event: str | None = None
    cooldown_hours: int | None = Field(default=None, ge=1, le=168)
    timezone: str | None = Field(default=None, max_length=64)


class PlanUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    times: list[str] | None = None
    weekdays: list[int] | None = None
    event: str | None = None
    cooldown_hours: int | None = Field(default=None, ge=1, le=168)
    timezone: str | None = Field(default=None, max_length=64)


@router.get("/plans")
def list_plans(
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> dict[str, Any]:
    rows = service.list_plans(session, user, limit=limit)
    return {"items": [_plan_view(row) for row in rows], "total": len(rows)}


@router.post("/plans", status_code=201)
def create_plan(
    payload: PlanCreate,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> dict[str, Any]:
    try:
        row = service.create_plan(
            session,
            user,
            name=payload.name,
            trigger_type=payload.trigger_type,
            times=payload.times,
            weekdays=payload.weekdays,
            event=payload.event,
            cooldown_hours=payload.cooldown_hours,
            timezone=payload.timezone,
        )
    except Exception as exc:  # noqa: BLE001
        raise _handle(exc) from exc
    session.commit()
    return _plan_view(row)


@router.get("/plans/{plan_id}")
def get_plan(
    plan_id: str,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> dict[str, Any]:
    try:
        return _plan_view(service.get_plan(session, user, plan_id))
    except Exception as exc:  # noqa: BLE001
        raise _handle(exc) from exc


@router.patch("/plans/{plan_id}")
def patch_plan(
    plan_id: str,
    payload: PlanUpdate,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> dict[str, Any]:
    try:
        row = service.update_plan(session, user, plan_id, **payload.model_dump(exclude_unset=True))
    except Exception as exc:  # noqa: BLE001
        raise _handle(exc) from exc
    session.commit()
    return _plan_view(row)


@router.post("/plans/{plan_id}/pause")
def pause_plan(
    plan_id: str,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> dict[str, Any]:
    try:
        row = service.pause_plan(session, user, plan_id)
    except Exception as exc:  # noqa: BLE001
        raise _handle(exc) from exc
    session.commit()
    return _plan_view(row)


@router.post("/plans/{plan_id}/resume")
def resume_plan(
    plan_id: str,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> dict[str, Any]:
    try:
        row = service.resume_plan(session, user, plan_id)
    except Exception as exc:  # noqa: BLE001
        raise _handle(exc) from exc
    session.commit()
    return _plan_view(row)


@router.post("/plans/{plan_id}/cancel")
def cancel_plan(
    plan_id: str,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> dict[str, Any]:
    try:
        row = service.cancel_plan(session, user, plan_id)
    except Exception as exc:  # noqa: BLE001
        raise _handle(exc) from exc
    session.commit()
    return _plan_view(row)


# ------------------------------------------------------------------ 情境事件与任务


class ContextEventCreate(BaseModel):
    event_type: str = Field(min_length=1, max_length=40)
    event_key: str = Field(min_length=1, max_length=64)
    occurred_at: datetime | None = None


@router.post("/events", status_code=202)
def create_event(
    payload: ContextEventCreate,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> dict[str, Any]:
    try:
        tasks = service.handle_context_event(
            session,
            user,
            event_type=payload.event_type,
            event_key=payload.event_key,
        )
    except Exception as exc:  # noqa: BLE001
        raise _handle(exc) from exc
    session.commit()
    return {
        "accepted": True,
        "scheduled_tasks": len(tasks),
        "tasks": [_task_view(row) for row in tasks],
    }


@router.get("/tasks/{task_id}")
def get_task(
    task_id: str,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> dict[str, Any]:
    try:
        return _task_view(service.get_task(session, user, task_id))
    except Exception as exc:  # noqa: BLE001
        raise _handle(exc) from exc


class FeedbackCreate(BaseModel):
    action: CareFeedbackAction
    reason_code: str | None = Field(default=None, max_length=40)
    free_text: str | None = Field(default=None, max_length=500)


@router.post("/tasks/{task_id}/feedback")
def submit_feedback(
    task_id: str,
    payload: FeedbackCreate,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> dict[str, Any]:
    try:
        row = service.submit_feedback(
            session,
            user,
            task_public_id=task_id,
            action=payload.action,
            reason_code=payload.reason_code,
            free_text=payload.free_text,
        )
    except Exception as exc:  # noqa: BLE001
        raise _handle(exc) from exc
    session.commit()
    return _feedback_view(row, task_id)


@router.get("/interactions")
def list_interactions(
    limit: int = Query(default=20, ge=1, le=100),
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> dict[str, Any]:
    rows = service.list_interactions(session, user, limit=limit)
    return {"items": [_interaction_view(row) for row in rows], "total": len(rows)}


@router.get("/tasks")
def list_tasks(
    status: CareTaskStatus | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> dict[str, Any]:
    rows = service.list_tasks(session, user, status=status, limit=limit)
    return {"items": [_task_view(row) for row in rows], "total": len(rows)}

"""练习会话接口（V2.3 §5.12 / §14.6 / 阶段 9）。

边界：
  - 所有接口只作用于当前用户自己的会话，跨用户统一按「不存在」返回；
  - 状态迁移只通过动作接口（start/pause/resume/complete/skip/abandon）驱动；
  - 反馈量表范围与方向在此契约中定义，自评不等同临床疗效；
  - 历史统计必须返回样本量与时间范围，并附免责声明。
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from mindcare.modules.identity.api.deps import current_user, db_session
from mindcare.modules.identity.infrastructure.models import User
from mindcare.modules.identity.infrastructure.repository import NotFoundError
from mindcare.modules.practice.application import service as practice_service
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
from mindcare.modules.tools.infrastructure.models import Tool, ToolVersion

router = APIRouter(prefix="/api/v1/practice", tags=["practice"])


# ------------------------------------------------------------------ Schemas


class ScaleOut(BaseModel):
    key: str
    label: str
    min: int
    max: int
    direction: str
    description: str


class ScalesOut(BaseModel):
    scales: list[ScaleOut]
    policy_version: str
    note: str


class SessionCreateIn(BaseModel):
    tool_id: str = Field(min_length=1)
    tool_version_id: str | None = None
    recommendation_id: str | None = None
    user_conditions: list[str] | None = None
    risk_level: str | None = Field(default=None, max_length=8)
    # 创建会话前必须取得用户明确确认（§14.6.1）。
    confirmed: bool


class ActionIn(BaseModel):
    event_key: str | None = Field(default=None, max_length=36)
    occurred_at: datetime | None = None
    completion_percent: float | None = Field(default=None, ge=0, le=100)


class StepIn(BaseModel):
    event_type: PracticeEventType
    step_id: str | None = Field(default=None, max_length=64)
    step_index: int | None = Field(default=None, ge=0)
    event_key: str | None = Field(default=None, max_length=36)
    payload: dict | None = None


class FeedbackIn(BaseModel):
    usefulness_score: int | None = Field(default=None, ge=1, le=5)
    difficulty_score: int | None = Field(default=None, ge=1, le=5)
    mood_before: int | None = Field(default=None, ge=1, le=5)
    mood_after: int | None = Field(default=None, ge=1, le=5)
    feedback_text: str | None = Field(default=None, max_length=2000)
    would_repeat: bool | None = None


class FeedbackOut(BaseModel):
    session_id: str
    usefulness_score: int | None
    difficulty_score: int | None
    mood_before: int | None
    mood_after: int | None
    feedback_text: str | None
    would_repeat: bool | None
    note: str


class EventOut(BaseModel):
    id: str
    event_type: str
    event_key: str
    occurred_at: str | None
    payload: dict | None


class SessionOut(BaseModel):
    id: str
    tool_id: str
    tool_code: str | None
    tool_name: str | None
    tool_version: str | None
    status: str
    started_at: str | None
    ended_at: str | None
    duration_seconds: int | None
    completion_percent: float
    version: int
    created_at: str | None
    updated_at: str | None


class SessionListOut(BaseModel):
    items: list[SessionOut]
    total: int


class SessionDetailOut(BaseModel):
    session: SessionOut
    events: list[EventOut]
    feedback: FeedbackOut | None


class StatsOut(BaseModel):
    period: dict
    sample_size: int
    tools: list[dict]
    note: str


class ExportOut(BaseModel):
    period: dict
    sample_size: int
    items: list[dict]
    note: str


# ------------------------------------------------------------------ Helpers


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat(timespec="seconds") + "Z"


def _naive_utc(value: datetime | None) -> datetime | None:
    """把查询参数统一为 UTC 朴素时间，与数据库存储口径一致。"""
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(UTC).replace(tzinfo=None)
    return value


def _error(exc: Exception) -> HTTPException:
    if isinstance(exc, NotFoundError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "not_found", "message": str(exc)},
        )
    if isinstance(exc, practice_service.PracticeError):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": exc.code, "message": str(exc)},
        )
    if isinstance(exc, ValueError):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "invalid_practice", "message": str(exc)},
        )
    raise exc


def _session_out(session: Session, row: PracticeSession) -> SessionOut:
    tool = session.get(Tool, row.tool_id)
    version = session.get(ToolVersion, row.tool_version_id)
    return SessionOut(
        id=row.public_id,
        tool_id=tool.public_id if tool else "",
        tool_code=tool.code if tool else None,
        tool_name=tool.name if tool else None,
        tool_version=version.version if version else None,
        status=row.status.value,
        started_at=_iso(row.started_at),
        ended_at=_iso(row.ended_at),
        duration_seconds=row.duration_seconds,
        completion_percent=float(row.completion_percent or 0),
        version=row.version,
        created_at=_iso(row.created_at),
        updated_at=_iso(row.updated_at),
    )


def _event_out(event: PracticeSessionEvent) -> EventOut:
    return EventOut(
        id=event.public_id,
        event_type=event.event_type.value,
        event_key=event.event_key,
        occurred_at=_iso(event.occurred_at),
        payload=event.event_payload,
    )


def _feedback_out(session_id: str, feedback: PracticeFeedback) -> FeedbackOut:
    return FeedbackOut(
        session_id=session_id,
        usefulness_score=feedback.usefulness_score,
        difficulty_score=feedback.difficulty_score,
        mood_before=feedback.mood_before,
        mood_after=feedback.mood_after,
        feedback_text=feedback.feedback_text,
        would_repeat=feedback.would_repeat,
        note=policy.FEEDBACK_DISCLAIMER,
    )


# ------------------------------------------------------------------ 契约


@router.get("/scales", response_model=ScalesOut)
def get_scales(_: User = Depends(current_user)) -> ScalesOut:
    """反馈量表口径：范围、方向与说明（自评不代表临床疗效）。"""
    return ScalesOut(
        scales=[ScaleOut(**item) for item in policy.scale_specs()],
        policy_version=policy.POLICY_VERSION,
        note=policy.FEEDBACK_DISCLAIMER,
    )


# ------------------------------------------------------------------ 会话


@router.post(
    "/sessions", response_model=SessionOut, status_code=status.HTTP_201_CREATED
)
def create_session(
    payload: SessionCreateIn,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> SessionOut:
    try:
        row = practice_service.create_session(
            session,
            user,
            tool_public_id=payload.tool_id,
            tool_version_public_id=payload.tool_version_id,
            recommendation_public_id=payload.recommendation_id,
            user_conditions=payload.user_conditions,
            risk_level=payload.risk_level,
            confirmed=payload.confirmed,
        )
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        raise _error(exc) from exc
    body = _session_out(session, row)
    session.commit()
    return body


@router.get("/sessions/stats", response_model=StatsOut)
def session_statistics(
    tool_id: str | None = Query(default=None),
    since: datetime | None = Query(default=None, alias="from"),
    until: datetime | None = Query(default=None, alias="to"),
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> StatsOut:
    try:
        result = practice_service.statistics(
            session,
            user,
            tool_public_id=tool_id,
            since=_naive_utc(since),
            until=_naive_utc(until),
        )
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc
    return StatsOut(**result)


@router.get("/sessions/export", response_model=ExportOut)
def export_sessions(
    since: datetime | None = Query(default=None, alias="from"),
    until: datetime | None = Query(default=None, alias="to"),
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> ExportOut:
    """导出本人练习记录（仅当前用户），附时间范围与免责声明。"""
    try:
        result = practice_service.export_sessions(
            session, user, since=_naive_utc(since), until=_naive_utc(until)
        )
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc
    return ExportOut(**result)


@router.get("/sessions", response_model=SessionListOut)
def list_sessions(
    session_status: PracticeSessionStatus | None = Query(default=None, alias="status"),
    tool_id: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> SessionListOut:
    rows = practice_service.list_sessions(
        session,
        user,
        status=session_status,
        tool_public_id=tool_id,
        limit=limit,
    )
    return SessionListOut(
        items=[_session_out(session, row) for row in rows], total=len(rows)
    )


@router.get("/sessions/{session_id}", response_model=SessionDetailOut)
def get_session_detail(
    session_id: str,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> SessionDetailOut:
    try:
        row, events, feedback = practice_service.get_session_detail(
            session, user, session_id
        )
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc
    return SessionDetailOut(
        session=_session_out(session, row),
        events=[_event_out(event) for event in events],
        feedback=(
            _feedback_out(row.public_id, feedback) if feedback is not None else None
        ),
    )


def _run_action(session_id: str, action: str, payload: ActionIn, user, db) -> SessionOut:
    try:
        row = practice_service.apply_action(
            db,
            user,
            session_public_id=session_id,
            action=action,
            event_key=payload.event_key,
            occurred_at=_naive_utc(payload.occurred_at),
            completion_percent=payload.completion_percent,
        )
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        raise _error(exc) from exc
    body = _session_out(db, row)
    db.commit()
    return body


@router.post("/sessions/{session_id}/start", response_model=SessionOut)
def start_session(
    session_id: str,
    payload: ActionIn | None = None,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> SessionOut:
    return _run_action(session_id, "start", payload or ActionIn(), user, session)


@router.post("/sessions/{session_id}/pause", response_model=SessionOut)
def pause_session(
    session_id: str,
    payload: ActionIn | None = None,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> SessionOut:
    return _run_action(session_id, "pause", payload or ActionIn(), user, session)


@router.post("/sessions/{session_id}/resume", response_model=SessionOut)
def resume_session(
    session_id: str,
    payload: ActionIn | None = None,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> SessionOut:
    return _run_action(session_id, "resume", payload or ActionIn(), user, session)


@router.post("/sessions/{session_id}/complete", response_model=SessionOut)
def complete_session(
    session_id: str,
    payload: ActionIn | None = None,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> SessionOut:
    return _run_action(session_id, "complete", payload or ActionIn(), user, session)


@router.post("/sessions/{session_id}/skip", response_model=SessionOut)
def skip_session(
    session_id: str,
    payload: ActionIn | None = None,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> SessionOut:
    return _run_action(session_id, "skip", payload or ActionIn(), user, session)


@router.post("/sessions/{session_id}/abandon", response_model=SessionOut)
def abandon_session(
    session_id: str,
    payload: ActionIn | None = None,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> SessionOut:
    return _run_action(session_id, "abandon", payload or ActionIn(), user, session)


@router.post("/sessions/{session_id}/steps", response_model=EventOut)
def record_step(
    session_id: str,
    payload: StepIn,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> EventOut:
    try:
        event = practice_service.record_step(
            session,
            user,
            session_public_id=session_id,
            event_type=payload.event_type,
            step_id=payload.step_id,
            step_index=payload.step_index,
            event_key=payload.event_key,
            payload=payload.payload,
        )
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        raise _error(exc) from exc
    body = _event_out(event)
    session.commit()
    return body


@router.post("/sessions/{session_id}/feedback", response_model=FeedbackOut)
def submit_feedback(
    session_id: str,
    payload: FeedbackIn,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> FeedbackOut:
    try:
        feedback = practice_service.submit_feedback(
            session,
            user,
            session_public_id=session_id,
            usefulness_score=payload.usefulness_score,
            difficulty_score=payload.difficulty_score,
            mood_before=payload.mood_before,
            mood_after=payload.mood_after,
            feedback_text=payload.feedback_text,
            would_repeat=payload.would_repeat,
        )
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        raise _error(exc) from exc
    body = _feedback_out(session_id, feedback)
    session.commit()
    return body

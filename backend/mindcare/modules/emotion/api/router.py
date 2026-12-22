"""情绪记录接口（V2.3 §4.3 / §5.4 / 阶段 3）。

边界：
  - 对话产生的情绪只作为「候选」返回，确认后才进入历史与趋势；
  - 所有接口只作用于当前用户自己的记录，跨用户统一按「不存在」返回；
  - 修改/删除需携带版本号，避免覆盖其他终端的更新；
  - 趋势必须返回样本量、时间范围与免责声明，不输出临床结论。
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from mindcare.modules.conversation.infrastructure.models import Conversation
from mindcare.modules.emotion.application import service as emotion_service
from mindcare.modules.emotion.domain import policy
from mindcare.modules.emotion.domain.enums import EmotionStatus
from mindcare.modules.emotion.infrastructure.models import (
    EmotionRecord,
    EmotionRecordEvent,
)
from mindcare.modules.identity.api.deps import current_user, db_session
from mindcare.modules.identity.infrastructure.models import User
from mindcare.modules.identity.infrastructure.repository import NotFoundError

router = APIRouter(prefix="/api/v1/emotions", tags=["emotion"])


# ------------------------------------------------------------------ Schemas


class RecordCreateIn(BaseModel):
    mood_score: int = Field(ge=1, le=5)
    energy_score: int | None = Field(default=None, ge=1, le=5)
    emotion_tags: list[str] | None = Field(default=None, max_length=5)
    summary: str = Field(min_length=1, max_length=policy.MAX_SUMMARY_LENGTH)
    occurred_at: datetime | None = None
    idempotency_key: str | None = Field(default=None, max_length=64)
    # 保存记录前必须取得用户明确确认（§14.6.1）。
    confirmed: bool


class RecordUpdateIn(BaseModel):
    mood_score: int | None = Field(default=None, ge=1, le=5)
    energy_score: int | None = Field(default=None, ge=1, le=5)
    emotion_tags: list[str] | None = Field(default=None, max_length=5)
    summary: str | None = Field(default=None, min_length=1, max_length=policy.MAX_SUMMARY_LENGTH)
    occurred_at: datetime | None = None
    expected_version: int | None = Field(default=None, ge=1)


class ConfirmIn(BaseModel):
    expected_version: int | None = Field(default=None, ge=1)


class RejectIn(BaseModel):
    expected_version: int | None = Field(default=None, ge=1)
    reason: str | None = Field(default=None, max_length=200)


class EventOut(BaseModel):
    id: str
    event_type: str
    actor_type: str
    reason: str | None
    before: dict | None
    after: dict | None
    created_at: str | None


class RecordOut(BaseModel):
    id: str
    mood_score: int
    energy_score: int | None
    emotion_tags: list[str]
    summary: str
    status: str
    source_type: str
    source_conversation_id: str | None
    occurred_at: str
    confirmed_at: str | None
    version: int
    created_at: str | None
    updated_at: str | None


class RecordListOut(BaseModel):
    items: list[RecordOut]
    total: int
    note: str


class RecordDetailOut(BaseModel):
    record: RecordOut
    events: list[EventOut]


class TrendOut(BaseModel):
    period: dict
    sample_size: int
    average_mood: float | None
    average_energy: float | None
    distribution: dict[str, int]
    by_day: list[dict]
    top_tags: list[dict]
    note: str


class PolicyOut(BaseModel):
    policy_version: str
    mood_scale: dict
    candidate_note: str
    trend_note: str


# ------------------------------------------------------------------ Helpers


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat(timespec="seconds") + "Z"


def _naive_utc(value: datetime | None) -> datetime | None:
    """把入参统一为 UTC 朴素时间，与数据库存储口径一致。"""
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
    if isinstance(exc, emotion_service.EmotionError):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": exc.code, "message": str(exc)},
        )
    if isinstance(exc, ValueError):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "invalid_emotion", "message": str(exc)},
        )
    raise exc


def _conversation_public_id(session: Session, row: EmotionRecord) -> str | None:
    if row.source_conversation_id is None:
        return None
    conversation = session.get(Conversation, row.source_conversation_id)
    return conversation.public_id if conversation else None


def _record_out(session: Session, row: EmotionRecord) -> RecordOut:
    return RecordOut(
        id=row.public_id,
        mood_score=row.mood_score,
        energy_score=row.energy_score,
        emotion_tags=list(row.emotion_tags or []),
        summary=row.summary,
        status=row.status.value,
        source_type=row.source_type.value,
        source_conversation_id=_conversation_public_id(session, row),
        occurred_at=_iso(row.occurred_at) or "",
        confirmed_at=_iso(row.confirmed_at),
        version=row.version,
        created_at=_iso(row.created_at),
        updated_at=_iso(row.updated_at),
    )


def _event_out(event: EmotionRecordEvent) -> EventOut:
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
    """情绪记录口径：分值方向、候选与趋势说明。"""
    return PolicyOut(
        policy_version=policy.POLICY_VERSION,
        mood_scale={
            "min": 1,
            "max": 5,
            "direction": "1=很低落，5=很好",
            "energy_scale": "1=精力很差，5=精力充足",
        },
        candidate_note=policy.CANDIDATE_NOTE,
        trend_note=policy.TREND_DISCLAIMER,
    )


@router.post("", response_model=RecordOut, status_code=status.HTTP_201_CREATED)
def create_record(
    payload: RecordCreateIn,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> RecordOut:
    try:
        row = emotion_service.create_record(
            session,
            user,
            mood_score=payload.mood_score,
            summary=payload.summary,
            confirmed=payload.confirmed,
            energy_score=payload.energy_score,
            emotion_tags=payload.emotion_tags,
            occurred_at=_naive_utc(payload.occurred_at),
            idempotency_key=payload.idempotency_key,
        )
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        raise _error(exc) from exc
    body = _record_out(session, row)
    session.commit()
    return body


@router.get("/candidates", response_model=RecordListOut)
def list_candidates(
    limit: int = Query(default=20, ge=1, le=100),
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> RecordListOut:
    """对话生成的情绪候选：确认或拒绝前不进入历史。"""
    rows = emotion_service.list_candidates(session, user, limit=limit)
    return RecordListOut(
        items=[_record_out(session, row) for row in rows],
        total=len(rows),
        note=policy.CANDIDATE_NOTE,
    )


@router.get("/trends", response_model=TrendOut)
def get_trends(
    days: int = Query(default=emotion_service.DEFAULT_TREND_DAYS, ge=1, le=180),
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> TrendOut:
    result = emotion_service.trends(session, user, days=days)
    return TrendOut(
        period=result.period,
        sample_size=result.sample_size,
        average_mood=result.average_mood,
        average_energy=result.average_energy,
        distribution=result.distribution,
        by_day=result.by_day,
        top_tags=result.top_tags,
        note=result.note,
    )


@router.get("", response_model=RecordListOut)
def list_records(
    record_status: EmotionStatus = Query(default=EmotionStatus.ACTIVE, alias="status"),
    since: datetime | None = Query(default=None, alias="from"),
    until: datetime | None = Query(default=None, alias="to"),
    limit: int = Query(default=30, ge=1, le=100),
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> RecordListOut:
    rows = emotion_service.list_records(
        session,
        user,
        status=record_status,
        since=_naive_utc(since),
        until=_naive_utc(until),
        limit=limit,
    )
    return RecordListOut(
        items=[_record_out(session, row) for row in rows],
        total=len(rows),
        note=policy.CANDIDATE_NOTE,
    )


@router.get("/{record_id}", response_model=RecordDetailOut)
def get_record(
    record_id: str,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> RecordDetailOut:
    try:
        row, events = emotion_service.get_detail(session, user, record_id)
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc
    return RecordDetailOut(
        record=_record_out(session, row),
        events=[_event_out(event) for event in events],
    )


def _run_action(record_id: str, action: str, payload: dict, user, db) -> RecordOut:
    try:
        if action == "confirm":
            row = emotion_service.confirm(
                db, user, record_id, expected_version=payload.get("expected_version")
            )
        elif action == "reject":
            row = emotion_service.reject(
                db,
                user,
                record_id,
                expected_version=payload.get("expected_version"),
                reason=payload.get("reason"),
            )
        elif action == "delete":
            row = emotion_service.delete(db, user, record_id)
        else:
            row = emotion_service.update(
                db, user, record_id, **payload
            )
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        raise _error(exc) from exc
    body = _record_out(db, row)
    db.commit()
    return body


@router.post("/{record_id}/confirm", response_model=RecordOut)
def confirm_record(
    record_id: str,
    payload: ConfirmIn | None = None,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> RecordOut:
    data = (payload or ConfirmIn()).model_dump()
    return _run_action(record_id, "confirm", data, user, session)


@router.post("/{record_id}/reject", response_model=RecordOut)
def reject_record(
    record_id: str,
    payload: RejectIn | None = None,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> RecordOut:
    data = (payload or RejectIn()).model_dump()
    return _run_action(record_id, "reject", data, user, session)


@router.patch("/{record_id}", response_model=RecordOut)
def update_record(
    record_id: str,
    payload: RecordUpdateIn,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> RecordOut:
    values = payload.model_dump(exclude_none=True)
    if "occurred_at" in values:
        values["occurred_at"] = _naive_utc(values["occurred_at"])
    return _run_action(record_id, "update", values, user, session)


@router.delete("/{record_id}", response_model=RecordOut)
def delete_record(
    record_id: str,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> RecordOut:
    return _run_action(record_id, "delete", {}, user, session)

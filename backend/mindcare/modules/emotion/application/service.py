"""情绪记录应用服务（V2.3 §4.3 / §5.4 / 阶段 3）。

关键约束：
  - 对话中只生成「候选」，用户确认后才落为记录；拒绝即不再出现；
  - 写入前必须持有敏感数据处理授权，授权撤回后候选停止生成、确认被拒绝；
  - 记录只属于当前用户，跨用户访问统一按「不存在」返回；
  - 每次变更追加事件与版本号，支持纠正与逻辑删除；
  - `(user_id, idempotency_key)` 唯一，重复提交不产生重复记录。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mindcare.core.logging import get_logger
from mindcare.modules.consent.application import service as consent_service
from mindcare.modules.consent.domain.enums import ConsentType
from mindcare.modules.emotion.domain import policy
from mindcare.modules.emotion.domain.enums import (
    PENDING_STATUSES,
    ActorType,
    EmotionEventType,
    EmotionSourceType,
    EmotionStatus,
)
from mindcare.modules.emotion.infrastructure.models import (
    EmotionRecord,
    EmotionRecordEvent,
)
from mindcare.modules.identity.infrastructure.models import User
from mindcare.modules.identity.infrastructure.repository import NotFoundError

log = get_logger("emotion.service")

DEFAULT_TREND_DAYS = 30
MAX_TREND_DAYS = 180
MAX_LIST_LIMIT = 100


class EmotionError(ValueError):
    """情绪记录业务错误（携带机器可读 code）。"""

    code = "emotion_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class EmotionStateError(EmotionError):
    code = "emotion_invalid_state"


class EmotionConfirmationRequired(EmotionError):
    code = "emotion_confirmation_required"


class EmotionConsentRequired(EmotionError):
    code = "emotion_consent_required"


class EmotionVersionConflict(EmotionError):
    code = "emotion_version_conflict"


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# ------------------------------------------------------------------ 内部工具


def _consent_ok(session: Session, user_id: int) -> bool:
    return consent_service.is_granted(
        session, user_id, ConsentType.SENSITIVE_DATA_PROCESSING
    )


def _require_record(
    session: Session, user: User, public_id: str, *, include_deleted: bool = False
) -> EmotionRecord:
    record = session.scalar(
        select(EmotionRecord).where(EmotionRecord.public_id == public_id)
    )
    if record is None or (record.status == EmotionStatus.DELETED and not include_deleted):
        # 不区分「不存在」与「不属于当前用户」，避免横向探测。
        raise NotFoundError("情绪记录不存在")
    if record.user_id != user.id:
        raise NotFoundError("情绪记录不存在")
    return record


def _add_event(
    session: Session,
    record: EmotionRecord,
    *,
    event_type: EmotionEventType,
    actor_type: ActorType,
    actor_id: str | None = None,
    reason: str | None = None,
    before: dict | None = None,
    after: dict | None = None,
) -> None:
    session.add(
        EmotionRecordEvent(
            record_id=record.id,
            user_id=record.user_id,
            event_type=event_type.value,
            before_json=before,
            after_json=after,
            actor_type=actor_type.value,
            actor_id=actor_id,
            reason=(reason or "")[:200] or None,
        )
    )


def _ensure_version(record: EmotionRecord, expected_version: int | None) -> None:
    if expected_version is not None and record.version != expected_version:
        raise EmotionVersionConflict("情绪记录已被更新，请刷新后重试")


def _by_idempotency(
    session: Session, user_id: int, idempotency_key: str | None
) -> EmotionRecord | None:
    if not idempotency_key:
        return None
    return session.scalar(
        select(EmotionRecord).where(
            EmotionRecord.user_id == user_id,
            EmotionRecord.idempotency_key == idempotency_key,
        )
    )


def _validate_scores(mood_score: int, energy_score: int | None) -> None:
    if not 1 <= mood_score <= 5:
        raise EmotionError("情绪分值需在 1~5 之间")
    if energy_score is not None and not 1 <= energy_score <= 5:
        raise EmotionError("精力分值需在 1~5 之间")


def _clean_tags(tags: list[str] | None) -> list[str] | None:
    if not tags:
        return None
    values: list[str] = []
    for item in tags:
        text = str(item).strip()
        if text and text not in values:
            values.append(text[:16])
    return values[:5] or None


# ------------------------------------------------------------------ 写入


def create_record(
    session: Session,
    user: User,
    *,
    mood_score: int,
    summary: str,
    confirmed: bool,
    energy_score: int | None = None,
    emotion_tags: list[str] | None = None,
    occurred_at: datetime | None = None,
    idempotency_key: str | None = None,
) -> EmotionRecord:
    """手动创建情绪记录：必须由用户本人确认后落库（active）。"""
    if not confirmed:
        raise EmotionConfirmationRequired("保存情绪记录前需要用户明确确认")
    if not _consent_ok(session, user.id):
        raise EmotionConsentRequired("保存情绪记录前需要先授予敏感数据处理授权")
    _validate_scores(mood_score, energy_score)
    text = (summary or "").strip()
    if not text:
        raise EmotionError("情绪摘要不能为空")

    existing = _by_idempotency(session, user.id, idempotency_key)
    if existing is not None:
        return existing

    record = EmotionRecord(
        user_id=user.id,
        occurred_at=(occurred_at or utcnow()).replace(microsecond=0),
        mood_score=mood_score,
        energy_score=energy_score,
        emotion_tags=_clean_tags(emotion_tags),
        summary=text[: policy.MAX_SUMMARY_LENGTH],
        source_type=EmotionSourceType.MANUAL,
        status=EmotionStatus.ACTIVE,
        idempotency_key=idempotency_key,
        version=1,
        confirmed_at=utcnow(),
    )
    session.add(record)
    session.flush()
    _add_event(
        session,
        record,
        event_type=EmotionEventType.CONFIRMED,
        actor_type=ActorType.USER,
        actor_id=user.public_id,
        reason="manual_create",
        after={"status": record.status.value, "mood_score": record.mood_score},
    )
    session.flush()
    log.info(
        "emotion.record.created",
        user_id=user.id,
        record_id=record.public_id,
        mood_score=record.mood_score,
    )
    return record


def capture_turn(
    session: Session,
    *,
    user_id: int,
    conversation_id: int | None,
    message_id: int | None = None,
    text: str,
    trace_id: str | None = None,
) -> EmotionRecord | None:
    """从一轮用户消息提取情绪候选；未授权或无信号时不写入。"""
    if conversation_id is None:
        return None
    if not _consent_ok(session, user_id):
        return None
    candidate = policy.detect(text)
    if candidate is None:
        return None

    if message_id is not None:
        duplicated = session.scalar(
            select(EmotionRecord).where(
                EmotionRecord.user_id == user_id,
                EmotionRecord.source_message_id == message_id,
            )
        )
        if duplicated is not None:
            return duplicated

    record = EmotionRecord(
        user_id=user_id,
        occurred_at=utcnow().replace(microsecond=0),
        mood_score=candidate.mood_score,
        emotion_tags=candidate.emotion_tags,
        summary=candidate.summary,
        confidence=Decimal(str(candidate.confidence)),
        source_type=EmotionSourceType.CONVERSATION,
        source_conversation_id=conversation_id,
        source_message_id=message_id,
        status=EmotionStatus.CANDIDATE,
        version=1,
    )
    session.add(record)
    session.flush()
    _add_event(
        session,
        record,
        event_type=EmotionEventType.EXTRACTED,
        actor_type=ActorType.SYSTEM,
        reason="conversation_candidate",
        after={
            "status": record.status.value,
            "mood_score": record.mood_score,
            "tags": candidate.emotion_tags,
        },
    )
    session.flush()
    log.info(
        "emotion.candidate.captured",
        user_id=user_id,
        conversation_id=conversation_id,
        record_id=record.public_id,
        trace_id=trace_id,
    )
    return record


def confirm(
    session: Session,
    user: User,
    public_id: str,
    *,
    expected_version: int | None = None,
) -> EmotionRecord:
    record = _require_record(session, user, public_id)
    if record.status == EmotionStatus.ACTIVE:
        return record  # 幂等：重复确认不重复计数
    if record.status not in PENDING_STATUSES:
        raise EmotionStateError("该情绪记录不在待确认状态")
    if not _consent_ok(session, user.id):
        raise EmotionConsentRequired("确认情绪记录前需要先授予敏感数据处理授权")
    _ensure_version(record, expected_version)

    before = {"status": record.status.value, "version": record.version}
    record.status = EmotionStatus.ACTIVE
    record.source_type = EmotionSourceType.USER_CONFIRMED
    record.version += 1
    record.confirmed_at = utcnow()
    _add_event(
        session,
        record,
        event_type=EmotionEventType.CONFIRMED,
        actor_type=ActorType.USER,
        actor_id=user.public_id,
        before=before,
        after={"status": record.status.value, "version": record.version},
    )
    session.flush()
    log.info("emotion.record.confirmed", user_id=user.id, record_id=record.public_id)
    return record


def reject(
    session: Session,
    user: User,
    public_id: str,
    *,
    expected_version: int | None = None,
    reason: str | None = None,
) -> EmotionRecord:
    record = _require_record(session, user, public_id)
    if record.status == EmotionStatus.REJECTED:
        return record
    if record.status not in PENDING_STATUSES:
        raise EmotionStateError("该情绪记录不在待确认状态")
    _ensure_version(record, expected_version)

    before = {"status": record.status.value, "version": record.version}
    record.status = EmotionStatus.REJECTED
    record.version += 1
    _add_event(
        session,
        record,
        event_type=EmotionEventType.REJECTED,
        actor_type=ActorType.USER,
        actor_id=user.public_id,
        reason=reason,
        before=before,
        after={"status": record.status.value, "version": record.version},
    )
    session.flush()
    log.info("emotion.record.rejected", user_id=user.id, record_id=record.public_id)
    return record


def update(
    session: Session,
    user: User,
    public_id: str,
    *,
    expected_version: int | None = None,
    mood_score: int | None = None,
    energy_score: int | None = None,
    emotion_tags: list[str] | None = None,
    summary: str | None = None,
    occurred_at: datetime | None = None,
) -> EmotionRecord:
    """纠正已保存记录：递增版本并保留事件链。"""
    record = _require_record(session, user, public_id)
    if record.status != EmotionStatus.ACTIVE:
        raise EmotionStateError("只有已保存的情绪记录可以修改")
    _ensure_version(record, expected_version)

    target_mood = mood_score if mood_score is not None else record.mood_score
    target_energy = energy_score if energy_score is not None else record.energy_score
    _validate_scores(target_mood, target_energy)

    before = {
        "mood_score": record.mood_score,
        "energy_score": record.energy_score,
        "tags": list(record.emotion_tags or []),
        "summary": record.summary,
        "version": record.version,
    }
    record.mood_score = target_mood
    if energy_score is not None:
        record.energy_score = energy_score
    if emotion_tags is not None:
        record.emotion_tags = _clean_tags(emotion_tags)
    if summary is not None:
        text = summary.strip()
        if not text:
            raise EmotionError("情绪摘要不能为空")
        record.summary = text[: policy.MAX_SUMMARY_LENGTH]
    if occurred_at is not None:
        record.occurred_at = occurred_at.replace(microsecond=0)
    record.version += 1
    _add_event(
        session,
        record,
        event_type=EmotionEventType.CORRECTED,
        actor_type=ActorType.USER,
        actor_id=user.public_id,
        before=before,
        after={
            "mood_score": record.mood_score,
            "energy_score": record.energy_score,
            "tags": list(record.emotion_tags or []),
            "summary": record.summary,
            "version": record.version,
        },
    )
    session.flush()
    log.info("emotion.record.updated", user_id=user.id, record_id=record.public_id)
    return record


def delete(session: Session, user: User, public_id: str) -> EmotionRecord:
    """逻辑删除：立即从列表与趋势中消失，事件链保留。"""
    record = _require_record(session, user, public_id, include_deleted=True)
    if record.status == EmotionStatus.DELETED:
        return record
    before = {"status": record.status.value, "version": record.version}
    record.status = EmotionStatus.DELETED
    record.deleted_at = utcnow()
    record.version += 1
    _add_event(
        session,
        record,
        event_type=EmotionEventType.DELETED,
        actor_type=ActorType.USER,
        actor_id=user.public_id,
        before=before,
        after={"status": record.status.value, "version": record.version},
    )
    session.flush()
    log.info("emotion.record.deleted", user_id=user.id, record_id=record.public_id)
    return record


# ------------------------------------------------------------------ 读取


def list_records(
    session: Session,
    user: User,
    *,
    status: EmotionStatus = EmotionStatus.ACTIVE,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int = 30,
) -> list[EmotionRecord]:
    stmt = select(EmotionRecord).where(
        EmotionRecord.user_id == user.id, EmotionRecord.status == status
    )
    if since is not None:
        stmt = stmt.where(EmotionRecord.occurred_at >= since)
    if until is not None:
        stmt = stmt.where(EmotionRecord.occurred_at <= until)
    stmt = stmt.order_by(
        EmotionRecord.occurred_at.desc(), EmotionRecord.id.desc()
    ).limit(max(1, min(limit, MAX_LIST_LIMIT)))
    return list(session.scalars(stmt).all())


def list_candidates(session: Session, user: User, *, limit: int = 20) -> list[EmotionRecord]:
    return list_records(session, user, status=EmotionStatus.CANDIDATE, limit=limit)


def get_detail(
    session: Session, user: User, public_id: str
) -> tuple[EmotionRecord, list[EmotionRecordEvent]]:
    record = _require_record(session, user, public_id, include_deleted=True)
    events = list(
        session.scalars(
            select(EmotionRecordEvent)
            .where(EmotionRecordEvent.record_id == record.id)
            .order_by(EmotionRecordEvent.id.asc())
        ).all()
    )
    return record, events


@dataclass(frozen=True)
class TrendResult:
    period: dict
    sample_size: int
    average_mood: float | None
    average_energy: float | None
    distribution: dict[str, int]
    by_day: list[dict]
    top_tags: list[dict]
    note: str


def trends(
    session: Session, user: User, *, days: int = DEFAULT_TREND_DAYS
) -> TrendResult:
    """趋势统计：只统计本人已确认记录，并返回样本量与时间范围。"""
    span = max(1, min(days, MAX_TREND_DAYS))
    end = utcnow()
    start = end - timedelta(days=span)
    rows = list(
        session.scalars(
            select(EmotionRecord)
            .where(
                EmotionRecord.user_id == user.id,
                EmotionRecord.status == EmotionStatus.ACTIVE,
                EmotionRecord.occurred_at >= start,
            )
            .order_by(EmotionRecord.occurred_at.asc())
        ).all()
    )

    distribution: dict[str, int] = {str(score): 0 for score in range(1, 6)}
    by_day: dict[str, list[int]] = {}
    tag_counter: dict[str, int] = {}
    moods: list[int] = []
    energies: list[int] = []
    for row in rows:
        distribution[str(row.mood_score)] = distribution.get(str(row.mood_score), 0) + 1
        key = _as_date(row.occurred_at).isoformat()
        by_day.setdefault(key, []).append(row.mood_score)
        moods.append(row.mood_score)
        if row.energy_score is not None:
            energies.append(row.energy_score)
        for tag in row.emotion_tags or []:
            tag_counter[str(tag)] = tag_counter.get(str(tag), 0) + 1

    return TrendResult(
        period={
            "from": start.isoformat(timespec="seconds") + "Z",
            "to": end.isoformat(timespec="seconds") + "Z",
            "days": span,
        },
        sample_size=len(rows),
        average_mood=round(sum(moods) / len(moods), 2) if moods else None,
        average_energy=round(sum(energies) / len(energies), 2) if energies else None,
        distribution=distribution,
        by_day=[
            {"date": day, "average_mood": round(sum(values) / len(values), 2), "count": len(values)}
            for day, values in sorted(by_day.items())
        ],
        top_tags=[
            {"tag": tag, "count": count}
            for tag, count in sorted(
                tag_counter.items(), key=lambda item: item[1], reverse=True
            )[:5]
        ],
        note=policy.TREND_DISCLAIMER,
    )


def _as_date(value: datetime) -> date:
    return value.date()


def count_by_status(session: Session, user_id: int) -> dict[str, int]:
    rows = session.execute(
        select(EmotionRecord.status, func.count(EmotionRecord.id))
        .where(EmotionRecord.user_id == user_id)
        .group_by(EmotionRecord.status)
    ).all()
    return {status.value: int(total) for status, total in rows}

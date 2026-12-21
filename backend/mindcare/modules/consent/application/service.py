"""授权（Consent）应用服务：追加式记录当前用户对各项用途的授权状态。

对齐总文档 §21.5：
  - 记录只追加不覆盖，状态由最后一次记录决定；
  - 授权状态无法读取时，涉及敏感记忆的操作必须停止（此处以"未授权"处理）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from mindcare.modules.consent.domain.enums import ConsentAction, ConsentType
from mindcare.modules.consent.infrastructure.models import ConsentRecord
from mindcare.modules.identity.infrastructure.models import User

CONSENT_POLICY_VERSION = "consent-policy-2026.12-v1"

STATUS_GRANTED = "granted"
STATUS_REVOKED = "revoked"
STATUS_NOT_GRANTED = "not_granted"


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)



@dataclass(frozen=True)
class ConsentState:
    consent_type: ConsentType
    status: str
    updated_at: object | None


def record(
    session: Session,
    user: User,
    *,
    consent_type: ConsentType,
    action: ConsentAction,
    consent_version: str = CONSENT_POLICY_VERSION,
) -> ConsentRecord:
    row = ConsentRecord(
        user_id=user.id,
        consent_type=consent_type,
        consent_version=consent_version,
        action=action,
        occurred_at=utcnow(),
    )
    session.add(row)
    session.flush()
    return row


def _latest(session: Session, user_id: int, consent_type: ConsentType) -> ConsentRecord | None:
    return session.scalar(
        select(ConsentRecord)
        .where(
            ConsentRecord.user_id == user_id,
            ConsentRecord.consent_type == consent_type,
        )
        .order_by(ConsentRecord.occurred_at.desc(), ConsentRecord.id.desc())
        .limit(1)
    )


def status_of(session: Session, user_id: int, consent_type: ConsentType) -> str:
    row = _latest(session, user_id, consent_type)
    if row is None:
        return STATUS_NOT_GRANTED
    return STATUS_GRANTED if row.action == ConsentAction.GRANT else STATUS_REVOKED


def is_granted(session: Session, user_id: int, consent_type: ConsentType) -> bool:
    return status_of(session, user_id, consent_type) == STATUS_GRANTED


def list_states(session: Session, user: User) -> list[ConsentState]:
    states: list[ConsentState] = []
    for consent_type in ConsentType:
        row = _latest(session, user.id, consent_type)
        if row is None:
            states.append(ConsentState(consent_type, STATUS_NOT_GRANTED, None))
        else:
            status = STATUS_GRANTED if row.action == ConsentAction.GRANT else STATUS_REVOKED
            states.append(ConsentState(consent_type, status, row.occurred_at))
    return states

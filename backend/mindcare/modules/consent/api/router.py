"""授权（Consent）接口：查询当前状态 + 追加授权/撤回记录（V2.3 §21.5）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from mindcare.modules.care.application import service as care_service
from mindcare.modules.consent.application import service as consent_service
from mindcare.modules.consent.domain.enums import ConsentAction, ConsentType
from mindcare.modules.identity.api.deps import current_user, db_session
from mindcare.modules.identity.infrastructure.models import User
from mindcare.modules.memory.application import switches as memory_switches

router = APIRouter(prefix="/api/v1", tags=["consent"])


class ConsentIn(BaseModel):
    consent_type: ConsentType
    action: ConsentAction
    consent_version: str = consent_service.CONSENT_POLICY_VERSION


class ConsentOut(BaseModel):
    consent_type: str
    status: str
    updated_at: str | None


def _iso(value) -> str | None:
    return None if value is None else value.isoformat(timespec="seconds") + "Z"


def _out(state: consent_service.ConsentState) -> ConsentOut:
    return ConsentOut(
        consent_type=state.consent_type.value,
        status=state.status,
        updated_at=_iso(state.updated_at),
    )


@router.get("/consents", response_model=list[ConsentOut])
def list_my_consents(
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> list[ConsentOut]:
    return [_out(state) for state in consent_service.list_states(session, user)]


@router.post("/consents", response_model=ConsentOut, status_code=status.HTTP_201_CREATED)
def record_my_consent(
    payload: ConsentIn,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> ConsentOut:
    """追加一条授权/撤回记录；历史记录不被覆盖，可追溯版本与时间。"""
    if len(payload.consent_version.strip()) > 32:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "invalid_consent_version", "message": "授权版本号过长"},
        )
    row = consent_service.record(
        session,
        user,
        consent_type=payload.consent_type,
        action=payload.action,
        consent_version=payload.consent_version.strip() or consent_service.CONSENT_POLICY_VERSION,
    )
    # 撤回主动关怀授权必须立即阻断：取消排队任务并暂停计划（阶段 10）。
    if payload.action == ConsentAction.WITHDRAW:
        care_service.on_consent_withdrawn(session, user.id, payload.consent_type)
    # 长期记忆授权与记忆开关联动：授权即默认开启提取与检索，撤回即全部关闭。
    if payload.consent_type == ConsentType.LONG_TERM_MEMORY:
        memory_switches.sync_with_consent(
            session, user.id, granted=payload.action == ConsentAction.GRANT
        )
    session.commit()
    current = consent_service.status_of(session, user.id, payload.consent_type)
    return ConsentOut(
        consent_type=payload.consent_type.value,
        status=current,
        updated_at=_iso(row.occurred_at),
    )

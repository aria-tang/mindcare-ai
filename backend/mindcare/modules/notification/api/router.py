"""站内通知 API（V2.3 §12.3.9 / 阶段 10）。

路由：
  - GET  /notifications                 列表（类型 / 未读过滤 + 分页）
  - GET  /notifications/unread-count    未读数
  - POST /notifications/read-all        全部已读
  - GET  /notifications/{id}            详情（跨用户 404）
  - POST /notifications/{id}/read       单条已读（幂等）
  - GET/PATCH /notification-preferences 渠道偏好（外部渠道阶段 10 未接入）
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from mindcare.modules.identity.api.deps import current_user, db_session
from mindcare.modules.identity.infrastructure.models import User
from mindcare.modules.identity.infrastructure.repository import NotFoundError
from mindcare.modules.notification.application import service
from mindcare.modules.notification.domain.enums import (
    DigestFrequency,
    NotificationType,
)
from mindcare.modules.notification.infrastructure.models import (
    Notification,
    NotificationPreference,
)

router = APIRouter(prefix="/api/v1", tags=["notifications"])


def _error(code: str, message: str, status_code: int = 422) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message})


def _handle(exc: Exception) -> HTTPException:
    if isinstance(exc, NotFoundError):
        return _error("not_found", str(exc), 404)
    if isinstance(exc, service.NotificationError):
        return _error(exc.code, str(exc))
    return _error("notification_error", str(exc))


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat(timespec="seconds") + "Z"


def _notification_view(row: Notification) -> dict[str, Any]:
    return {
        "id": row.public_id,
        "type": row.notification_type.value,
        "title": row.title,
        "body": row.body,
        "payload": row.payload,
        "status": row.status.value,
        "source_type": row.source_type,
        "read_at": _iso(row.read_at),
        "created_at": _iso(row.created_at),
        "expires_at": _iso(row.expires_at),
    }


def _preference_view(row: NotificationPreference) -> dict[str, Any]:
    return {
        "in_app_enabled": row.in_app_enabled,
        "email_enabled": row.email_enabled,
        "push_enabled": row.push_enabled,
        "digest_frequency": row.digest_frequency.value,
        "version": row.version,
        "note": "外部渠道（邮件/推送）尚未接入，当前仅支持站内通知。",
    }


@router.get("/notifications/unread-count")
def get_unread_count(
    user: User = Depends(current_user), session: Session = Depends(db_session)
) -> dict[str, Any]:
    return {"unread": service.unread_count(session, user.id)}


@router.post("/notifications/read-all")
def post_read_all(
    user: User = Depends(current_user), session: Session = Depends(db_session)
) -> dict[str, Any]:
    updated = service.mark_all_read(session, user.id)
    session.commit()
    return {"updated": updated}


@router.get("/notifications")
def list_notifications(
    type: NotificationType | None = Query(default=None),
    unread_only: bool = Query(default=False),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> dict[str, Any]:
    rows, total = service.list_notifications(
        session,
        user.id,
        notification_type=type,
        unread_only=unread_only,
        limit=limit,
        offset=offset,
    )
    return {
        "items": [_notification_view(row) for row in rows],
        "total": total,
        "has_more": offset + len(rows) < total,
    }


@router.get("/notifications/{notification_id}")
def get_notification(
    notification_id: str,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> dict[str, Any]:
    try:
        row = service.get_notification(session, user.id, notification_id)
    except Exception as exc:  # noqa: BLE001
        raise _handle(exc) from exc
    return _notification_view(row)


@router.post("/notifications/{notification_id}/read")
def post_read(
    notification_id: str,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> dict[str, Any]:
    try:
        row = service.mark_read(session, user.id, notification_id)
    except Exception as exc:  # noqa: BLE001
        raise _handle(exc) from exc
    session.commit()
    return {"id": row.public_id, "status": row.status.value, "read_at": _iso(row.read_at)}


class PreferenceUpdate(BaseModel):
    in_app_enabled: bool | None = None
    email_enabled: bool | None = None
    push_enabled: bool | None = None
    digest_frequency: DigestFrequency | None = None


@router.get("/notification-preferences")
def get_preferences(
    user: User = Depends(current_user), session: Session = Depends(db_session)
) -> dict[str, Any]:
    return _preference_view(service.ensure_preferences(session, user.id))


@router.patch("/notification-preferences")
def patch_preferences(
    payload: PreferenceUpdate,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> dict[str, Any]:
    try:
        row = service.update_preferences(session, user.id, **payload.model_dump(exclude_unset=True))
    except Exception as exc:  # noqa: BLE001
        raise _handle(exc) from exc
    session.commit()
    return _preference_view(row)

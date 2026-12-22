"""高危操作二次确认（阶段 11 验收：管理操作有二次确认与防误操作）。

流程：
  1. 客户端先 `POST /api/v1/admin/confirmations` 提交将要执行的动作与载荷，拿到令牌；
  2. 真正执行时把令牌放进 `X-Confirm-Token`，服务端校验「操作人 + 动作 + 资源 +
     载荷摘要」一致、未过期、未使用，然后一次性消费。

令牌不携带业务权限：它只是"再确认一次"的证据，RBAC 仍然独立强制。
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from mindcare.modules.admin.domain.policy import (
    CONFIRM_TTL_SECONDS,
    ConfirmationExpired,
    ConfirmationInvalid,
)
from mindcare.modules.admin.infrastructure.models import AdminConfirmation
from mindcare.modules.identity.infrastructure.models import AdminUser


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def payload_digest(payload: dict | None) -> str:
    canonical = json.dumps(payload or {}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def issue(
    session: Session,
    admin: AdminUser,
    *,
    action: str,
    resource_type: str,
    resource_public_id: str | None = None,
    payload: dict | None = None,
) -> AdminConfirmation:
    row = AdminConfirmation(
        admin_user_id=admin.id,
        action=action,
        resource_type=resource_type,
        resource_public_id=resource_public_id,
        payload_hash=payload_digest(payload),
        expires_at=utcnow() + timedelta(seconds=CONFIRM_TTL_SECONDS),
    )
    session.add(row)
    session.flush()
    return row


def consume(
    session: Session,
    admin: AdminUser,
    *,
    token: str,
    action: str,
    resource_type: str,
    resource_public_id: str | None = None,
    payload: dict | None = None,
) -> AdminConfirmation:
    row = session.scalar(select(AdminConfirmation).where(AdminConfirmation.public_id == token))
    if row is None or row.admin_user_id != admin.id:
        raise ConfirmationInvalid("二次确认令牌无效")
    if row.consumed_at is not None:
        raise ConfirmationInvalid("二次确认令牌已被使用")
    if row.expires_at <= utcnow():
        raise ConfirmationExpired("二次确认令牌已过期，请重新确认")
    if (
        row.action != action
        or row.resource_type != resource_type
        or row.resource_public_id != resource_public_id
        or row.payload_hash != payload_digest(payload)
    ):
        raise ConfirmationInvalid("二次确认令牌与本次操作不匹配")
    row.consumed_at = utcnow()
    session.flush()
    return row

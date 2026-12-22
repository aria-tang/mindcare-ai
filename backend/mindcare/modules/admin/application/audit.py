"""安全审计写入与查询（追加式，V2.3 §8.1C / §17.19）。

口径：
  - 只提供 `record` 与 `list_logs`，没有更新/删除入口；
  - 快照经 `policy.safe_snapshot` 剔除正文与凭据，只留元数据；
  - 审计条目与业务写操作在同一事务内提交，避免"操作成功但审计丢失"。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mindcare.modules.admin.domain.enums import ActorType, AuditResult
from mindcare.modules.admin.domain.policy import safe_snapshot
from mindcare.modules.admin.infrastructure.models import AdminAuditLog
from mindcare.modules.identity.infrastructure.models import AdminUser


def record(
    session: Session,
    *,
    admin: AdminUser | None,
    action: str,
    resource_type: str,
    resource_public_id: str | None = None,
    subject_user_id: int | None = None,
    result: AuditResult = AuditResult.SUCCESS,
    reason_code: str | None = None,
    before: dict | None = None,
    after: dict | None = None,
    trace_id: str | None = None,
) -> AdminAuditLog:
    row = AdminAuditLog(
        actor_type=ActorType.ADMIN if admin is not None else ActorType.SYSTEM,
        actor_admin_id=admin.id if admin is not None else None,
        actor_public_id=admin.public_id if admin is not None else None,
        action=action,
        resource_type=resource_type,
        resource_public_id=resource_public_id,
        subject_user_id=subject_user_id,
        result=result,
        reason_code=reason_code,
        before_snapshot=safe_snapshot(before) if before is not None else None,
        after_snapshot=safe_snapshot(after) if after is not None else None,
        trace_id=trace_id,
    )
    session.add(row)
    session.flush()
    return row


def list_logs(
    session: Session,
    *,
    action: str | None = None,
    resource_type: str | None = None,
    result: AuditResult | None = None,
    actor_public_id: str | None = None,
    since: datetime | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[AdminAuditLog], int]:
    conditions = []
    if action:
        conditions.append(AdminAuditLog.action == action)
    if resource_type:
        conditions.append(AdminAuditLog.resource_type == resource_type)
    if result is not None:
        conditions.append(AdminAuditLog.result == result)
    if actor_public_id:
        conditions.append(AdminAuditLog.actor_public_id == actor_public_id)
    if since is not None:
        conditions.append(AdminAuditLog.created_at >= since)

    total = session.scalar(
        select(func.count()).select_from(AdminAuditLog).where(*conditions)
    ) or 0
    rows = session.scalars(
        select(AdminAuditLog)
        .where(*conditions)
        .order_by(AdminAuditLog.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return list(rows), int(total)

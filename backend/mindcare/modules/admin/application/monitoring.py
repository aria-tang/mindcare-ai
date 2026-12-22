"""任务状态与运行监控（阶段 11 任务 7/9）。

数据来源只读取既有业务表，不新增"监控专用"副本：
  - 异步任务：`outbox_events`、`care_tasks`、`knowledge_ingestion_jobs`；
  - 运行指标：用户/会话/消息/执行/安全评估/模型调用/通知的实时聚合。

指标是运维观察值，不是对外 SLA 承诺；看板口径与窗口在响应中显式给出。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mindcare.ai.infrastructure.models import ModelCallLog
from mindcare.modules.admin.domain.enums import TaskSource
from mindcare.modules.care.infrastructure.models import CareTask
from mindcare.modules.conversation.infrastructure.models import (
    AgentExecution,
    Conversation,
    Message,
)
from mindcare.modules.identity.domain.enums import AdminStatus, UserStatus
from mindcare.modules.identity.infrastructure.models import AdminUser, User
from mindcare.modules.knowledge.infrastructure.models import KnowledgeIngestionJob
from mindcare.modules.notification.infrastructure.models import Notification
from mindcare.modules.platform.outbox import OutboxEvent
from mindcare.modules.safety.infrastructure.models import SafetyAssessment

_WINDOW_HOURS = 24


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat(timespec="seconds") + "Z"


def _label(value) -> str:
    return value.value if hasattr(value, "value") else str(value)


def _group_counts(session: Session, model, column, *, since: datetime | None = None) -> dict:
    conditions = [] if since is None else [model.created_at >= since]
    rows = session.execute(
        select(column, func.count()).select_from(model).where(*conditions).group_by(column)
    ).all()
    return {_label(key): int(count) for key, count in rows}


def overview(session: Session) -> dict:
    since = utcnow() - timedelta(hours=_WINDOW_HOURS)

    users_by_status = _group_counts(session, User, User.status)
    admins_by_status = _group_counts(session, AdminUser, AdminUser.status)
    conversations_total = session.scalar(
        select(func.count()).select_from(Conversation).where(Conversation.deleted_at.is_(None))
    )
    messages_24h = session.scalar(
        select(func.count()).select_from(Message).where(Message.created_at >= since)
    )
    model_total = session.scalar(
        select(func.count()).select_from(ModelCallLog).where(ModelCallLog.created_at >= since)
    )
    model_failed = session.scalar(
        select(func.count())
        .select_from(ModelCallLog)
        .where(ModelCallLog.created_at >= since, ModelCallLog.status != "succeeded")
    )
    avg_latency = session.scalar(
        select(func.avg(ModelCallLog.latency_ms)).where(ModelCallLog.created_at >= since)
    )
    safety_by_risk = _group_counts(session, SafetyAssessment, SafetyAssessment.risk_level, since=since)
    notifications_24h = session.scalar(
        select(func.count()).select_from(Notification).where(Notification.created_at >= since)
    )
    total_model = int(model_total or 0)
    return {
        "window_hours": _WINDOW_HOURS,
        "generated_at": _iso(utcnow()),
        "users": {
            "total": sum(users_by_status.values()),
            "active": users_by_status.get(UserStatus.ACTIVE.value, 0),
            "suspended": users_by_status.get(UserStatus.SUSPENDED.value, 0),
        },
        "admins": {
            "total": sum(admins_by_status.values()),
            "active": admins_by_status.get(AdminStatus.ACTIVE.value, 0),
        },
        "conversations": {"total": int(conversations_total or 0)},
        "messages_24h": int(messages_24h or 0),
        "agent_executions_24h": _group_counts(
            session, AgentExecution, AgentExecution.status, since=since
        ),
        "safety_events_24h": {
            "total": sum(safety_by_risk.values()),
            "by_risk": safety_by_risk,
            "high_risk": safety_by_risk.get("S3", 0) + safety_by_risk.get("S4", 0),
        },
        "model_calls_24h": {
            "total": total_model,
            "failed": int(model_failed or 0),
            "failure_rate": round(int(model_failed or 0) / total_model, 4) if total_model else 0.0,
            "avg_latency_ms": round(float(avg_latency), 1) if avg_latency is not None else None,
        },
        "notifications_24h": int(notifications_24h or 0),
        "care_tasks": _group_counts(session, CareTask, CareTask.status),
        "outbox": _group_counts(session, OutboxEvent, OutboxEvent.status),
        "knowledge_jobs": _group_counts(
            session, KnowledgeIngestionJob, KnowledgeIngestionJob.status
        ),
    }


def _outbox_items(session: Session, status: str | None, limit: int) -> list[dict]:
    conditions = [] if status is None else [OutboxEvent.status == status]
    rows = session.scalars(
        select(OutboxEvent).where(*conditions).order_by(OutboxEvent.id.desc()).limit(limit)
    ).all()
    return [
        {
            "source": TaskSource.OUTBOX.value,
            "id": row.event_id,
            "kind": row.event_type,
            "status": row.status,
            "attempts": row.attempts,
            "scheduled_at": _iso(row.available_at),
            "error_code": row.last_error_code,
            "created_at": _iso(row.created_at),
        }
        for row in rows
    ]


def _care_items(session: Session, status: str | None, limit: int) -> list[dict]:
    conditions = [] if status is None else [CareTask.status == status]
    rows = session.scalars(
        select(CareTask).where(*conditions).order_by(CareTask.id.desc()).limit(limit)
    ).all()
    return [
        {
            "source": TaskSource.CARE.value,
            "id": row.public_id,
            "kind": _label(row.source),
            "status": _label(row.status),
            "attempts": row.attempt_count,
            "scheduled_at": _iso(row.scheduled_at_utc),
            "error_code": row.last_error_code,
            "created_at": _iso(row.created_at),
        }
        for row in rows
    ]


def _knowledge_items(session: Session, status: str | None, limit: int) -> list[dict]:
    conditions = [] if status is None else [KnowledgeIngestionJob.status == status]
    rows = session.scalars(
        select(KnowledgeIngestionJob)
        .where(*conditions)
        .order_by(KnowledgeIngestionJob.id.desc())
        .limit(limit)
    ).all()
    return [
        {
            "source": TaskSource.KNOWLEDGE.value,
            "id": row.public_id,
            "kind": _label(row.stage),
            "status": _label(row.status),
            "attempts": row.attempt,
            "scheduled_at": _iso(row.started_at),
            "error_code": row.error_code,
            "created_at": _iso(row.created_at),
        }
        for row in rows
    ]


def list_tasks(
    session: Session,
    *,
    source: TaskSource | None = None,
    status: str | None = None,
    limit: int = 50,
) -> list[dict]:
    items: list[dict] = []
    if source in (None, TaskSource.OUTBOX):
        items.extend(_outbox_items(session, status, limit))
    if source in (None, TaskSource.CARE):
        items.extend(_care_items(session, status, limit))
    if source in (None, TaskSource.KNOWLEDGE):
        items.extend(_knowledge_items(session, status, limit))
    items.sort(key=lambda item: item["created_at"] or "", reverse=True)
    return items[:limit]


def task_summary(session: Session) -> dict:
    return {
        "outbox": _group_counts(session, OutboxEvent, OutboxEvent.status),
        "care": _group_counts(session, CareTask, CareTask.status),
        "knowledge": _group_counts(
            session, KnowledgeIngestionJob, KnowledgeIngestionJob.status
        ),
    }

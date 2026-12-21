"""幂等键表与判定逻辑（V2.3 §14.5 / §17）。

规则：
  - 作用域 scope 至少包含「用户 + 方法与路径」，避免跨用户/跨接口复用。
  - 同一 scope + key + 相同请求摘要 -> 复用首次结果；摘要不同 -> 409。
  - 首次请求仍在处理时再次到达 -> 409（可重试），防止并发重复写入。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Index, SmallInteger, String, UniqueConstraint, delete, func, select
from sqlalchemy.dialects.mysql import BIGINT, CHAR, DATETIME, JSON
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from mindcare.infrastructure.db.base import Base

DEFAULT_TTL = timedelta(hours=24)


class IdempotencyConflict(Exception):
    """同一幂等键对应不同请求体。"""


class IdempotencyInProgress(Exception):
    """同一幂等键的首次请求仍在处理中。"""


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = (
        UniqueConstraint("scope", "idempotency_key", name="uq_idempotency_scope_key"),
        Index("ix_idempotency_expiry", "expires_at"),
    )

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    scope: Mapped[str] = mapped_column(String(160), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    response_status: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    response_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="processing")
    expires_at: Mapped[datetime] = mapped_column(DATETIME(fsp=3), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=3), nullable=False, server_default=func.now()
    )


@dataclass(frozen=True)
class IdempotencyOutcome:
    replayed: bool
    row: IdempotencyKey
    response_status: int | None = None
    payload: dict[str, Any] | None = None


def request_digest(payload: Any) -> str:
    """稳定的请求摘要（同一 JSON 语义 -> 同一摘要）。"""
    import json

    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _load(session: Session, scope: str, key: str) -> IdempotencyKey | None:
    return session.scalar(
        select(IdempotencyKey).where(
            IdempotencyKey.scope == scope, IdempotencyKey.idempotency_key == key
        )
    )


def begin(
    session: Session,
    *,
    scope: str,
    key: str,
    digest: str,
    ttl: timedelta = DEFAULT_TTL,
) -> IdempotencyOutcome:
    """尝试占用幂等键；已有记录时判定复用/冲突/处理中。"""
    existing = _load(session, scope, key)
    if existing is not None:
        return _judge(existing, digest)

    row = IdempotencyKey(
        scope=scope,
        idempotency_key=key,
        request_hash=digest,
        status="processing",
        expires_at=datetime.now(UTC).replace(tzinfo=None) + ttl,
    )
    session.add(row)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raced = _load(session, scope, key)
        if raced is None:  # 极小概率被清理，按全新请求继续
            return begin(session, scope=scope, key=key, digest=digest, ttl=ttl)
        return _judge(raced, digest)
    return IdempotencyOutcome(replayed=False, row=row)


def _judge(row: IdempotencyKey, digest: str) -> IdempotencyOutcome:
    if row.request_hash != digest:
        raise IdempotencyConflict("相同 Idempotency-Key 对应了不同的请求体")
    if row.status != "completed" or not row.response_json:
        raise IdempotencyInProgress("该幂等键的首次请求仍在处理中，请稍后重试")
    return IdempotencyOutcome(
        replayed=True,
        row=row,
        response_status=row.response_status or 200,
        payload=row.response_json,
    )


def complete(
    session: Session,
    row: IdempotencyKey,
    *,
    response_status: int,
    payload: dict[str, Any],
) -> None:
    row.status = "completed"
    row.response_status = response_status
    row.response_json = payload
    session.flush()
    session.commit()


def reserve_execution(
    session: Session,
    row: IdempotencyKey,
    *,
    payload: dict[str, Any],
    response_status: int,
) -> None:
    """流式场景：执行记录已创建即固化响应，保证重放指向同一执行。"""
    complete(session, row, response_status=response_status, payload=payload)


def purge_expired(
    session: Session,
    *,
    now: datetime | None = None,
    limit: int = 1000,
) -> int:
    """删除已过期的幂等键（走 `ix_idempotency_expiry`，分批执行）。

    过期后重放不再复用旧结果，由 `begin` 重新占用；调用方负责提交事务。
    """
    moment = now or datetime.now(UTC).replace(tzinfo=None)
    ids = list(
        session.scalars(
            select(IdempotencyKey.id).where(IdempotencyKey.expires_at < moment).limit(limit)
        ).all()
    )
    if not ids:
        return 0
    session.execute(delete(IdempotencyKey).where(IdempotencyKey.id.in_(ids)))
    session.flush()
    return len(ids)

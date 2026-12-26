"""Conversation Memory 应用服务（V2.3 §4.4 / §4.6 / §5.3 / §13.6）。

关键约束：
  - 写入前必须通过授权与开关检查；关闭记忆后既不写入也不检索；
  - 候选不等于正式记忆：敏感/受限/冲突/模型推断一律进入待确认；
  - 每次变更追加版本与事件，来源只保存引用与短摘录；
  - 删除先在 MySQL 阻断检索，再通过 Outbox 触发派生索引清理；
  - 所有读写以当前用户为作用域，跨用户访问一律拒绝。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from mindcare.core.config import get_settings
from mindcare.core.logging import get_logger
from mindcare.modules.consent.application import service as consent_service
from mindcare.modules.consent.domain.enums import ConsentType
from mindcare.modules.conversation.domain.enums import MessageRole, MessageStatus
from mindcare.modules.conversation.infrastructure.models import Conversation, Message
from mindcare.modules.identity.infrastructure.models import User
from mindcare.modules.identity.infrastructure.repository import ForbiddenError, NotFoundError
from mindcare.modules.memory.application import (
    candidate_merger,
    context_builder,
    reranker,
    switches,
    vector_retriever,
)
from mindcare.modules.memory.application import permission as memory_permission
from mindcare.modules.memory.domain import policy
from mindcare.modules.memory.domain.enums import (
    ActorType,
    MemoryAccessType,
    MemoryChangeType,
    MemoryEventType,
    MemoryIndexStatus,
    MemorySensitivity,
    MemorySourceType,
    MemoryStatus,
    MemoryType,
    allows_auto_save,
)
from mindcare.modules.memory.infrastructure.models import (
    Memory,
    MemoryAccessLog,
    MemoryEvent,
    MemorySetting,
    MemorySource,
    MemorySummary,
    MemorySummarySource,
    MemoryVersion,
)
from mindcare.modules.platform import outbox

log = get_logger("memory.service")

MAX_QUERY_LENGTH = 100
SUMMARY_LINE_LENGTH = 60
SUMMARY_TEXT_LIMIT = 2000


class MemoryVersionConflict(RuntimeError):
    """客户端版本与当前版本不一致（乐观锁冲突）。"""


class MemoryConsentRequired(RuntimeError):
    """缺少长期记忆/敏感记忆授权。"""


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# ---------------------------------------------------------------- 开关与授权


@dataclass(frozen=True)
class MemoryState:
    extraction_enabled: bool
    retrieval_enabled: bool
    consent_granted: bool
    sensitive_consent_granted: bool


def _settings_row(session: Session, user_id: int) -> MemorySetting | None:
    return session.scalar(select(MemorySetting).where(MemorySetting.user_id == user_id))


def state_of(session: Session, user: User) -> MemoryState:
    extraction_enabled, retrieval_enabled = switches.resolve(session, user.id)
    return MemoryState(
        extraction_enabled=extraction_enabled,
        retrieval_enabled=retrieval_enabled,
        consent_granted=consent_service.is_granted(
            session, user.id, ConsentType.LONG_TERM_MEMORY
        ),
        sensitive_consent_granted=consent_service.is_granted(
            session, user.id, ConsentType.SENSITIVE_MEMORY
        ),
    )


def extraction_allowed(session: Session, user_id: int) -> bool:
    extraction_enabled, _ = switches.resolve(session, user_id)
    if not extraction_enabled:
        return False
    return consent_service.is_granted(session, user_id, ConsentType.LONG_TERM_MEMORY)


def retrieval_allowed(session: Session, user_id: int) -> bool:
    _, retrieval_enabled = switches.resolve(session, user_id)
    if not retrieval_enabled:
        return False
    return consent_service.is_granted(session, user_id, ConsentType.LONG_TERM_MEMORY)


def update_settings(
    session: Session,
    user: User,
    *,
    extraction_enabled: bool | None = None,
    retrieval_enabled: bool | None = None,
) -> MemorySetting:
    """更新记忆开关；开启前必须有长期记忆授权（默认关闭）。"""
    wants_enable = bool(extraction_enabled) or bool(retrieval_enabled)
    if wants_enable and not consent_service.is_granted(
        session, user.id, ConsentType.LONG_TERM_MEMORY
    ):
        raise MemoryConsentRequired("开启记忆前需要先授予长期记忆授权")

    row = _settings_row(session, user.id)
    if row is None:
        row = MemorySetting(
            user_id=user.id, extraction_enabled=False, retrieval_enabled=False
        )
        session.add(row)
        session.flush()
    if extraction_enabled is not None:
        row.extraction_enabled = extraction_enabled
    if retrieval_enabled is not None:
        row.retrieval_enabled = retrieval_enabled
    session.flush()
    return row


# ---------------------------------------------------------------- 读取


def _scoped(
    session: Session,
    user: User,
    public_id: str,
    *,
    include_deleted: bool = False,
    for_update: bool = False,
) -> Memory:
    stmt = select(Memory).where(Memory.public_id == public_id)
    if for_update:
        stmt = stmt.with_for_update()
    memory = session.scalar(stmt)
    if memory is None or (memory.status == MemoryStatus.DELETED and not include_deleted):
        raise NotFoundError("记忆不存在")
    if memory.user_id != user.id:
        raise ForbiddenError("禁止访问其他用户的记忆")
    return memory


def get_memory(session: Session, user: User, public_id: str) -> Memory:
    return _scoped(session, user, public_id)


def list_memories(
    session: Session,
    user: User,
    *,
    status: MemoryStatus = MemoryStatus.ACTIVE,
    memory_type: MemoryType | None = None,
    query: str | None = None,
    limit: int = 50,
) -> list[Memory]:
    stmt = select(Memory).where(Memory.user_id == user.id, Memory.status == status)
    if memory_type is not None:
        stmt = stmt.where(Memory.memory_type == memory_type)
    if query and query.strip():
        stmt = stmt.where(Memory.content.like(f"%{query.strip()[:MAX_QUERY_LENGTH]}%"))
    stmt = stmt.order_by(Memory.updated_at.desc(), Memory.id.desc()).limit(limit)
    return list(session.scalars(stmt).all())


def list_pending(session: Session, user: User, *, limit: int = 50) -> list[Memory]:
    return list(
        session.scalars(
            select(Memory)
            .where(
                Memory.user_id == user.id,
                Memory.status.in_(
                    (MemoryStatus.CANDIDATE, MemoryStatus.PENDING_CONFIRMATION)
                ),
            )
            .order_by(Memory.created_at.desc(), Memory.id.desc())
            .limit(limit)
        ).all()
    )


def list_versions(session: Session, user: User, public_id: str) -> list[MemoryVersion]:
    memory = _scoped(session, user, public_id)
    return list(
        session.scalars(
            select(MemoryVersion)
            .where(MemoryVersion.memory_id == memory.id)
            .order_by(MemoryVersion.version.asc())
        ).all()
    )


def list_summaries(
    session: Session,
    user: User,
    *,
    conversation_public_id: str | None = None,
    limit: int = 5,
) -> list[tuple[MemorySummary, list[int]]]:
    """返回摘要及其来源消息序号（摘要可追溯到原始消息）。"""
    stmt = select(MemorySummary).where(MemorySummary.user_id == user.id)
    if conversation_public_id:
        conversation = session.scalar(
            select(Conversation).where(Conversation.public_id == conversation_public_id)
        )
        if conversation is None:
            raise NotFoundError("会话不存在")
        if conversation.user_id != user.id:
            raise ForbiddenError("禁止访问其他用户的会话")
        stmt = stmt.where(MemorySummary.conversation_id == conversation.id)
    summaries = list(
        session.scalars(stmt.order_by(MemorySummary.created_at.desc()).limit(limit)).all()
    )
    result: list[tuple[MemorySummary, list[int]]] = []
    for summary in summaries:
        sequences = list(
            session.scalars(
                select(MemorySummarySource.message_sequence)
                .where(MemorySummarySource.summary_id == summary.id)
                .order_by(MemorySummarySource.id.asc())
            ).all()
        )
        result.append((summary, [item for item in sequences if item is not None]))
    return result


# ---------------------------------------------------------------- 写入


def _add_version(
    session: Session,
    memory: Memory,
    *,
    change_type: MemoryChangeType,
    actor_type: ActorType,
    actor_id: str | None = None,
    reason: str | None = None,
) -> None:
    session.add(
        MemoryVersion(
            memory_id=memory.id,
            version=memory.version,
            content=memory.content,
            memory_type=memory.memory_type.value,
            status=memory.status.value,
            change_type=change_type.value,
            actor_type=actor_type.value,
            actor_id=actor_id,
            reason=reason,
        )
    )


def _add_event(
    session: Session,
    memory: Memory,
    *,
    user_id: int,
    event_type: MemoryEventType,
    actor_type: ActorType,
    actor_id: str | None = None,
    reason: str | None = None,
    before: dict | None = None,
    after: dict | None = None,
) -> None:
    session.add(
        MemoryEvent(
            memory_id=memory.id,
            user_id=user_id,
            event_type=event_type.value,
            before_json=before,
            after_json=after,
            actor_type=actor_type.value,
            actor_id=actor_id,
            reason=reason,
        )
    )


def _enqueue_index(session: Session, memory: Memory, event_type: str) -> None:
    memory.index_status = (
        MemoryIndexStatus.DELETE_PENDING
        if event_type == "memory.index.delete"
        else MemoryIndexStatus.PENDING_SYNC
    )
    outbox.enqueue(
        session,
        aggregate_type="memory",
        aggregate_id=memory.public_id,
        event_type=event_type,
        payload={
            "memory_id": memory.public_id,
            "user_id": memory.user_id,
            "version": memory.version,
            "index_status": memory.index_status.value,
        },
    )


def _create_memory(
    session: Session,
    user: User,
    *,
    memory_type: MemoryType,
    content: str,
    sensitivity: MemorySensitivity,
    source_type: MemorySourceType,
    status: MemoryStatus,
    confidence: float | None,
    conversation_id: int | None,
    message_id: int | None,
    evidence: str | None,
    reason: str | None,
) -> Memory:
    now = utcnow()
    memory = Memory(
        user_id=user.id,
        memory_type=memory_type,
        content=content,
        confidence=Decimal(str(confidence)) if confidence is not None else None,
        source_type=source_type,
        source_conversation_id=conversation_id,
        source_message_id=message_id,
        status=status,
        sensitivity_level=sensitivity,
        version=1,
        valid_from=now if status == MemoryStatus.ACTIVE else None,
        last_confirmed_at=now if status == MemoryStatus.ACTIVE else None,
    )
    session.add(memory)
    session.flush()
    _add_version(
        session,
        memory,
        change_type=MemoryChangeType.CREATE,
        actor_type=ActorType.USER if source_type != MemorySourceType.SYSTEM else ActorType.SYSTEM,
        actor_id=user.public_id,
        reason=reason,
    )
    session.add(
        MemorySource(
            memory_id=memory.id,
            source_type=source_type.value,
            conversation_id=conversation_id,
            message_id=message_id,
            evidence_excerpt=(evidence or "")[:200] or None,
        )
    )
    _add_event(
        session,
        memory,
        user_id=user.id,
        event_type=MemoryEventType.EXTRACTED,
        actor_type=ActorType.SYSTEM,
        reason=reason,
        after={"status": status.value, "sensitivity": sensitivity.value},
    )
    if status == MemoryStatus.ACTIVE:
        _enqueue_index(session, memory, "memory.index.upsert")
    return memory


def _best_match(memories: list[Memory], content: str) -> tuple[Memory | None, float]:
    best: Memory | None = None
    best_score = 0.0
    for item in memories:
        score = policy.similarity(item.content, content)
        if score > best_score:
            best, best_score = item, score
    return best, best_score


def _active_of_type(session: Session, user_id: int, memory_type: MemoryType) -> list[Memory]:
    return list(
        session.scalars(
            select(Memory)
            .where(
                Memory.user_id == user_id,
                Memory.status == MemoryStatus.ACTIVE,
                Memory.memory_type == memory_type,
            )
            .order_by(Memory.updated_at.desc())
            .limit(50)
        ).all()
    )


def _apply_correction(
    session: Session,
    user: User,
    target: Memory,
    candidate: policy.MemoryCandidate,
    *,
    conversation_id: int | None,
    message_id: int | None,
    evidence: str | None,
) -> Memory:
    """用户显式纠正优先于旧记忆：更新内容并递增版本，保留历史快照。"""
    before = {"content": target.content, "version": target.version}
    target.content = candidate.content
    target.memory_type = candidate.memory_type
    target.source_type = MemorySourceType.USER_STATED
    target.source_conversation_id = conversation_id
    target.source_message_id = message_id
    target.version += 1
    target.last_confirmed_at = utcnow()
    _add_version(
        session,
        target,
        change_type=MemoryChangeType.UPDATE,
        actor_type=ActorType.USER,
        actor_id=user.public_id,
        reason="user_correction",
    )
    session.add(
        MemorySource(
            memory_id=target.id,
            source_type=MemorySourceType.USER_STATED.value,
            conversation_id=conversation_id,
            message_id=message_id,
            evidence_excerpt=(evidence or "")[:200] or None,
        )
    )
    _add_event(
        session,
        target,
        user_id=user.id,
        event_type=MemoryEventType.CORRECTED,
        actor_type=ActorType.USER,
        actor_id=user.public_id,
        reason="user_correction",
        before=before,
        after={"content": target.content, "version": target.version},
    )
    _enqueue_index(session, target, "memory.index.upsert")
    return target


def capture_turn(
    session: Session,
    *,
    user_id: int,
    conversation_id: int | None,
    message_id: int | None,
    text: str,
    trace_id: str | None = None,
) -> list[Memory]:
    """从一轮用户消息提取候选；开关关闭或未授权时不做任何写入。"""
    user = session.get(User, user_id)
    if user is None:
        return []
    if not extraction_allowed(session, user_id):
        return []

    created: list[Memory] = []
    for candidate in policy.extract_candidates(text):
        memory = _store_candidate(
            session,
            user,
            candidate,
            text=text,
            conversation_id=conversation_id,
            message_id=message_id,
            trace_id=trace_id,
        )
        if memory is not None:
            created.append(memory)
    if created:
        log.info(
            "memory.candidate.captured",
            user_id=user_id,
            conversation_id=conversation_id,
            count=len(created),
            trace_id=trace_id,
        )
    return created


def _store_candidate(
    session: Session,
    user: User,
    candidate: policy.MemoryCandidate,
    *,
    text: str,
    conversation_id: int | None,
    message_id: int | None,
    trace_id: str | None,
) -> Memory | None:
    if candidate.sensitivity != MemorySensitivity.NORMAL and not consent_service.is_granted(
        session, user.id, ConsentType.SENSITIVE_MEMORY
    ):
        log.info(
            "memory.candidate.skipped",
            reason="sensitive_consent_missing",
            user_id=user.id,
            trace_id=trace_id,
        )
        return None

    target, score = _best_match(
        _active_of_type(session, user.id, candidate.memory_type), candidate.content
    )
    if target is not None and score >= policy.CONFLICT_SIMILARITY_THRESHOLD:
        if policy.normalize(target.content) == policy.normalize(candidate.content):
            return None  # NO_ACTION：同一条记忆，无需变更
        if policy.has_correction_marker(text) and candidate.sensitivity == MemorySensitivity.NORMAL:
            return _apply_correction(
                session,
                user,
                target,
                candidate,
                conversation_id=conversation_id,
                message_id=message_id,
                evidence=text,
            )
        # 冲突但无法确认用户意图：先让用户确认，不覆盖旧记忆
        return _create_memory(
            session,
            user,
            memory_type=candidate.memory_type,
            content=candidate.content,
            sensitivity=candidate.sensitivity,
            source_type=candidate.source_type,
            status=MemoryStatus.PENDING_CONFIRMATION,
            confidence=candidate.confidence,
            conversation_id=conversation_id,
            message_id=message_id,
            evidence=text,
            reason="conflict_uncertain",
        )

    settings = get_settings()
    auto_save = (
        allows_auto_save(candidate.sensitivity)
        and candidate.source_type == MemorySourceType.USER_STATED
        and settings.memory_auto_save_normal
    )
    return _create_memory(
        session,
        user,
        memory_type=candidate.memory_type,
        content=candidate.content,
        sensitivity=candidate.sensitivity,
        source_type=candidate.source_type,
        status=MemoryStatus.ACTIVE if auto_save else MemoryStatus.PENDING_CONFIRMATION,
        confidence=candidate.confidence,
        conversation_id=conversation_id,
        message_id=message_id,
        evidence=text,
        reason=None if auto_save else "requires_confirmation",
    )


def confirm(
    session: Session, user: User, public_id: str, *, expected_version: int
) -> Memory:
    memory = _scoped(session, user, public_id, for_update=True)
    if memory.status not in (MemoryStatus.CANDIDATE, MemoryStatus.PENDING_CONFIRMATION):
        raise ValueError("该记忆不在待确认状态")
    _ensure_version(memory, expected_version)
    if memory.sensitivity_level != MemorySensitivity.NORMAL and not consent_service.is_granted(
        session, user.id, ConsentType.SENSITIVE_MEMORY
    ):
        raise MemoryConsentRequired("保存敏感记忆前需要授予敏感记忆授权")
    if not extraction_allowed(session, user.id):
        raise MemoryConsentRequired("记忆功能未开启或授权已撤回")

    before = {"status": memory.status.value, "version": memory.version}
    memory.status = MemoryStatus.ACTIVE
    memory.source_type = MemorySourceType.USER_CONFIRMED
    memory.version += 1
    memory.last_confirmed_at = utcnow()
    memory.valid_from = memory.valid_from or utcnow()
    _add_version(
        session,
        memory,
        change_type=MemoryChangeType.CONFIRM,
        actor_type=ActorType.USER,
        actor_id=user.public_id,
    )
    _add_event(
        session,
        memory,
        user_id=user.id,
        event_type=MemoryEventType.CONFIRMED,
        actor_type=ActorType.USER,
        actor_id=user.public_id,
        before=before,
        after={"status": memory.status.value, "version": memory.version},
    )
    _enqueue_index(session, memory, "memory.index.upsert")
    return memory


def reject(
    session: Session,
    user: User,
    public_id: str,
    *,
    expected_version: int,
    reason: str | None = None,
) -> Memory:
    memory = _scoped(session, user, public_id, for_update=True)
    if memory.status not in (MemoryStatus.CANDIDATE, MemoryStatus.PENDING_CONFIRMATION):
        raise ValueError("该记忆不在待确认状态")
    _ensure_version(memory, expected_version)
    before = {"status": memory.status.value, "version": memory.version}
    memory.status = MemoryStatus.REJECTED
    memory.version += 1
    _add_version(
        session,
        memory,
        change_type=MemoryChangeType.REJECT,
        actor_type=ActorType.USER,
        actor_id=user.public_id,
        reason=(reason or "")[:200] or None,
    )
    _add_event(
        session,
        memory,
        user_id=user.id,
        event_type=MemoryEventType.REJECTED,
        actor_type=ActorType.USER,
        actor_id=user.public_id,
        reason=(reason or "")[:200] or None,
        before=before,
        after={"status": memory.status.value, "version": memory.version},
    )
    return memory


def correct(
    session: Session,
    user: User,
    public_id: str,
    *,
    expected_version: int,
    content: str | None = None,
    memory_type: MemoryType | None = None,
) -> Memory:
    memory = _scoped(session, user, public_id, for_update=True)
    if memory.status not in (MemoryStatus.ACTIVE, MemoryStatus.PENDING_CONFIRMATION):
        raise ValueError("该记忆当前状态不允许修改")
    _ensure_version(memory, expected_version)
    if content is not None:
        value = content.strip()
        if not value or len(value) > policy.MAX_MEMORY_CONTENT_LENGTH:
            raise ValueError(f"记忆内容长度需在 1~{policy.MAX_MEMORY_CONTENT_LENGTH} 之间")
        memory.content = value
    if memory_type is not None:
        memory.memory_type = memory_type
    memory.version += 1
    _add_version(
        session,
        memory,
        change_type=MemoryChangeType.UPDATE,
        actor_type=ActorType.USER,
        actor_id=user.public_id,
    )
    _add_event(
        session,
        memory,
        user_id=user.id,
        event_type=MemoryEventType.CORRECTED,
        actor_type=ActorType.USER,
        actor_id=user.public_id,
        after={"content": memory.content, "version": memory.version},
    )
    if memory.status == MemoryStatus.ACTIVE:
        _enqueue_index(session, memory, "memory.index.upsert")
    return memory


def delete(session: Session, user: User, public_id: str) -> Memory:
    """逻辑删除：立即阻断检索，派生索引清理走 Outbox（§13.6.4）。"""
    memory = _scoped(session, user, public_id, include_deleted=True, for_update=True)
    if memory.status == MemoryStatus.DELETED:
        return memory
    before = {"status": memory.status.value, "version": memory.version}
    memory.status = MemoryStatus.DELETED
    memory.deleted_at = utcnow()
    memory.version += 1
    _add_version(
        session,
        memory,
        change_type=MemoryChangeType.DELETE,
        actor_type=ActorType.USER,
        actor_id=user.public_id,
    )
    _add_event(
        session,
        memory,
        user_id=user.id,
        event_type=MemoryEventType.DELETED,
        actor_type=ActorType.USER,
        actor_id=user.public_id,
        before=before,
        after={"status": memory.status.value, "version": memory.version},
    )
    _enqueue_index(session, memory, "memory.index.delete")
    return memory


def _ensure_version(memory: Memory, expected_version: int) -> None:
    if memory.version != expected_version:
        raise MemoryVersionConflict("记忆已被更新，请刷新后重试")


# ---------------------------------------------------------------- 检索与上下文


@dataclass
class MemoryRetrievalOutcome:
    """一次混合检索的结果与可解释 Trace（不包含向量与正文以外的内部信号）。"""

    memories: list[Memory]
    context_block: str | None
    degraded: bool
    reason: str
    trace: dict = field(default_factory=dict)


def _evidence_excerpts(session: Session, memory_ids: list[int]) -> dict[int, str]:
    """读取每条记忆最近一条来源证据摘录（用于召回与词面评分）。"""
    if not memory_ids:
        return {}
    rows = session.execute(
        select(MemorySource.memory_id, MemorySource.evidence_excerpt)
        .where(
            MemorySource.memory_id.in_(memory_ids),
            MemorySource.evidence_excerpt.is_not(None),
        )
        .order_by(MemorySource.id.desc())
    ).all()
    excerpts: dict[int, str] = {}
    for memory_id, excerpt in rows:
        if excerpt and memory_id not in excerpts:
            excerpts[memory_id] = excerpt
    return excerpts


def retrieve_with_trace(
    session: Session,
    *,
    user_id: int,
    query: str,
    conversation_id: int | None = None,
    trace_id: str | None = None,
    store: Any = None,
) -> MemoryRetrievalOutcome:
    """混合检索入口：权限 -> 关键词 + 向量 -> 合并去重 -> 回查 -> 过滤 -> 评分 -> 注入。

    MySQL 是记忆事实唯一权威源：
      - 向量命中必须按当前用户回查 MySQL，回查不到的一律丢弃；
      - 每条候选都要再过一次权限/敏感性/状态/有效期校验；
      - Embedding/Milvus 故障时降级为关键词检索，但权限检查不会跳过。
    """
    started = time.perf_counter()
    settings = get_settings()
    normalized = (query or "").strip()
    limit = max(settings.memory_retrieval_limit, 1)
    permission = memory_permission.evaluate(session, user_id)
    trace: dict[str, Any] = {
        "trace_id": trace_id,
        "permission_allowed": permission.allowed,
        "permission_reason": permission.reason,
        "keyword_candidates": 0,
        "vector_candidates": 0,
        "merged_candidates": 0,
        "filtered": [],
        "low_score_dropped": 0,
        "injected": [],
        "vector_degraded": False,
        "vector_reason": None,
        "latency_ms": 0,
    }

    if not permission.allowed:
        trace["latency_ms"] = int((time.perf_counter() - started) * 1000)
        return MemoryRetrievalOutcome(
            memories=[],
            context_block=None,
            degraded=False,
            reason=permission.reason,
            trace=trace,
        )
    if not normalized:
        trace["latency_ms"] = int((time.perf_counter() - started) * 1000)
        return MemoryRetrievalOutcome(
            memories=[], context_block=None, degraded=False, reason="empty_query", trace=trace
        )

    now = utcnow()
    tokens = policy.keywords(normalized)
    keyword_scores: dict[str, float] = {}
    memories: dict[str, Memory] = {}
    if tokens:
        content_match = or_(*[Memory.content.like(f"%{token}%") for token in tokens])
        # 记忆正文是模板化改写（"用户喜欢…"），会丢掉原始措辞（"最近…感到放松"）。
        # 召回同时匹配来源证据摘录，否则用户换个说法就再也找不到这条记忆。
        excerpt_match = select(MemorySource.memory_id).where(
            MemorySource.evidence_excerpt.is_not(None),
            or_(
                *[
                    MemorySource.evidence_excerpt.like(f"%{token}%")
                    for token in tokens
                ]
            ),
        )
        rows = list(
            session.scalars(
                select(Memory)
                .where(
                    Memory.user_id == user_id,
                    Memory.status == MemoryStatus.ACTIVE,
                    or_(Memory.valid_until.is_(None), Memory.valid_until > now),
                    or_(content_match, Memory.id.in_(excerpt_match)),
                )
                .order_by(Memory.updated_at.desc())
                .limit(limit * max(1, settings.memory_keyword_candidate_multiplier))
            ).all()
        )
        excerpts = _evidence_excerpts(session, [row.id for row in rows])
        for row in rows:
            memories[row.public_id] = row
            keyword_scores[row.public_id] = max(
                reranker.lexical_score(normalized, row.content),
                reranker.lexical_score(normalized, excerpts.get(row.id, "")),
            )
    trace["keyword_candidates"] = len(keyword_scores)

    vector_scores: dict[str, float] = {}
    if settings.memory_hybrid_enabled:
        recalled = vector_retriever.recall(
            user_id=user_id,
            query=normalized,
            limit=settings.memory_vector_top_k,
            store=store,
        )
        vector_scores = {hit.memory_public_id: hit.score for hit in recalled.hits}
        trace["vector_candidates"] = len(vector_scores)
        trace["vector_degraded"] = recalled.degraded
        trace["vector_reason"] = recalled.reason

    # 向量命中必须回查 MySQL（按当前用户隔离，不信任 Milvus 元数据）
    missing_ids = [memory_id for memory_id in vector_scores if memory_id not in memories]
    if missing_ids:
        for row in session.scalars(
            select(Memory).where(
                Memory.user_id == user_id, Memory.public_id.in_(missing_ids)
            )
        ).all():
            memories[row.public_id] = row

    candidates = candidate_merger.merge(keyword_scores, vector_scores, memories)
    trace["merged_candidates"] = len(candidates)

    permitted = []
    filtered: list[dict[str, str]] = []
    for candidate in candidates:
        allowed, reason = memory_permission.memory_allowed(permission, candidate.memory, now=now)
        if allowed:
            permitted.append(candidate)
        else:
            filtered.append({"memory_id": candidate.memory.public_id, "reason": reason})
    trace["filtered"] = filtered[:10]

    ranked = reranker.rank(permitted, now=now)
    trace["low_score_dropped"] = sum(1 for item in ranked if not item.injected)
    injected = [item for item in ranked if item.injected][:limit]

    for item in injected:
        session.add(
            MemoryAccessLog(
                memory_id=item.memory.id,
                user_id=user_id,
                conversation_id=conversation_id,
                access_type=MemoryAccessType.RETRIEVAL.value,
                trace_id=trace_id,
            )
        )
    session.flush()

    trace["injected"] = [
        {
            "memory_id": item.memory.public_id,
            "score": item.score,
            "tier": item.tier,
            "matched_by": item.matched_by,
        }
        for item in injected
    ]
    trace["latency_ms"] = int((time.perf_counter() - started) * 1000)
    log.info(
        "memory.retrieval.hybrid",
        user_id=user_id,
        keyword_candidates=trace["keyword_candidates"],
        vector_candidates=trace["vector_candidates"],
        merged=trace["merged_candidates"],
        filtered=len(filtered),
        injected=len(injected),
        vector_degraded=trace["vector_degraded"],
        trace_id=trace_id,
    )
    return MemoryRetrievalOutcome(
        memories=[item.memory for item in injected],
        context_block=context_builder.build_block(
            injected, max_items=settings.memory_context_max_items
        ),
        degraded=bool(trace["vector_degraded"]),
        reason="degraded_keyword_only" if trace["vector_degraded"] else "ok",
        trace=trace,
    )


def retrieve_for_turn(
    session: Session,
    *,
    user_id: int,
    query: str,
    conversation_id: int | None = None,
    trace_id: str | None = None,
    store: Any = None,
) -> list[Memory]:
    """按用户隔离的混合检索；关闭记忆或未授权时返回空。"""
    outcome = retrieve_with_trace(
        session,
        user_id=user_id,
        query=query,
        conversation_id=conversation_id,
        trace_id=trace_id,
        store=store,
    )
    return outcome.memories


def build_context_block(memories: list[Memory], *, max_items: int) -> str | None:
    """把检索到的记忆组装成上下文块；无结果时返回 None（不得编造记忆）。"""
    if not memories:
        return None
    items = memories[: max(1, max_items)]
    lines = [f"- {item.content}" for item in items]
    return context_builder.CONTEXT_INSTRUCTION + "\n" + "\n".join(lines)


# ---------------------------------------------------------------- 阶段摘要


def refresh_summary(
    session: Session,
    *,
    user_id: int,
    conversation_id: int,
    min_messages: int | None = None,
) -> MemorySummary | None:
    """基于最近对话生成规则式阶段摘要，并登记来源消息（可追溯）。"""
    if not extraction_allowed(session, user_id):
        return None
    threshold = min_messages or get_settings().memory_summary_min_messages
    messages = list(
        session.scalars(
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.user_id == user_id,
                Message.role.in_((MessageRole.USER, MessageRole.ASSISTANT)),
                Message.status == MessageStatus.COMPLETED,
            )
            .order_by(Message.sequence.desc())
            .limit(threshold)
        ).all()
    )
    if len(messages) < threshold:
        return None
    messages.reverse()

    lines: list[str] = []
    for message in messages:
        text = (message.content_text or "").strip().replace("\n", " ")
        if not text:
            continue
        speaker = "用户" if message.role == MessageRole.USER else "助手"
        lines.append(f"{speaker}：{text[:SUMMARY_LINE_LENGTH]}")
    if not lines:
        return None

    current = session.scalar(
        select(func.coalesce(func.max(MemorySummary.version), 0)).where(
            MemorySummary.conversation_id == conversation_id
        )
    )
    summary = MemorySummary(
        user_id=user_id,
        conversation_id=conversation_id,
        version=int(current or 0) + 1,
        summary_text="；".join(lines)[:SUMMARY_TEXT_LIMIT],
        message_count=len(messages),
        period_start=messages[0].created_at,
        period_end=messages[-1].created_at,
    )
    session.add(summary)
    session.flush()
    for message in messages:
        session.add(
            MemorySummarySource(
                summary_id=summary.id,
                message_id=message.id,
                message_sequence=message.sequence,
            )
        )
    session.flush()
    log.info(
        "memory.summary.refreshed",
        user_id=user_id,
        conversation_id=conversation_id,
        version=summary.version,
        message_count=summary.message_count,
    )
    return summary

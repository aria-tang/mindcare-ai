"""记忆管理接口（V2.3 §13.6 / §12.3.4）。

边界：
  - 只返回当前用户的记忆，跨用户一律 403；
  - 不返回内部 embedding、来源对话全文或模型内部置信度；
  - 状态迁移只能走 confirm/reject/delete 与受白名单约束的 PATCH。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from mindcare.modules.identity.api.deps import current_user, db_session
from mindcare.modules.identity.infrastructure.models import User
from mindcare.modules.identity.infrastructure.repository import ForbiddenError, NotFoundError
from mindcare.modules.memory.application import service as memory_service
from mindcare.modules.memory.domain import policy
from mindcare.modules.memory.domain.enums import MemoryStatus, MemoryType
from mindcare.modules.memory.infrastructure.models import Memory

router = APIRouter(prefix="/api/v1", tags=["memory"])


class MemoryItemOut(BaseModel):
    id: str
    category: str
    content: str
    status: str
    sensitivity: str
    source_type: str
    confidence: float | None = None
    version: int
    created_at: str | None
    updated_at: str | None


class MemoryVersionOut(BaseModel):
    version: int
    content: str
    status: str
    change_type: str
    actor_type: str
    created_at: str | None


class MemoryConfirmIn(BaseModel):
    expected_version: int = Field(ge=1)


class MemoryRejectIn(BaseModel):
    expected_version: int = Field(ge=1)
    reason: str | None = Field(default=None, max_length=200)


class MemoryPatchIn(BaseModel):
    expected_version: int = Field(ge=1)
    content: str | None = Field(default=None, max_length=policy.MAX_MEMORY_CONTENT_LENGTH)
    category: MemoryType | None = None


class MemorySettingsOut(BaseModel):
    extraction_enabled: bool
    retrieval_enabled: bool
    consent_granted: bool
    sensitive_consent_granted: bool
    policy_version: str


class MemorySettingsIn(BaseModel):
    extraction_enabled: bool | None = None
    retrieval_enabled: bool | None = None


class ExtractionStatusOut(BaseModel):
    extraction_enabled: bool
    consent_granted: bool
    can_extract: bool
    reason: str
    policy_version: str
    note: str


class MemorySummaryOut(BaseModel):
    version: int
    summary: str
    message_count: int
    created_at: str | None
    source_sequences: list[int]


def _iso(value) -> str | None:
    return None if value is None else value.isoformat(timespec="seconds") + "Z"


def _error(exc: Exception) -> HTTPException:
    if isinstance(exc, NotFoundError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "not_found", "message": str(exc)},
        )
    if isinstance(exc, ForbiddenError):
        return HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "forbidden", "message": str(exc)},
        )
    if isinstance(exc, memory_service.MemoryVersionConflict):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "version_conflict", "message": str(exc)},
        )
    if isinstance(exc, memory_service.MemoryConsentRequired):
        return HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "consent_required", "message": str(exc)},
        )
    if isinstance(exc, ValueError):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "invalid_memory", "message": str(exc)},
        )
    raise exc


def _domain_errors() -> tuple[type[Exception], ...]:
    return (
        NotFoundError,
        ForbiddenError,
        ValueError,
        memory_service.MemoryVersionConflict,
        memory_service.MemoryConsentRequired,
    )


def _item_out(memory: Memory) -> MemoryItemOut:
    return MemoryItemOut(
        id=memory.public_id,
        category=memory.memory_type.value,
        content=memory.content,
        status=memory.status.value,
        sensitivity=memory.sensitivity_level.value,
        source_type=memory.source_type.value,
        # 模型内部置信度不向用户暴露（§13.2.3）
        confidence=None,
        version=memory.version,
        created_at=_iso(memory.created_at),
        updated_at=_iso(memory.updated_at),
    )


@router.get("/memories", response_model=list[MemoryItemOut])
def list_my_memories(
    status_filter: MemoryStatus = Query(default=MemoryStatus.ACTIVE, alias="status"),
    category: MemoryType | None = Query(default=None),
    q: str | None = Query(default=None, max_length=100),
    limit: int = Query(default=50, ge=1, le=100),
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> list[MemoryItemOut]:
    items = memory_service.list_memories(
        session, user, status=status_filter, memory_type=category, query=q, limit=limit
    )
    return [_item_out(item) for item in items]


@router.get("/memories/pending", response_model=list[MemoryItemOut])
def list_pending_memories(
    limit: int = Query(default=50, ge=1, le=100),
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> list[MemoryItemOut]:
    return [_item_out(item) for item in memory_service.list_pending(session, user, limit=limit)]


@router.get("/memories/{memory_id}", response_model=MemoryItemOut)
def get_my_memory(
    memory_id: str,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> MemoryItemOut:
    try:
        memory = memory_service.get_memory(session, user, memory_id)
    except (NotFoundError, ForbiddenError) as exc:
        raise _error(exc) from exc
    return _item_out(memory)


@router.get("/memories/{memory_id}/versions", response_model=list[MemoryVersionOut])
def list_my_memory_versions(
    memory_id: str,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> list[MemoryVersionOut]:
    try:
        versions = memory_service.list_versions(session, user, memory_id)
    except (NotFoundError, ForbiddenError) as exc:
        raise _error(exc) from exc
    return [
        MemoryVersionOut(
            version=item.version,
            content=item.content,
            status=item.status,
            change_type=item.change_type,
            actor_type=item.actor_type,
            created_at=_iso(item.created_at),
        )
        for item in versions
    ]


@router.patch("/memories/{memory_id}", response_model=MemoryItemOut)
def patch_my_memory(
    memory_id: str,
    payload: MemoryPatchIn,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> MemoryItemOut:
    """用户纠正：内容与分类可改，来源/归属/置信度不可由客户端修改。"""
    try:
        memory = memory_service.correct(
            session,
            user,
            memory_id,
            expected_version=payload.expected_version,
            content=payload.content,
            memory_type=payload.category,
        )
    except _domain_errors() as exc:
        session.rollback()
        raise _error(exc) from exc
    body = _item_out(memory)
    session.commit()
    return body


@router.post("/memories/{memory_id}/confirm", response_model=MemoryItemOut)
def confirm_my_memory(
    memory_id: str,
    payload: MemoryConfirmIn,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> MemoryItemOut:
    try:
        memory = memory_service.confirm(
            session, user, memory_id, expected_version=payload.expected_version
        )
    except _domain_errors() as exc:
        session.rollback()
        raise _error(exc) from exc
    body = _item_out(memory)
    session.commit()
    return body


@router.post("/memories/{memory_id}/reject", response_model=MemoryItemOut)
def reject_my_memory(
    memory_id: str,
    payload: MemoryRejectIn,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> MemoryItemOut:
    try:
        memory = memory_service.reject(
            session,
            user,
            memory_id,
            expected_version=payload.expected_version,
            reason=payload.reason,
        )
    except _domain_errors() as exc:
        session.rollback()
        raise _error(exc) from exc
    body = _item_out(memory)
    session.commit()
    return body


@router.delete("/memories/{memory_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_my_memory(
    memory_id: str,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> None:
    """逻辑删除：请求成功即检索不可见；派生索引清理异步执行。"""
    try:
        memory_service.delete(session, user, memory_id)
    except (NotFoundError, ForbiddenError) as exc:
        session.rollback()
        raise _error(exc) from exc
    session.commit()


@router.get("/memory/settings", response_model=MemorySettingsOut)
def get_memory_settings(
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> MemorySettingsOut:
    state = memory_service.state_of(session, user)
    return MemorySettingsOut(
        extraction_enabled=state.extraction_enabled,
        retrieval_enabled=state.retrieval_enabled,
        consent_granted=state.consent_granted,
        sensitive_consent_granted=state.sensitive_consent_granted,
        policy_version=policy.MEMORY_POLICY_VERSION,
    )


@router.patch("/memory/settings", response_model=MemorySettingsOut)
def patch_memory_settings(
    payload: MemorySettingsIn,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> MemorySettingsOut:
    try:
        memory_service.update_settings(
            session,
            user,
            extraction_enabled=payload.extraction_enabled,
            retrieval_enabled=payload.retrieval_enabled,
        )
    except memory_service.MemoryConsentRequired as exc:
        session.rollback()
        raise _error(exc) from exc
    body = get_memory_settings(user=user, session=session)
    session.commit()
    return body


@router.get("/memory/extraction-status", response_model=ExtractionStatusOut)
def get_extraction_status(
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> ExtractionStatusOut:
    """解释当前是否会自动生成记忆候选，避免「候选长期为空」时用户无从判断。"""
    state = memory_service.state_of(session, user)
    if not state.consent_granted:
        reason = "尚未授予长期记忆授权，系统不会提取记忆候选。"
    elif not state.extraction_enabled:
        reason = "自动提取已关闭，系统不会生成新的记忆候选。"
    else:
        reason = (
            "自动提取已开启：仅当对话中出现明确的第一人称偏好、目标或事实陈述时"
            "才会生成候选，闲聊不会产生候选。"
        )
    return ExtractionStatusOut(
        extraction_enabled=state.extraction_enabled,
        consent_granted=state.consent_granted,
        can_extract=state.consent_granted and state.extraction_enabled,
        reason=reason,
        policy_version=policy.MEMORY_POLICY_VERSION,
        note="候选必须经你确认后才会成为生效记忆；你可以随时拒绝或删除。",
    )


@router.get("/memory/summaries", response_model=list[MemorySummaryOut])
def list_my_memory_summaries(
    conversation_id: str | None = Query(default=None),
    limit: int = Query(default=5, ge=1, le=20),
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> list[MemorySummaryOut]:
    try:
        summaries = memory_service.list_summaries(
            session, user, conversation_public_id=conversation_id, limit=limit
        )
    except (NotFoundError, ForbiddenError) as exc:
        raise _error(exc) from exc
    return [
        MemorySummaryOut(
            version=item.version,
            summary=item.summary_text,
            message_count=item.message_count,
            created_at=_iso(item.created_at),
            source_sequences=sequences,
        )
        for item, sequences in summaries
    ]

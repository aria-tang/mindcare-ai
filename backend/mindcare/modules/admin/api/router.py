"""管理后台 HTTP 接口（阶段 11）。

权限与安全边界：
  - 每个端点都由 `require_permission` 系守卫强制校验，前端隐藏按钮不构成授权；
  - 权限拒绝会写安全审计（`permission.denied`），便于越权巡査；
  - 高危写操作（停用用户、后台账号变更、配置激活/回滚）要求 `X-Confirm-Token`
    二次确认，令牌绑定操作人 + 动作 + 资源 + 载荷摘要；
  - 管理员默认**不能**读取完整私密对话：会话接口只返回元数据与安全评估聚合，
    正文端点固定拒绝并写入 `conversation.content_denied` 审计。
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mindcare.modules.admin.application import audit as audit_service
from mindcare.modules.admin.application import configs, confirmations, monitoring, users
from mindcare.modules.admin.domain.enums import (
    AuditResult,
    ConfigType,
    TaskSource,
)
from mindcare.modules.admin.domain.policy import (
    AdminDomainError,
    ConfirmationRequired,
    InvalidAdminOperation,
    mask_identifier,
    requires_confirmation,
)
from mindcare.modules.conversation.infrastructure.models import Conversation, Message
from mindcare.modules.identity.api.deps import current_admin, db_session
from mindcare.modules.identity.domain.enums import AdminRole, UserStatus
from mindcare.modules.identity.domain.rbac import Permission, has_permission
from mindcare.modules.identity.infrastructure.models import AdminUser, User
from mindcare.modules.identity.infrastructure.repository import NotFoundError
from mindcare.modules.safety.infrastructure.models import SafetyAssessment

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat(timespec="seconds") + "Z"


def _trace(request: Request) -> str | None:
    value = getattr(request.state, "request_id", None)
    return str(value)[:64] if value else None


def _error(exc: Exception) -> HTTPException:
    if isinstance(exc, NotFoundError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "not_found", "message": str(exc)},
        )
    if isinstance(exc, AdminDomainError):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": exc.code, "message": str(exc)},
        )
    raise exc


def _audited_guard(permission: Permission):
    """权限守卫：拒绝时写审计并返回 403。"""

    def _guard(
        request: Request,
        admin: AdminUser = Depends(current_admin),
        session: Session = Depends(db_session),
    ) -> AdminUser:
        if not has_permission(admin.role, permission):
            audit_service.record(
                session,
                admin=admin,
                action="permission.denied",
                resource_type="permission",
                resource_public_id=permission.value,
                result=AuditResult.DENIED,
                reason_code="forbidden",
                trace_id=_trace(request),
            )
            session.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"code": "forbidden", "message": f"缺少权限 {permission.value}"},
            )
        return admin

    return _guard


user_read = _audited_guard(Permission.USER_READ)
user_manage = _audited_guard(Permission.USER_MANAGE)
conversation_read = _audited_guard(Permission.CONVERSATION_READ)
config_read = _audited_guard(Permission.SYSTEM_CONFIG_READ)
config_write = _audited_guard(Permission.SYSTEM_CONFIG_WRITE)
audit_read = _audited_guard(Permission.AUDIT_READ)
dashboard_read = _audited_guard(Permission.DASHBOARD_READ)


def _assert_safety_config(admin: AdminUser) -> None:
    """Safety 规则版本属于安全策略变更，除系统配置权限外还需 Safety 写权限。"""
    if not has_permission(admin.role, Permission.SAFETY_WRITE):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "forbidden",
                "message": f"缺少权限 {Permission.SAFETY_WRITE.value}",
            },
        )


def _consume_confirmation(
    session: Session,
    admin: AdminUser,
    request: Request,
    *,
    action: str,
    resource_type: str,
    resource_public_id: str | None,
    payload: dict | None,
) -> None:
    token = (request.headers.get("x-confirm-token") or "").strip()
    if not token:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "code": ConfirmationRequired.code,
                "message": "该操作需要二次确认：请先调用 POST /api/v1/admin/confirmations 获取令牌",
            },
        )
    try:
        confirmations.consume(
            session,
            admin,
            token=token,
            action=action,
            resource_type=resource_type,
            resource_public_id=resource_public_id,
            payload=payload,
        )
    except AdminDomainError as exc:
        raise _error(exc) from exc


# ------------------------------------------------------------------ Schemas


class IdentityOut(BaseModel):
    identity_type: str
    identifier: str
    verified: bool
    last_login_at: str | None


class UserItemOut(BaseModel):
    id: str
    nickname: str | None
    status: str
    created_at: str | None
    last_active_at: str | None
    identities: list[IdentityOut]


class UserListOut(BaseModel):
    items: list[UserItemOut]
    total: int


class UserDetailOut(BaseModel):
    user: UserItemOut
    stats: dict


class AdminItemOut(BaseModel):
    id: str
    username: str
    display_name: str
    role: str
    status: str
    must_change_password: bool
    last_login_at: str | None
    created_at: str | None


class AdminListOut(BaseModel):
    items: list[AdminItemOut]


class AdminCreateIn(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    display_name: str = Field(min_length=1, max_length=64)
    role: AdminRole = AdminRole.READONLY
    password: str = Field(min_length=10, max_length=128)


class AdminPatchIn(BaseModel):
    role: AdminRole


class ConfirmIn(BaseModel):
    action: str = Field(min_length=1, max_length=64)
    resource_type: str = Field(min_length=1, max_length=64)
    resource_public_id: str | None = Field(default=None, max_length=64)
    payload: dict | None = None


class ConfirmationOut(BaseModel):
    token: str
    expires_at: str


class ConversationItemOut(BaseModel):
    id: str
    user_id: str
    status: str
    message_count: int
    last_message_at: str | None
    created_at: str | None


class ConversationListOut(BaseModel):
    items: list[ConversationItemOut]
    total: int


class ConversationDetailOut(BaseModel):
    conversation: ConversationItemOut
    safety_summary: dict


class ConfigVersionOut(BaseModel):
    version: str
    status: str
    checksum: str
    change_summary: str | None
    activated_at: str | None
    archived_at: str | None
    rollback_of_version: str | None
    created_at: str | None


class ConfigCatalogItemOut(BaseModel):
    config_type: str
    config_key: str
    active_version: str | None
    activated_at: str | None
    version_count: int
    runtime: dict | None
    drift: bool | None


class ConfigDetailOut(BaseModel):
    config_type: str
    config_key: str
    active_version: str | None
    runtime: dict | None
    drift: bool | None
    versions: list[ConfigVersionOut]


class ConfigListOut(BaseModel):
    items: list[ConfigCatalogItemOut]


class ConfigVersionIn(BaseModel):
    version: str = Field(min_length=1, max_length=32)
    content: dict | None = None
    change_summary: str | None = Field(default=None, max_length=300)


class RollbackIn(BaseModel):
    target_version: str | None = Field(default=None, max_length=32)


class AuditLogOut(BaseModel):
    id: str
    actor_type: str
    actor: str | None
    action: str
    resource_type: str
    resource_id: str | None
    result: str
    reason_code: str | None
    before: dict | None
    after: dict | None
    trace_id: str | None
    created_at: str | None


class AuditLogListOut(BaseModel):
    items: list[AuditLogOut]
    total: int


class TaskOut(BaseModel):
    source: str
    id: str
    kind: str
    status: str
    attempts: int
    scheduled_at: str | None
    error_code: str | None
    created_at: str | None


class TaskListOut(BaseModel):
    items: list[TaskOut]


# ------------------------------------------------------------------ 用户


def _identity_out(identity) -> IdentityOut:
    return IdentityOut(
        identity_type=identity.identity_type.value,
        identifier=mask_identifier(identity.identity_type.value, identity.identifier),
        verified=identity.verified_at is not None,
        last_login_at=_iso(identity.last_login_at),
    )


def _user_item(session: Session, user: User) -> UserItemOut:
    return UserItemOut(
        id=user.public_id,
        nickname=user.nickname,
        status=user.status.value,
        created_at=_iso(user.created_at),
        last_active_at=_iso(user.last_active_at),
        identities=[_identity_out(item) for item in users.identities_of(session, user)],
    )


@router.get("/users", response_model=UserListOut)
def list_users(
    user_status: UserStatus | None = Query(default=None, alias="status"),
    q: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _: AdminUser = Depends(user_read),
    session: Session = Depends(db_session),
) -> UserListOut:
    rows, total = users.list_users(session, status=user_status, query=q, limit=limit, offset=offset)
    return UserListOut(items=[_user_item(session, row) for row in rows], total=total)


@router.get("/users/{public_id}", response_model=UserDetailOut)
def get_user(
    public_id: str,
    _: AdminUser = Depends(user_read),
    session: Session = Depends(db_session),
) -> UserDetailOut:
    try:
        user = users.get_user(session, public_id)
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc
    return UserDetailOut(user=_user_item(session, user), stats=users.user_stats(session, user))


@router.post("/users/{public_id}/disable", response_model=UserItemOut)
def disable_user(
    public_id: str,
    request: Request,
    admin: AdminUser = Depends(user_manage),
    session: Session = Depends(db_session),
) -> UserItemOut:
    try:
        user = users.get_user(session, public_id)
        _consume_confirmation(
            session,
            admin,
            request,
            action="user.disable",
            resource_type="user",
            resource_public_id=public_id,
            payload={"user_id": public_id},
        )
        before = {"status": user.status.value}
        revoked = users.disable_user(session, user)
        audit_service.record(
            session,
            admin=admin,
            action="user.disable",
            resource_type="user",
            resource_public_id=public_id,
            subject_user_id=user.id,
            before=before,
            after={"status": user.status.value, "revoked_sessions": revoked},
            trace_id=_trace(request),
        )
        session.commit()
        return _user_item(session, user)
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        raise _error(exc) from exc


@router.post("/users/{public_id}/enable", response_model=UserItemOut)
def enable_user(
    public_id: str,
    request: Request,
    admin: AdminUser = Depends(user_manage),
    session: Session = Depends(db_session),
) -> UserItemOut:
    try:
        user = users.get_user(session, public_id)
        before = {"status": user.status.value}
        users.enable_user(session, user)
        audit_service.record(
            session,
            admin=admin,
            action="user.enable",
            resource_type="user",
            resource_public_id=public_id,
            subject_user_id=user.id,
            before=before,
            after={"status": user.status.value},
            trace_id=_trace(request),
        )
        session.commit()
        return _user_item(session, user)
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        raise _error(exc) from exc


# ------------------------------------------------------------------ 后台账号


def _admin_item(row: AdminUser) -> AdminItemOut:
    return AdminItemOut(
        id=row.public_id,
        username=row.username,
        display_name=row.display_name,
        role=row.role.value,
        status=row.status.value,
        must_change_password=row.must_change_password,
        last_login_at=_iso(row.last_login_at),
        created_at=_iso(row.created_at),
    )


@router.get("/admins", response_model=AdminListOut)
def list_admins(
    _: AdminUser = Depends(user_read), session: Session = Depends(db_session)
) -> AdminListOut:
    return AdminListOut(items=[_admin_item(row) for row in users.list_admins(session)])


@router.post("/admins", response_model=AdminItemOut, status_code=status.HTTP_201_CREATED)
def create_admin(
    payload: AdminCreateIn,
    request: Request,
    admin: AdminUser = Depends(user_manage),
    session: Session = Depends(db_session),
) -> AdminItemOut:
    try:
        _consume_confirmation(
            session,
            admin,
            request,
            action="admin.create",
            resource_type="admin_user",
            resource_public_id=None,
            payload={"username": payload.username, "role": payload.role.value},
        )
        created = users.create_admin(
            session,
            username=payload.username,
            display_name=payload.display_name,
            role=payload.role,
            password=payload.password,
        )
        audit_service.record(
            session,
            admin=admin,
            action="admin.create",
            resource_type="admin_user",
            resource_public_id=created.public_id,
            after={"username": created.username, "role": created.role.value},
            trace_id=_trace(request),
        )
        session.commit()
        return _admin_item(created)
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        raise _error(exc) from exc


@router.patch("/admins/{public_id}", response_model=AdminItemOut)
def update_admin(
    public_id: str,
    payload: AdminPatchIn,
    request: Request,
    admin: AdminUser = Depends(user_manage),
    session: Session = Depends(db_session),
) -> AdminItemOut:
    try:
        target = users.get_admin(session, public_id)
        _consume_confirmation(
            session,
            admin,
            request,
            action="admin.role_change",
            resource_type="admin_user",
            resource_public_id=public_id,
            payload={"role": payload.role.value},
        )
        previous = users.update_admin_role(session, actor=admin, target=target, role=payload.role)
        audit_service.record(
            session,
            admin=admin,
            action="admin.role_change",
            resource_type="admin_user",
            resource_public_id=public_id,
            before={"role": previous.value},
            after={"role": target.role.value},
            trace_id=_trace(request),
        )
        session.commit()
        return _admin_item(target)
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        raise _error(exc) from exc


@router.post("/admins/{public_id}/disable", response_model=AdminItemOut)
def disable_admin(
    public_id: str,
    request: Request,
    admin: AdminUser = Depends(user_manage),
    session: Session = Depends(db_session),
) -> AdminItemOut:
    try:
        target = users.get_admin(session, public_id)
        _consume_confirmation(
            session,
            admin,
            request,
            action="admin.disable",
            resource_type="admin_user",
            resource_public_id=public_id,
            payload={"admin_id": public_id},
        )
        before = {"status": target.status.value, "role": target.role.value}
        users.disable_admin(session, actor=admin, target=target)
        audit_service.record(
            session,
            admin=admin,
            action="admin.disable",
            resource_type="admin_user",
            resource_public_id=public_id,
            before=before,
            after={"status": target.status.value},
            trace_id=_trace(request),
        )
        session.commit()
        return _admin_item(target)
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        raise _error(exc) from exc


@router.post("/admins/{public_id}/enable", response_model=AdminItemOut)
def enable_admin(
    public_id: str,
    request: Request,
    admin: AdminUser = Depends(user_manage),
    session: Session = Depends(db_session),
) -> AdminItemOut:
    try:
        target = users.get_admin(session, public_id)
        users.enable_admin(session, target=target)
        audit_service.record(
            session,
            admin=admin,
            action="admin.enable",
            resource_type="admin_user",
            resource_public_id=public_id,
            after={"status": target.status.value},
            trace_id=_trace(request),
        )
        session.commit()
        return _admin_item(target)
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        raise _error(exc) from exc


# ------------------------------------------------------------------ 会话巡检（默认不可读正文）


def _conversation_item(session: Session, row: Conversation) -> ConversationItemOut:
    user = session.get(User, row.user_id)
    count = session.scalar(
        select(func.count()).select_from(Message).where(Message.conversation_id == row.id)
    )
    return ConversationItemOut(
        id=row.public_id,
        user_id=user.public_id if user is not None else "",
        status=row.status.value,
        message_count=int(count or 0),
        last_message_at=_iso(row.last_message_at),
        created_at=_iso(row.created_at),
    )


def _get_conversation(session: Session, public_id: str) -> Conversation:
    row = session.scalar(
        select(Conversation).where(
            Conversation.public_id == public_id, Conversation.deleted_at.is_(None)
        )
    )
    if row is None:
        raise NotFoundError("会话不存在")
    return row


@router.get("/conversations", response_model=ConversationListOut)
def list_conversations(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _: AdminUser = Depends(conversation_read),
    session: Session = Depends(db_session),
) -> ConversationListOut:
    total = session.scalar(
        select(func.count()).select_from(Conversation).where(Conversation.deleted_at.is_(None))
    )
    rows = session.scalars(
        select(Conversation)
        .where(Conversation.deleted_at.is_(None))
        .order_by(Conversation.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return ConversationListOut(
        items=[_conversation_item(session, row) for row in rows], total=int(total or 0)
    )


@router.get("/conversations/{public_id}", response_model=ConversationDetailOut)
def get_conversation(
    public_id: str,
    _: AdminUser = Depends(conversation_read),
    session: Session = Depends(db_session),
) -> ConversationDetailOut:
    try:
        row = _get_conversation(session, public_id)
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc
    risk_rows = session.execute(
        select(SafetyAssessment.risk_level, func.count())
        .where(SafetyAssessment.conversation_id == row.id)
        .group_by(SafetyAssessment.risk_level)
    ).all()
    return ConversationDetailOut(
        conversation=_conversation_item(session, row),
        safety_summary={str(level): int(count) for level, count in risk_rows},
    )


@router.get("/conversations/{public_id}/messages")
def get_conversation_messages(
    public_id: str,
    request: Request,
    admin: AdminUser = Depends(conversation_read),
    session: Session = Depends(db_session),
) -> None:
    """固定拒绝：管理员默认不能查看完整私密对话（V2.3 §17.18 / 阶段 11 验收）。"""
    try:
        row = _get_conversation(session, public_id)
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc
    audit_service.record(
        session,
        admin=admin,
        action="conversation.content_denied",
        resource_type="conversation",
        resource_public_id=public_id,
        subject_user_id=row.user_id,
        result=AuditResult.DENIED,
        reason_code="privacy_restricted",
        trace_id=_trace(request),
    )
    session.commit()
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={
            "code": "conversation_content_restricted",
            "message": "管理员默认不能查看完整私密对话；如需合规审查请走独立审批流程",
        },
    )


# ------------------------------------------------------------------ 二次确认


@router.post(
    "/confirmations", response_model=ConfirmationOut, status_code=status.HTTP_201_CREATED
)
def issue_confirmation(
    payload: ConfirmIn,
    admin: AdminUser = Depends(current_admin),
    session: Session = Depends(db_session),
) -> ConfirmationOut:
    if not requires_confirmation(payload.action):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "code": InvalidAdminOperation.code,
                "message": f"动作 {payload.action} 不需要二次确认",
            },
        )
    row = confirmations.issue(
        session,
        admin,
        action=payload.action,
        resource_type=payload.resource_type,
        resource_public_id=payload.resource_public_id,
        payload=payload.payload,
    )
    session.commit()
    return ConfirmationOut(token=row.public_id, expires_at=_iso(row.expires_at) or "")


# ------------------------------------------------------------------ 配置版本


def _version_out(row) -> ConfigVersionOut:
    return ConfigVersionOut(
        version=row.version,
        status=row.status.value,
        checksum=row.checksum,
        change_summary=row.change_summary,
        activated_at=_iso(row.activated_at),
        archived_at=_iso(row.archived_at),
        rollback_of_version=row.rollback_of_version,
        created_at=_iso(row.created_at),
    )


@router.get("/configs", response_model=ConfigListOut)
def list_configs(
    _: AdminUser = Depends(config_read), session: Session = Depends(db_session)
) -> ConfigListOut:
    entries = configs.catalog(session)
    return ConfigListOut(
        items=[
            ConfigCatalogItemOut(
                config_type=item["config_type"],
                config_key=item["config_key"],
                active_version=item["active_version"],
                activated_at=_iso(item["activated_at"]),
                version_count=item["version_count"],
                runtime=item["runtime"],
                drift=item["drift"],
            )
            for item in entries
        ]
    )


@router.get("/configs/{config_type}/{config_key}", response_model=ConfigDetailOut)
def get_config(
    config_type: ConfigType,
    config_key: str,
    _: AdminUser = Depends(config_read),
    session: Session = Depends(db_session),
) -> ConfigDetailOut:
    try:
        versions = configs.list_versions(session, config_type, config_key)
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc
    active = configs.active_version(session, config_type, config_key)
    runtime = configs.runtime_effective(config_type, config_key)
    drift = None
    if active is not None and runtime is not None:
        drift = configs.is_drifted(config_type, active.content_json, runtime)
    return ConfigDetailOut(
        config_type=config_type.value,
        config_key=config_key,
        active_version=active.version if active is not None else None,
        runtime=runtime,
        drift=drift,
        versions=[_version_out(row) for row in versions],
    )


@router.post(
    "/configs/{config_type}/{config_key}/versions",
    response_model=ConfigVersionOut,
    status_code=status.HTTP_201_CREATED,
)
def create_config_version(
    config_type: ConfigType,
    config_key: str,
    payload: ConfigVersionIn,
    request: Request,
    admin: AdminUser = Depends(config_write),
    session: Session = Depends(db_session),
) -> ConfigVersionOut:
    try:
        if config_type == ConfigType.SAFETY_RULES:
            _assert_safety_config(admin)
        row = configs.create_version(
            session,
            admin,
            config_type=config_type,
            config_key=config_key,
            version=payload.version,
            content=payload.content,
            change_summary=payload.change_summary,
        )
        audit_service.record(
            session,
            admin=admin,
            action="config.version.create",
            resource_type="config",
            resource_public_id=f"{config_type.value}:{config_key}@{row.version}",
            after={"checksum": row.checksum, "status": row.status.value},
            trace_id=_trace(request),
        )
        session.commit()
        return _version_out(row)
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        raise _error(exc) from exc


@router.post(
    "/configs/{config_type}/{config_key}/versions/{version}/activate",
    response_model=ConfigVersionOut,
)
def activate_config_version(
    config_type: ConfigType,
    config_key: str,
    version: str,
    request: Request,
    admin: AdminUser = Depends(config_write),
    session: Session = Depends(db_session),
) -> ConfigVersionOut:
    try:
        if config_type == ConfigType.SAFETY_RULES:
            _assert_safety_config(admin)
        _consume_confirmation(
            session,
            admin,
            request,
            action="config.activate",
            resource_type="config",
            resource_public_id=f"{config_type.value}:{config_key}",
            payload={"version": version},
        )
        target, previous = configs.activate(
            session, config_type=config_type, config_key=config_key, version=version
        )
        audit_service.record(
            session,
            admin=admin,
            action="config.activate",
            resource_type="config",
            resource_public_id=f"{config_type.value}:{config_key}",
            before={"version": previous.version} if previous is not None else None,
            after={"version": target.version, "checksum": target.checksum},
            trace_id=_trace(request),
        )
        session.commit()
        return _version_out(target)
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        raise _error(exc) from exc


@router.post("/configs/{config_type}/{config_key}/rollback", response_model=ConfigVersionOut)
def rollback_config(
    config_type: ConfigType,
    config_key: str,
    request: Request,
    payload: RollbackIn | None = None,
    admin: AdminUser = Depends(config_write),
    session: Session = Depends(db_session),
) -> ConfigVersionOut:
    try:
        if config_type == ConfigType.SAFETY_RULES:
            _assert_safety_config(admin)
        target_version = payload.target_version if payload is not None else None
        _consume_confirmation(
            session,
            admin,
            request,
            action="config.rollback",
            resource_type="config",
            resource_public_id=f"{config_type.value}:{config_key}",
            payload={"target_version": target_version},
        )
        target, previous = configs.rollback(
            session,
            config_type=config_type,
            config_key=config_key,
            target_version=target_version,
        )
        audit_service.record(
            session,
            admin=admin,
            action="config.rollback",
            resource_type="config",
            resource_public_id=f"{config_type.value}:{config_key}",
            before={"version": previous.version} if previous is not None else None,
            after={"version": target.version, "rollback_of_version": target.rollback_of_version},
            trace_id=_trace(request),
        )
        session.commit()
        return _version_out(target)
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        raise _error(exc) from exc


# ------------------------------------------------------------------ 审计查询


@router.get("/audit-logs", response_model=AuditLogListOut)
def list_audit_logs(
    action: str | None = Query(default=None, max_length=100),
    resource_type: str | None = Query(default=None, max_length=64),
    result: AuditResult | None = Query(default=None),
    actor: str | None = Query(default=None, max_length=36),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _: AdminUser = Depends(audit_read),
    session: Session = Depends(db_session),
) -> AuditLogListOut:
    rows, total = audit_service.list_logs(
        session,
        action=action,
        resource_type=resource_type,
        result=result,
        actor_public_id=actor,
        limit=limit,
        offset=offset,
    )
    return AuditLogListOut(
        items=[
            AuditLogOut(
                id=row.public_id,
                actor_type=row.actor_type.value,
                actor=row.actor_public_id,
                action=row.action,
                resource_type=row.resource_type,
                resource_id=row.resource_public_id,
                result=row.result.value,
                reason_code=row.reason_code,
                before=row.before_snapshot,
                after=row.after_snapshot,
                trace_id=row.trace_id,
                created_at=_iso(row.created_at),
            )
            for row in rows
        ],
        total=total,
    )


# ------------------------------------------------------------------ 任务与监控


@router.get("/tasks", response_model=TaskListOut)
def list_tasks(
    source: TaskSource | None = Query(default=None),
    task_status: str | None = Query(default=None, alias="status", max_length=24),
    limit: int = Query(default=50, ge=1, le=200),
    _: AdminUser = Depends(dashboard_read),
    session: Session = Depends(db_session),
) -> TaskListOut:
    items = monitoring.list_tasks(session, source=source, status=task_status, limit=limit)
    return TaskListOut(items=[TaskOut(**item) for item in items])


@router.get("/tasks/summary")
def task_summary(
    _: AdminUser = Depends(dashboard_read), session: Session = Depends(db_session)
) -> dict:
    return monitoring.task_summary(session)


@router.get("/monitoring/overview")
def monitoring_overview(
    _: AdminUser = Depends(dashboard_read), session: Session = Depends(db_session)
) -> dict:
    return monitoring.overview(session)

"""用户与后台账号治理（阶段 11 任务 1）。

边界：
  - 后台只能看到登录标识的脱敏形式与业务状态，不返回凭据；
  - 停用用户会立即撤销其全部前台会话与刷新令牌；
  - 后台账号治理有自锁/最后一名超级管理员保护，避免误操作把系统锁死。
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from mindcare.modules.admin.domain.policy import InvalidAdminOperation
from mindcare.modules.consent.infrastructure.models import ConsentRecord
from mindcare.modules.conversation.infrastructure.models import Conversation
from mindcare.modules.identity.domain.enums import AdminRole, AdminStatus, UserStatus
from mindcare.modules.identity.domain.password import (
    check_admin_password_strength,
    hash_password,
)
from mindcare.modules.identity.infrastructure.models import (
    AdminRefreshToken,
    AdminUser,
    User,
    UserIdentity,
)
from mindcare.modules.identity.infrastructure.repository import NotFoundError
from mindcare.modules.memory.infrastructure.models import Memory


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# ------------------------------------------------------------------ 前台用户


def list_users(
    session: Session,
    *,
    status: UserStatus | None = None,
    query: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[User], int]:
    conditions = []
    if status is not None:
        conditions.append(User.status == status)
    if query:
        pattern = f"%{query.strip()}%"
        identity_ids = select(UserIdentity.user_id).where(UserIdentity.identifier.like(pattern))
        conditions.append(or_(User.nickname.like(pattern), User.id.in_(identity_ids)))
    total = session.scalar(select(func.count()).select_from(User).where(*conditions)) or 0
    rows = session.scalars(
        select(User).where(*conditions).order_by(User.id.desc()).limit(limit).offset(offset)
    ).all()
    return list(rows), int(total)


def get_user(session: Session, public_id: str) -> User:
    user = session.scalar(select(User).where(User.public_id == public_id))
    if user is None:
        raise NotFoundError("用户不存在")
    return user


def identities_of(session: Session, user: User) -> list[UserIdentity]:
    return list(
        session.scalars(
            select(UserIdentity).where(UserIdentity.user_id == user.id).order_by(UserIdentity.id)
        ).all()
    )


def user_stats(session: Session, user: User) -> dict:
    conversations = session.scalar(
        select(func.count())
        .select_from(Conversation)
        .where(Conversation.user_id == user.id, Conversation.deleted_at.is_(None))
    )
    memories = session.scalar(
        select(func.count()).select_from(Memory).where(Memory.user_id == user.id)
    )
    consents = session.scalar(
        select(func.count()).select_from(ConsentRecord).where(ConsentRecord.user_id == user.id)
    )
    return {
        "conversations": int(conversations or 0),
        "memories": int(memories or 0),
        "consent_records": int(consents or 0),
    }


def disable_user(session: Session, user: User) -> int:
    """停用用户并撤销其全部会话；返回被撤销的会话数。"""
    if user.status != UserStatus.ACTIVE:
        raise InvalidAdminOperation("仅启用状态的用户可停用")
    from mindcare.modules.identity.application.auth_service import UserAuthService

    user.status = UserStatus.SUSPENDED
    revoked = UserAuthService(session).logout_all(user)
    session.flush()
    return revoked


def enable_user(session: Session, user: User) -> None:
    if user.status != UserStatus.SUSPENDED:
        raise InvalidAdminOperation("仅已停用的用户可恢复")
    user.status = UserStatus.ACTIVE
    session.flush()


# ------------------------------------------------------------------ 后台账号


def list_admins(session: Session) -> list[AdminUser]:
    return list(session.scalars(select(AdminUser).order_by(AdminUser.id)).all())


def get_admin(session: Session, public_id: str) -> AdminUser:
    admin = session.scalar(select(AdminUser).where(AdminUser.public_id == public_id))
    if admin is None:
        raise NotFoundError("后台账号不存在")
    return admin


def _active_super_admins(session: Session, *, exclude_id: int | None = None) -> int:
    conditions = [
        AdminUser.role == AdminRole.SUPER_ADMIN,
        AdminUser.status == AdminStatus.ACTIVE,
    ]
    if exclude_id is not None:
        conditions.append(AdminUser.id != exclude_id)
    return int(session.scalar(select(func.count()).select_from(AdminUser).where(*conditions)) or 0)


def create_admin(
    session: Session,
    *,
    username: str,
    display_name: str,
    role: AdminRole,
    password: str,
) -> AdminUser:
    problems = check_admin_password_strength(password)
    if problems:
        raise InvalidAdminOperation("初始密码不满足要求：" + "；".join(problems))
    exists = session.scalar(select(AdminUser.id).where(AdminUser.username == username))
    if exists is not None:
        raise InvalidAdminOperation("登录名已存在")
    admin = AdminUser(
        username=username,
        display_name=display_name,
        password_hash=hash_password(password),
        role=role,
        status=AdminStatus.ACTIVE,
        must_change_password=True,
    )
    session.add(admin)
    session.flush()
    return admin


def update_admin_role(
    session: Session, *, actor: AdminUser, target: AdminUser, role: AdminRole
) -> AdminRole:
    if target.id == actor.id:
        raise InvalidAdminOperation("不能修改自己的角色")
    previous = target.role
    if (
        previous == AdminRole.SUPER_ADMIN
        and role != AdminRole.SUPER_ADMIN
        and target.status == AdminStatus.ACTIVE
        and _active_super_admins(session, exclude_id=target.id) == 0
    ):
        raise InvalidAdminOperation("至少保留一名启用中的超级管理员")
    target.role = role
    session.flush()
    return previous


def disable_admin(session: Session, *, actor: AdminUser, target: AdminUser) -> None:
    if target.id == actor.id:
        raise InvalidAdminOperation("不能停用自己的账号")
    if target.status != AdminStatus.ACTIVE:
        raise InvalidAdminOperation("该账号已停用")
    if target.role == AdminRole.SUPER_ADMIN and _active_super_admins(session, exclude_id=target.id) == 0:
        raise InvalidAdminOperation("至少保留一名启用中的超级管理员")
    target.status = AdminStatus.DISABLED
    now = utcnow()
    tokens = session.scalars(
        select(AdminRefreshToken).where(
            AdminRefreshToken.admin_user_id == target.id,
            AdminRefreshToken.revoked_at.is_(None),
        )
    ).all()
    for token in tokens:
        token.revoked_at = now
        token.revoked_reason = "admin_disabled"
    session.flush()


def enable_admin(session: Session, *, target: AdminUser) -> None:
    if target.status != AdminStatus.DISABLED:
        raise InvalidAdminOperation("该账号未被停用")
    target.status = AdminStatus.ACTIVE
    session.flush()

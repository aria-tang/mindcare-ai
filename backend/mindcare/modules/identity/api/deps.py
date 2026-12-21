"""FastAPI 鉴权依赖。"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from mindcare.core.security import Audience, Principal, TokenError, decode_access_token
from mindcare.infrastructure.db.session import get_session
from mindcare.modules.identity.domain.enums import AdminStatus, SessionStatus, UserStatus
from mindcare.modules.identity.domain.rbac import Permission, has_permission
from mindcare.modules.identity.infrastructure.models import AdminUser, AuthSession, User

bearer = HTTPBearer(auto_error=False, description="Bearer <access_token>")


def db_session() -> Iterator[Session]:
    yield from get_session()


def _unauthorized(message: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail={"code": "unauthorized", "message": message},
        headers={"WWW-Authenticate": "Bearer"},
    )


def _extract_principal(
    credentials: HTTPAuthorizationCredentials | None, audience: Audience
) -> Principal:
    if credentials is None or not credentials.credentials:
        raise _unauthorized("缺少访问令牌")
    try:
        return decode_access_token(credentials.credentials, audience)
    except TokenError as exc:
        raise _unauthorized(f"访问令牌无效：{exc}") from exc


def current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    session: Session = Depends(db_session),
) -> User:
    """当前前台用户；同时校验会话（sid）仍有效，使撤销/全部下线立即生效。"""
    principal = _extract_principal(credentials, Audience.USER)
    if not principal.session_id:
        raise _unauthorized("访问令牌缺少会话标识")
    auth_session = session.scalar(
        select(AuthSession).where(AuthSession.public_id == principal.session_id)
    )
    now = datetime.now(UTC).replace(tzinfo=None)
    if (
        auth_session is None
        or auth_session.status != SessionStatus.ACTIVE
        or auth_session.expires_at <= now
    ):
        raise _unauthorized("会话已失效，请重新登录")

    user = session.scalar(select(User).where(User.public_id == principal.subject))
    if user is None or user.status != UserStatus.ACTIVE:
        raise _unauthorized("用户不存在或状态不可用")
    if auth_session.user_id != user.id:
        raise _unauthorized("会话与用户不匹配")
    return user


def current_session(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    session: Session = Depends(db_session),
) -> AuthSession:
    """当前请求所属会话（用于会话列表/撤销时标记"当前会话"）。"""
    principal = _extract_principal(credentials, Audience.USER)
    auth_session = session.scalar(
        select(AuthSession).where(AuthSession.public_id == principal.session_id)
    )
    if auth_session is None:
        raise _unauthorized("会话已失效，请重新登录")
    return auth_session


def current_admin(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    session: Session = Depends(db_session),
) -> AdminUser:
    principal = _extract_principal(credentials, Audience.ADMIN)
    admin = session.scalar(select(AdminUser).where(AdminUser.public_id == principal.subject))
    if admin is None or admin.status != AdminStatus.ACTIVE:
        raise _unauthorized("管理员不存在或已停用")
    return admin


def require_permission(permission: Permission):
    """权限点守卫：角色不具备该权限时返回 403。"""

    def _guard(admin: AdminUser = Depends(current_admin)) -> AdminUser:
        if not has_permission(admin.role, permission):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"code": "forbidden", "message": f"缺少权限 {permission.value}"},
            )
        return admin

    return _guard

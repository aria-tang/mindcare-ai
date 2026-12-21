"""身份模块 HTTP 接口。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from mindcare.modules.identity.api.deps import (
    current_admin,
    current_session,
    current_user,
    db_session,
)
from mindcare.modules.identity.application.auth_service import (
    AccountDisabled,
    AccountLocked,
    AdminAuthService,
    AuthError,
    InvalidCredentials,
    InvalidRefreshToken,
    SessionRevoked,
    TokenPair,
    TokenReuseDetected,
    UserAuthService,
)
from mindcare.modules.identity.domain.enums import IdentityType
from mindcare.modules.identity.domain.rbac import permissions_for
from mindcare.modules.identity.infrastructure.models import AdminUser, AuthSession, User

user_router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
admin_router = APIRouter(prefix="/api/v1/admin/auth", tags=["admin-auth"])
me_router = APIRouter(prefix="/api/v1", tags=["me"])


class TokenOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class UserOut(BaseModel):
    public_id: str
    nickname: str | None
    status: str


class LoginIn(BaseModel):
    identifier: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=128)


class RegisterIn(LoginIn):
    identity_type: IdentityType = IdentityType.PHONE
    nickname: str | None = Field(default=None, max_length=64)


class RefreshIn(BaseModel):
    refresh_token: str = Field(min_length=10, max_length=256)


class AdminLoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class AdminOut(BaseModel):
    public_id: str
    username: str
    role: str
    must_change_password: bool
    permissions: list[str]


class SessionOut(BaseModel):
    public_id: str
    status: str
    device_name: str | None
    created_at: str
    last_seen_at: str | None
    expires_at: str
    current: bool = False


def _device_name(request: Request) -> str | None:
    raw = request.headers.get("x-device-name")
    if not raw:
        return None
    return raw.strip()[:160] or None


def _iso(value) -> str | None:
    return None if value is None else value.isoformat(timespec="seconds") + "Z"


def _session_out(item: AuthSession, current_public_id: str | None = None) -> SessionOut:
    return SessionOut(
        public_id=item.public_id,
        status=item.status.value,
        device_name=item.device_name,
        created_at=_iso(item.created_at) or "",
        last_seen_at=_iso(item.last_seen_at),
        expires_at=_iso(item.expires_at) or "",
        current=item.public_id == current_public_id,
    )


def _pair(pair: TokenPair) -> TokenOut:
    return TokenOut(access_token=pair.access_token, refresh_token=pair.refresh_token)


def _auth_error(exc: Exception) -> HTTPException:
    if isinstance(exc, (InvalidCredentials, InvalidRefreshToken)):
        return HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "invalid_credentials", "message": str(exc)},
        )
    if isinstance(exc, (AccountLocked, AccountDisabled)):
        return HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "account_unavailable", "message": str(exc)},
        )
    if isinstance(exc, TokenReuseDetected):
        return HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "token_reuse", "message": str(exc)},
        )
    if isinstance(exc, SessionRevoked):
        return HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "session_revoked", "message": str(exc)},
        )
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail={"code": "auth_error", "message": str(exc)},
    )


@user_router.post("/register", response_model=TokenOut, status_code=status.HTTP_201_CREATED)
def register(
    payload: RegisterIn, request: Request, session: Session = Depends(db_session)
) -> TokenOut:
    if len(payload.password) < 8:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "weak_password", "message": "密码至少 8 位"},
        )
    service = UserAuthService(session)
    try:
        _, pair = service.register(
            payload.identifier,
            payload.password,
            identity_type=payload.identity_type,
            nickname=payload.nickname,
            device_name=_device_name(request),
        )
    except AuthError as exc:
        session.rollback()
        raise _auth_error(exc) from exc
    session.commit()
    return _pair(pair)


@user_router.post("/login", response_model=TokenOut)
def login(payload: LoginIn, request: Request, session: Session = Depends(db_session)) -> TokenOut:
    try:
        _, pair = UserAuthService(session).login(
            payload.identifier, payload.password, device_name=_device_name(request)
        )
    except AuthError as exc:
        session.commit()  # 保留失败计数
        raise _auth_error(exc) from exc
    session.commit()
    return _pair(pair)


@user_router.post("/refresh", response_model=TokenOut)
def refresh(payload: RefreshIn, session: Session = Depends(db_session)) -> TokenOut:
    try:
        pair = UserAuthService(session).refresh(payload.refresh_token)
    except AuthError as exc:
        session.commit()
        raise _auth_error(exc) from exc
    session.commit()
    return _pair(pair)


@user_router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(payload: RefreshIn, session: Session = Depends(db_session)) -> None:
    UserAuthService(session).logout(payload.refresh_token)
    session.commit()


@user_router.get("/sessions", response_model=list[SessionOut])
def list_sessions(
    user: User = Depends(current_user),
    current: AuthSession = Depends(current_session),
    session: Session = Depends(db_session),
) -> list[SessionOut]:
    service = UserAuthService(session)
    return [_session_out(item, current.public_id) for item in service.list_sessions(user)]


@user_router.delete("/sessions/{public_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_session(
    public_id: str, user: User = Depends(current_user), session: Session = Depends(db_session)
) -> None:
    if not UserAuthService(session).revoke_session(user, public_id):
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "not_found", "message": "会话不存在或不属于当前用户"},
        )
    session.commit()


@user_router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT)
def logout_all(user: User = Depends(current_user), session: Session = Depends(db_session)) -> None:
    UserAuthService(session).logout_all(user)
    session.commit()


@me_router.get("/me", response_model=UserOut)
def me(user: User = Depends(current_user)) -> UserOut:
    return UserOut(public_id=user.public_id, nickname=user.nickname, status=user.status.value)


@admin_router.post("/login", response_model=TokenOut)
def admin_login(payload: AdminLoginIn, session: Session = Depends(db_session)) -> TokenOut:
    try:
        _, pair = AdminAuthService(session).login(payload.username, payload.password)
    except AuthError as exc:
        session.commit()
        raise _auth_error(exc) from exc
    session.commit()
    return _pair(pair)


@admin_router.post("/refresh", response_model=TokenOut)
def admin_refresh(payload: RefreshIn, session: Session = Depends(db_session)) -> TokenOut:
    try:
        pair = AdminAuthService(session).refresh(payload.refresh_token)
    except AuthError as exc:
        session.commit()
        raise _auth_error(exc) from exc
    session.commit()
    return _pair(pair)


@admin_router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def admin_logout(payload: RefreshIn, session: Session = Depends(db_session)) -> None:
    AdminAuthService(session).logout(payload.refresh_token)
    session.commit()


@admin_router.get("/me", response_model=AdminOut)
def admin_me(admin: AdminUser = Depends(current_admin)) -> AdminOut:
    return AdminOut(
        public_id=admin.public_id,
        username=admin.username,
        role=admin.role.value,
        must_change_password=admin.must_change_password,
        permissions=sorted(p.value for p in permissions_for(admin.role)),
    )


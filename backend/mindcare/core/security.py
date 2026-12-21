"""JWT 与令牌工具（Step 5 IAM）。

设计要点（总文档 §3.4 / §9）：
  - 前台 user 与后台 admin 使用不同 audience 的令牌，互不通用
  - refresh token 只存 SHA-256 哈希；轮换 + 复用检测
  - 密钥仅来自环境变量
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

import jwt

from mindcare.core.config import get_settings


class Audience(StrEnum):
    USER = "mindcare-user"
    ADMIN = "mindcare-admin"


class TokenError(Exception):
    """令牌无效 / 过期 / audience 不匹配。"""


@dataclass(frozen=True)
class Principal:
    subject: str  # users.public_id 或 admin_users.public_id
    audience: Audience
    jwt_id: str
    role: str | None = None
    session_id: str | None = None  # auth_sessions.public_id（仅前台用户令牌）
    extra: dict[str, Any] | None = None


def _settings():
    return get_settings()


def _encode(subject: str, audience: Audience, ttl: timedelta, **claims: Any) -> str:
    settings = _settings()
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": subject,
        "aud": audience.value,
        "iss": settings.jwt_issuer,
        "iat": int(now.timestamp()),
        "exp": int((now + ttl).timestamp()),
        "jti": secrets.token_urlsafe(12),
        **claims,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def create_access_token(
    subject: str,
    audience: Audience,
    *,
    role: str | None = None,
    session_id: str | None = None,
    ttl_minutes: int | None = None,
) -> str:
    settings = _settings()
    if ttl_minutes is None:
        ttl_minutes = (
            settings.admin_access_token_ttl_minutes
            if audience is Audience.ADMIN
            else settings.access_token_ttl_minutes
        )
    claims: dict[str, Any] = {"typ": "access"}
    if role:
        claims["role"] = role
    if session_id:
        claims["sid"] = session_id
    return _encode(subject, audience, timedelta(minutes=ttl_minutes), **claims)


def decode_access_token(token: str, expected: Audience) -> Principal:
    settings = _settings()
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            audience=expected.value,
            issuer=settings.jwt_issuer,
            options={"require": ["exp", "iat", "sub", "aud", "iss"]},
        )
    except jwt.PyJWTError as exc:  # 过期 / 签名错误 / audience 不符
        raise TokenError(str(exc)) from exc
    if payload.get("typ") != "access":
        raise TokenError("令牌类型错误")
    return Principal(
        subject=payload["sub"],
        audience=expected,
        jwt_id=payload.get("jti", ""),
        role=payload.get("role"),
        session_id=payload.get("sid"),
    )


def new_refresh_token() -> str:
    """生成高熵刷新令牌（仅返回一次给客户端，服务端只存哈希）。"""
    return secrets.token_urlsafe(48)


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def refresh_expiry(audience: Audience) -> datetime:
    settings = _settings()
    now = datetime.now(UTC)
    if audience is Audience.ADMIN:
        return now + timedelta(hours=settings.admin_refresh_token_ttl_hours)
    return now + timedelta(days=settings.refresh_token_ttl_days)

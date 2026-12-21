"""JWT 单元测试（Step 5）。"""

from __future__ import annotations

import pytest

from mindcare.core.security import (
    Audience,
    TokenError,
    create_access_token,
    decode_access_token,
    hash_token,
    new_refresh_token,
)


def test_access_token_roundtrip() -> None:
    token = create_access_token("user-1", Audience.USER)
    principal = decode_access_token(token, Audience.USER)
    assert principal.subject == "user-1"
    assert principal.audience is Audience.USER


def test_audience_isolation() -> None:
    admin_token = create_access_token("admin-1", Audience.ADMIN, role="ops")
    with pytest.raises(TokenError):
        decode_access_token(admin_token, Audience.USER)

    user_token = create_access_token("user-1", Audience.USER)
    with pytest.raises(TokenError):
        decode_access_token(user_token, Audience.ADMIN)


def test_tampered_token_rejected() -> None:
    token = create_access_token("user-1", Audience.USER)
    tampered = token[:-3] + ("aaa" if not token.endswith("aaa") else "bbb")
    with pytest.raises(TokenError):
        decode_access_token(tampered, Audience.USER)


def test_expired_token_rejected() -> None:
    token = create_access_token("user-1", Audience.USER, ttl_minutes=-1)
    with pytest.raises(TokenError):
        decode_access_token(token, Audience.USER)


def test_refresh_token_entropy_and_hash() -> None:
    raw = new_refresh_token()
    assert len(raw) >= 60
    assert hash_token(raw) == hash_token(raw)
    assert hash_token(raw) != hash_token(new_refresh_token())
    assert len(hash_token(raw)) == 64

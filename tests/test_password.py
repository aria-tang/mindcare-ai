"""密码哈希与后台密码策略测试（DB-02）。"""

from __future__ import annotations

from mindcare.modules.identity.domain.password import (
    check_admin_password_strength,
    hash_password,
    is_admin_password_acceptable,
    verify_password,
)


def test_hash_and_verify_roundtrip() -> None:
    stored = hash_password("Str0ng!Passw0rd")
    assert stored.startswith("scrypt$")
    assert verify_password("Str0ng!Passw0rd", stored)
    assert not verify_password("wrong-password", stored)


def test_hash_uses_unique_salt() -> None:
    first = hash_password("same-password")
    second = hash_password("same-password")
    assert first != second
    assert verify_password("same-password", first)
    assert verify_password("same-password", second)


def test_verify_rejects_malformed_hash() -> None:
    assert not verify_password("x", "not-a-valid-hash")
    assert not verify_password("x", "")


def test_admin_password_policy() -> None:
    assert is_admin_password_acceptable("Adm1n!Secur3")
    assert "长度至少 10 位" in check_admin_password_strength("Ab1!x")
    assert "需包含大写/小写/数字/符号中的至少 3 类" in check_admin_password_strength(
        "alllowercase1"
    )
    assert "命中常见弱密码" in check_admin_password_strength("admin123456")

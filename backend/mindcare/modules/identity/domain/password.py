"""密码哈希与后台密码策略。

使用标准库 hashlib.scrypt（内存困难型 KDF），避免额外依赖且可离线运行。
存储格式：scrypt$<n>$<r>$<p>$<base64(salt)>$<base64(dk)>
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re

_ALGO = "scrypt"
_DEFAULT_N = 2**14
_DEFAULT_R = 8
_DEFAULT_P = 1
_DKLEN = 32
_SALT_LEN = 16
_MAXMEM = 64 * 1024 * 1024


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def hash_password(
    password: str, *, n: int = _DEFAULT_N, r: int = _DEFAULT_R, p: int = _DEFAULT_P
) -> str:
    if not password:
        raise ValueError("密码不能为空")
    salt = os.urandom(_SALT_LEN)
    dk = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=_DKLEN, maxmem=_MAXMEM
    )
    return f"{_ALGO}${n}${r}${p}${_b64(salt)}${_b64(dk)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n_s, r_s, p_s, salt_s, dk_s = stored.split("$")
        if algo != _ALGO:
            return False
        salt = base64.b64decode(salt_s)
        expected = base64.b64decode(dk_s)
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n_s),
            r=int(r_s),
            p=int(p_s),
            dklen=len(expected),
            maxmem=_MAXMEM,
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


# ---------------- 后台密码策略（总文档 FR-L01：≥10 位、至少 3 类字符） ----------------

_COMMON_WEAK = {
    "admin123456",
    "password123",
    "1234567890",
    "qwerty12345",
    "mindcare123",
}


def check_admin_password_strength(password: str) -> list[str]:
    """返回不满足项列表，空列表表示通过。"""
    problems: list[str] = []
    if len(password) < 10:
        problems.append("长度至少 10 位")
    classes = sum(
        bool(re.search(pattern, password))
        for pattern in (r"[a-z]", r"[A-Z]", r"\d", r"[^A-Za-z0-9]")
    )
    if classes < 3:
        problems.append("需包含大写/小写/数字/符号中的至少 3 类")
    if password.lower() in _COMMON_WEAK:
        problems.append("命中常见弱密码")
    if password.strip() != password:
        problems.append("不允许首尾空白")
    return problems


def is_admin_password_acceptable(password: str) -> bool:
    return not check_admin_password_strength(password)

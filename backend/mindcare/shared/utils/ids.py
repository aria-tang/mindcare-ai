"""公共 ID 生成（UUIDv4）。

ADR-005：对外公共 ID 统一 UUIDv4（CHAR(36)），不暴露自增主键。
"""

from __future__ import annotations

from uuid import uuid4


def new_uuid() -> str:
    """生成 36 字符 UUIDv4 字符串（小写、带连字符）。"""
    return str(uuid4())

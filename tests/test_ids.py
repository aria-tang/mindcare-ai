"""公共 ID 测试（ADR-005：UUIDv4 / CHAR(36)，不暴露自增 ID）。"""

from __future__ import annotations

from uuid import UUID

from mindcare.shared.utils.ids import new_uuid


def test_uuid_format() -> None:
    value = new_uuid()
    assert len(value) == 36
    parsed = UUID(value)
    assert parsed.version == 4
    assert str(parsed) == value


def test_uuid_unique() -> None:
    values = [new_uuid() for _ in range(1000)]
    assert len(set(values)) == len(values)

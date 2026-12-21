"""阶段 6（Step 8）：Conversation Memory 单元 + 集成测试。

覆盖验收项：
  - 模型推测/敏感信息不会未经确认成为正式记忆；
  - 关闭记忆后不再写入也不再检索；
  - 用户可查看、纠正、删除记忆，版本与来源可追溯；
  - 删除后检索立即不可见，派生索引清理进入 Outbox；
  - 记忆严格按 user_id 隔离。
"""

from __future__ import annotations

import pytest
from apps.api.main import app
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, text

from mindcare.ai.infrastructure.models import ModelCallLog
from mindcare.infrastructure.db.session import SessionLocal, engine
from mindcare.modules.identity.infrastructure.models import User, UserIdentity
from mindcare.modules.memory.application import service as memory_service
from mindcare.modules.memory.domain import policy
from mindcare.modules.memory.domain.enums import MemorySensitivity, MemoryType
from mindcare.modules.memory.infrastructure.models import (
    Memory,
    MemoryAccessLog,
    MemoryEvent,
    MemorySummary,
    MemoryVersion,
)
from mindcare.modules.platform.outbox import OutboxEvent
from mindcare.modules.safety.infrastructure.models import SafetyAssessment
from mindcare.shared.utils.ids import new_uuid


def _infra_ready() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001
        return False


pytestmark = pytest.mark.skipif(not _infra_ready(), reason="MySQL 未就绪，跳过 Memory 测试")

client = TestClient(app)


def _data(resp):
    body = resp.json()
    assert "meta" in body, body
    return body.get("data")


# ------------------------------------------------------------------ 领域规则


def test_detect_sensitivity_levels() -> None:
    normal = policy.detect_sensitivity("我更喜欢用清单安排一天")
    assert normal.level == MemorySensitivity.NORMAL
    assert normal.reason_codes == ()

    health = policy.detect_sensitivity("我习惯每天服药")
    assert health.level == MemorySensitivity.SENSITIVE
    assert "sensitivity.health" in health.reason_codes

    contact = policy.detect_sensitivity("我的手机号13800138000")
    assert contact.level == MemorySensitivity.SENSITIVE
    assert "sensitivity.contact" in contact.reason_codes

    restricted = policy.detect_sensitivity("我习惯用自残缓解压力")
    assert restricted.level == MemorySensitivity.RESTRICTED


def test_extract_candidates_from_user_statements() -> None:
    candidates = policy.extract_candidates("我更喜欢用清单安排一天。我打算明年学习吉他。")
    contents = [(item.memory_type, item.content) for item in candidates]
    assert (MemoryType.PREFERENCE, "用户喜欢用清单安排一天") in contents
    assert (MemoryType.GOAL, "用户目标：明年学习吉他") in contents

    assert policy.extract_candidates("今天上班有点累，想找人聊聊") == []
    assert policy.extract_candidates("帮我把这句话翻译成英文") == []


def test_correction_marker_and_conflict_similarity() -> None:
    assert policy.has_correction_marker("其实我习惯每天早上七点半跑步")
    assert not policy.has_correction_marker("我习惯每天早上七点跑步")
    assert (
        policy.similarity("用户习惯每天早上七点跑步", "用户习惯每天早上七点半跑步")
        >= policy.CONFLICT_SIMILARITY_THRESHOLD
    )
    assert policy.similarity("用户喜欢跑步", "用户目标：学习吉他") < (
        policy.CONFLICT_SIMILARITY_THRESHOLD
    )


# ------------------------------------------------------------------ 集成夹具


def _register(identifier: str) -> dict[str, str]:
    resp = client.post(
        "/api/v1/auth/register",
        json={"identifier": identifier, "password": "Str0ng!Passw0rd"},
    )
    assert resp.status_code == 201, resp.text
    tokens = _data(resp)
    return {"Authorization": f"Bearer {tokens['access_token']}"}


@pytest.fixture
def accounts():
    created: list[str] = []
    yield created
    with SessionLocal() as session:
        for identifier in created:
            identity = session.scalar(
                select(UserIdentity).where(UserIdentity.identifier == identifier)
            )
            if identity is None:
                continue
            user = session.get(User, identity.user_id)
            if user is None:
                continue
            memory_ids = list(
                session.scalars(select(Memory.public_id).where(Memory.user_id == user.id)).all()
            )
            if memory_ids:
                session.execute(
                    delete(OutboxEvent).where(OutboxEvent.aggregate_id.in_(memory_ids))
                )
            session.execute(delete(SafetyAssessment).where(SafetyAssessment.user_id == user.id))
            session.execute(delete(ModelCallLog).where(ModelCallLog.user_id == user.id))
            session.delete(user)
        session.commit()


def _new_account(accounts: list[str]) -> tuple[dict[str, str], str]:
    identifier = f"139{new_uuid()[-12:].replace('-', '')[:8]}"
    accounts.append(identifier)
    return _register(identifier), identifier


def _grant(headers: dict[str, str], consent_type: str, action: str = "grant") -> None:
    resp = client.post(
        "/api/v1/consents",
        headers=headers,
        json={"consent_type": consent_type, "action": action},
    )
    assert resp.status_code == 201, resp.text


def _enable_memory(headers: dict[str, str]) -> None:
    resp = client.patch(
        "/api/v1/memory/settings",
        headers=headers,
        json={"extraction_enabled": True, "retrieval_enabled": True},
    )
    assert resp.status_code == 200, resp.text


def _user_id(identifier: str) -> int:
    with SessionLocal() as session:
        identity = session.scalar(
            select(UserIdentity).where(UserIdentity.identifier == identifier)
        )
        assert identity is not None
        return identity.user_id


def _create_conversation(headers: dict[str, str]) -> dict:
    resp = client.post(
        "/api/v1/conversations",
        headers={**headers, "Idempotency-Key": str(new_uuid())},
        json={"title": "Memory 测试会话"},
    )
    assert resp.status_code == 201, resp.text
    return _data(resp)


def _send(headers: dict[str, str], conversation: dict, content: str) -> dict:
    resp = client.post(
        f"/api/v1/conversations/{conversation['public_id']}/messages",
        headers={**headers, "Idempotency-Key": str(new_uuid())},
        json={"content": content, "response_mode": "sync"},
    )
    assert resp.status_code == 200, resp.text
    return _data(resp)


def _active(headers: dict[str, str]) -> list[dict]:
    resp = client.get("/api/v1/memories", headers=headers)
    assert resp.status_code == 200, resp.text
    return _data(resp)


def _pending(headers: dict[str, str]) -> list[dict]:
    resp = client.get("/api/v1/memories/pending", headers=headers)
    assert resp.status_code == 200, resp.text
    return _data(resp)


# ------------------------------------------------------------------ 授权与开关


def test_enabling_memory_requires_consent(accounts: list[str]) -> None:
    headers, _ = _new_account(accounts)
    resp = client.patch(
        "/api/v1/memory/settings",
        headers=headers,
        json={"extraction_enabled": True},
    )
    assert resp.status_code == 403, resp.text
    assert resp.json()["error"]["code"] == "consent_required"

    states = _data(client.get("/api/v1/consents", headers=headers))
    statuses = {item["consent_type"]: item["status"] for item in states}
    assert statuses["long_term_memory"] == "not_granted"

    _grant(headers, "long_term_memory")
    _enable_memory(headers)
    settings = _data(client.get("/api/v1/memory/settings", headers=headers))
    assert settings["extraction_enabled"] is True
    assert settings["retrieval_enabled"] is True
    assert settings["consent_granted"] is True


def test_memory_disabled_by_default_writes_nothing(accounts: list[str]) -> None:
    headers, identifier = _new_account(accounts)
    _grant(headers, "long_term_memory")
    conversation = _create_conversation(headers)

    _send(headers, conversation, "我习惯每天早上七点跑步")

    assert _active(headers) == []
    assert _pending(headers) == []
    with SessionLocal() as session:
        total = session.scalar(
            select(func.count()).select_from(Memory).where(Memory.user_id == _user_id(identifier))
        )
        assert total == 0


# ------------------------------------------------------------------ 正常链路


def test_normal_preference_auto_saved_and_retrievable(accounts: list[str]) -> None:
    headers, identifier = _new_account(accounts)
    _grant(headers, "long_term_memory")
    _enable_memory(headers)
    conversation = _create_conversation(headers)

    _send(headers, conversation, "我习惯每天早上七点跑步")

    items = _active(headers)
    assert len(items) == 1
    assert items[0]["content"] == "用户习惯每天早上七点跑步"
    assert items[0]["category"] == "preference"
    assert items[0]["sensitivity"] == "normal"
    assert items[0]["version"] == 1

    memory_id = items[0]["id"]
    detail = _data(client.get(f"/api/v1/memories/{memory_id}", headers=headers))
    assert detail["source_type"] == "user_stated"

    versions = _data(client.get(f"/api/v1/memories/{memory_id}/versions", headers=headers))
    assert [item["change_type"] for item in versions] == ["create"]

    user_id = _user_id(identifier)
    with SessionLocal() as session:
        found = memory_service.retrieve_for_turn(
            session, user_id=user_id, query="每天早上跑步"
        )
        assert [item.content for item in found] == ["用户习惯每天早上七点跑步"]
        session.commit()
        access_count = session.scalar(
            select(func.count())
            .select_from(MemoryAccessLog)
            .where(MemoryAccessLog.user_id == user_id)
        )
        assert access_count == 1

    # 关闭检索后不再读取长期记忆
    resp = client.patch(
        "/api/v1/memory/settings", headers=headers, json={"retrieval_enabled": False}
    )
    assert resp.status_code == 200, resp.text
    with SessionLocal() as session:
        assert memory_service.retrieve_for_turn(
            session, user_id=user_id, query="每天早上跑步"
        ) == []


def test_user_correction_bumps_version(accounts: list[str]) -> None:
    headers, _ = _new_account(accounts)
    _grant(headers, "long_term_memory")
    _enable_memory(headers)
    conversation = _create_conversation(headers)

    _send(headers, conversation, "我习惯每天早上七点跑步")
    _send(headers, conversation, "其实我习惯每天早上七点半跑步")

    items = _active(headers)
    assert len(items) == 1
    assert items[0]["content"] == "用户习惯每天早上七点半跑步"
    assert items[0]["version"] == 2

    versions = _data(
        client.get(f"/api/v1/memories/{items[0]['id']}/versions", headers=headers)
    )
    assert [item["change_type"] for item in versions] == ["create", "update"]
    assert versions[0]["content"] == "用户习惯每天早上七点跑步"


def test_patch_uses_optimistic_lock(accounts: list[str]) -> None:
    headers, _ = _new_account(accounts)
    _grant(headers, "long_term_memory")
    _enable_memory(headers)
    conversation = _create_conversation(headers)
    _send(headers, conversation, "我习惯每天早上七点跑步")
    memory = _active(headers)[0]

    conflict = client.patch(
        f"/api/v1/memories/{memory['id']}",
        headers=headers,
        json={"content": "用户习惯每天早上六点跑步", "expected_version": 99},
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["error"]["code"] == "version_conflict"

    ok = client.patch(
        f"/api/v1/memories/{memory['id']}",
        headers=headers,
        json={"content": "用户习惯每天早上六点跑步", "expected_version": 1},
    )
    assert ok.status_code == 200, ok.text
    assert _data(ok)["version"] == 2


# ------------------------------------------------------------------ 敏感与确认


def test_sensitive_memory_requires_confirmation(accounts: list[str]) -> None:
    headers, _ = _new_account(accounts)
    _grant(headers, "long_term_memory")
    _grant(headers, "sensitive_memory")
    _enable_memory(headers)
    conversation = _create_conversation(headers)

    _send(headers, conversation, "我习惯每天服药")

    assert _active(headers) == []
    pending = _pending(headers)
    assert len(pending) == 1
    assert pending[0]["sensitivity"] == "sensitive"
    assert pending[0]["status"] == "pending_confirmation"

    confirmed = client.post(
        f"/api/v1/memories/{pending[0]['id']}/confirm",
        headers=headers,
        json={"expected_version": 1},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert _data(confirmed)["status"] == "active"
    assert _data(confirmed)["source_type"] == "user_confirmed"
    assert len(_active(headers)) == 1

    # 撤回敏感授权后，新敏感候选不再落库
    _grant(headers, "sensitive_memory", action="withdraw")
    _send(headers, conversation, "我的同事小王在医院住院")
    assert _pending(headers) == []


def test_reject_keeps_candidate_out_of_retrieval(accounts: list[str]) -> None:
    headers, identifier = _new_account(accounts)
    _grant(headers, "long_term_memory")
    _grant(headers, "sensitive_memory")
    _enable_memory(headers)
    conversation = _create_conversation(headers)

    _send(headers, conversation, "我习惯每天服药")
    pending = _pending(headers)[0]

    rejected = client.post(
        f"/api/v1/memories/{pending['id']}/reject",
        headers=headers,
        json={"expected_version": 1, "reason": "not_accurate"},
    )
    assert rejected.status_code == 200, rejected.text
    assert _data(rejected)["status"] == "rejected"
    assert _pending(headers) == []
    assert _active(headers) == []

    user_id = _user_id(identifier)
    with SessionLocal() as session:
        assert memory_service.retrieve_for_turn(
            session, user_id=user_id, query="服药"
        ) == []


# ------------------------------------------------------------------ 删除与隔离


def test_delete_blocks_retrieval_and_queues_index_cleanup(accounts: list[str]) -> None:
    headers, identifier = _new_account(accounts)
    _grant(headers, "long_term_memory")
    _enable_memory(headers)
    conversation = _create_conversation(headers)
    _send(headers, conversation, "我习惯每天早上七点跑步")
    memory = _active(headers)[0]

    removed = client.delete(f"/api/v1/memories/{memory['id']}", headers=headers)
    assert removed.status_code == 204, removed.text

    assert _active(headers) == []
    assert client.get(f"/api/v1/memories/{memory['id']}", headers=headers).status_code == 404

    user_id = _user_id(identifier)
    with SessionLocal() as session:
        assert memory_service.retrieve_for_turn(
            session, user_id=user_id, query="每天早上跑步"
        ) == []
        row = session.scalar(select(Memory).where(Memory.public_id == memory["id"]))
        assert row is not None
        assert row.status.value == "deleted"
        assert row.index_status.value == "delete_pending"
        events = list(
            session.scalars(
                select(OutboxEvent).where(OutboxEvent.aggregate_id == memory["id"])
            ).all()
        )
        assert [item.event_type for item in events] == [
            "memory.index.upsert",
            "memory.index.delete",
        ]
        assert events[1].payload_json["index_status"] == "delete_pending"


def test_memory_is_isolated_by_user(accounts: list[str]) -> None:
    owner_headers, _ = _new_account(accounts)
    other_headers, _ = _new_account(accounts)
    _grant(owner_headers, "long_term_memory")
    _enable_memory(owner_headers)
    _grant(other_headers, "long_term_memory")
    _enable_memory(other_headers)

    conversation = _create_conversation(owner_headers)
    _send(owner_headers, conversation, "我习惯每天早上七点跑步")
    memory = _active(owner_headers)[0]

    assert _active(other_headers) == []
    assert (
        client.get(f"/api/v1/memories/{memory['id']}", headers=other_headers).status_code == 403
    )
    assert (
        client.delete(f"/api/v1/memories/{memory['id']}", headers=other_headers).status_code
        == 403
    )
    assert (
        client.patch(
            f"/api/v1/memories/{memory['id']}",
            headers=other_headers,
            json={"content": "被篡改", "expected_version": 1},
        ).status_code
        == 403
    )
    # 所有者数据不受影响
    assert len(_active(owner_headers)) == 1


# ------------------------------------------------------------------ 阶段摘要


def test_stage_summary_traceable_to_messages(accounts: list[str]) -> None:
    headers, _ = _new_account(accounts)
    _grant(headers, "long_term_memory")
    _enable_memory(headers)
    conversation = _create_conversation(headers)

    for content in ("今天工作有点累", "晚上睡得不太好", "想找人说说话"):
        _send(headers, conversation, content)

    summaries = _data(
        client.get(
            "/api/v1/memory/summaries",
            headers=headers,
            params={"conversation_id": conversation["public_id"]},
        )
    )
    assert summaries, "达到阈值后应生成阶段摘要"
    latest = summaries[0]
    assert latest["message_count"] >= 6
    assert len(latest["source_sequences"]) == latest["message_count"]
    assert "用户" in latest["summary"]

    with SessionLocal() as session:
        memory_id_count = session.scalar(
            select(func.count()).select_from(MemorySummary)
        )
        assert memory_id_count and memory_id_count >= 1
        version_count = session.scalar(select(func.count()).select_from(MemoryVersion))
        assert version_count is not None
        event_count = session.scalar(select(func.count()).select_from(MemoryEvent))
        assert event_count is not None

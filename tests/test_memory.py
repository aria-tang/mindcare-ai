"""阶段 6（Step 8）：Conversation Memory 单元 + 集成测试。

覆盖验收项：
  - 模型推测/敏感信息不会未经确认成为正式记忆；
  - 关闭记忆后不再写入也不再检索；
  - 用户可查看、纠正、删除记忆，版本与来源可追溯；
  - 删除后检索立即不可见，派生索引清理进入 Outbox；
  - 记忆严格按 user_id 隔离；
  - 混合检索：关键词 + 向量合并去重、回查权威数据、权限/敏感性/状态/有效期过滤、
    评分门限、向量故障降级、Outbox 幂等与版本保护。
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from apps.api.main import app
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, text

from mindcare.ai.infrastructure.models import ModelCallLog
from mindcare.infrastructure.db.session import SessionLocal, engine
from mindcare.modules.identity.infrastructure.models import User, UserIdentity
from mindcare.modules.knowledge.application import index_sync
from mindcare.modules.knowledge.infrastructure.vector_store import (
    MemoryVector,
    VectorIndexError,
)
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
from mindcare.modules.platform.outbox import (
    STATUS_FAILED,
    STATUS_PENDING,
    OutboxEvent,
)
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

    # 主语与谓语之间带时间/程度副词的真实表述必须能提取
    recent = policy.extract_candidates("我最近喜欢晚上散步,这让我感到放松")
    assert [(item.memory_type, item.content) for item in recent] == [
        (MemoryType.PREFERENCE, "用户喜欢晚上散步")
    ]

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


def test_consent_grant_enables_memory_by_default(accounts: list[str]) -> None:
    """授予长期记忆授权即默认开启提取与检索：不需要再手动找两个开关。"""
    headers, _ = _new_account(accounts)
    _grant(headers, "long_term_memory")

    settings = _data(client.get("/api/v1/memory/settings", headers=headers))
    assert settings["consent_granted"] is True
    assert settings["extraction_enabled"] is True
    assert settings["retrieval_enabled"] is True


def test_memory_switches_off_writes_nothing(accounts: list[str]) -> None:
    headers, identifier = _new_account(accounts)
    _grant(headers, "long_term_memory")
    resp = client.patch(
        "/api/v1/memory/settings",
        headers=headers,
        json={"extraction_enabled": False, "retrieval_enabled": False},
    )
    assert resp.status_code == 200, resp.text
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


def test_relaxation_preference_is_recalled_in_new_conversation(accounts: list[str]) -> None:
    """复现报告场景：先说「最近喜欢晚上散步…放松」，新会话说「很紧绷」应召回该偏好。

    向量服务不可用时也必须能召回：记忆正文是模板化改写，召回同时匹配
    来源证据摘录（用户原话），否则换个说法就再也找不到这条记忆。
    """
    headers, identifier = _new_account(accounts)
    _grant(headers, "long_term_memory")
    first = _create_conversation(headers)
    _send(headers, first, "我最近喜欢晚上散步,这让我感到放松")

    items = _active(headers)
    assert [(item["content"], item["category"]) for item in items] == [
        ("用户喜欢晚上散步", "preference")
    ]

    user_id = _user_id(identifier)
    with SessionLocal() as session:
        found = memory_service.retrieve_for_turn(
            session, user_id=user_id, query="最近感到很紧绷"
        )
        assert [item.content for item in found] == ["用户喜欢晚上散步"]
        session.commit()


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


# ------------------------------------------------------------------ 混合检索


class _FakeMemoryStore:
    """可注入的向量索引替身：只回放预设命中，不访问 Milvus。

    记录写入/删除调用，供 Outbox 幂等、版本保护与删除测试断言。
    """

    def __init__(self, hits: list[tuple[str, float]] | None = None, *, fail: bool = False):
        self.hits = list(hits or [])
        self.fail = fail
        self.search_calls = 0
        self.upserts: list[MemoryVector] = []
        self.deleted: list[str] = []

    def _guard(self) -> None:
        if self.fail:
            raise VectorIndexError("milvus_unavailable", "向量索引不可用")

    def search_memories(
        self, vector: list[float], *, user_id: str, limit: int = 20
    ) -> list[tuple[str, float]]:
        self.search_calls += 1
        self._guard()
        return self.hits[:limit]

    def upsert_memories(self, records: list[MemoryVector]) -> int:
        self._guard()
        self.upserts.extend(records)
        return len(records)

    def delete_memory(self, memory_public_id: str) -> None:
        self._guard()
        self.deleted.append(memory_public_id)

    def delete_ids(self, collection: str, ids: list[str]) -> int:
        return 0

    def query_ids(self, collection: str, expression=None, *, primary_field="chunk_id"):
        return []


def _retrieve(user_id: int, query: str, *, store=None) -> tuple[list[str], dict]:
    with SessionLocal() as session:
        outcome = memory_service.retrieve_with_trace(
            session,
            user_id=user_id,
            query=query,
            trace_id=str(new_uuid()).replace("-", ""),
            store=store,
        )
        contents = [item.content for item in outcome.memories]
        trace = dict(outcome.trace)
        trace["degraded"] = outcome.degraded
        trace["reason"] = outcome.reason
        trace["context_block"] = outcome.context_block
        session.commit()
    return contents, trace


def test_hybrid_retrieval_merges_keyword_and_vector(accounts: list[str]) -> None:
    headers, identifier = _new_account(accounts)
    _grant(headers, "long_term_memory")
    _enable_memory(headers)
    conversation = _create_conversation(headers)
    _send(headers, conversation, "我习惯每天早上七点跑步")
    memory = _active(headers)[0]

    store = _FakeMemoryStore([(memory["id"], 0.9)])
    contents, trace = _retrieve(_user_id(identifier), "每天早上跑步", store=store)

    assert contents == [memory["content"]]
    assert trace["keyword_candidates"] == 1
    assert trace["vector_candidates"] == 1
    assert trace["merged_candidates"] == 1, "两路命中同一记忆必须去重"
    assert trace["injected"][0]["matched_by"] == "both"
    assert store.search_calls == 1
    assert memory["content"] in (trace["context_block"] or "")


def test_cross_session_semantic_recall(accounts: list[str]) -> None:
    """历史「喜欢晚上散步，散步让自己放松」应能回应「最近紧绷，想找放松方法」。"""
    headers, identifier = _new_account(accounts)
    _grant(headers, "long_term_memory")
    _enable_memory(headers)
    conversation = _create_conversation(headers)
    _send(headers, conversation, "我喜欢晚上散步，散步让自己放松")
    memory = _active(headers)[0]

    store = _FakeMemoryStore([(memory["id"], 0.95)])
    contents, trace = _retrieve(_user_id(identifier), "最近紧绷，想找放松方法", store=store)

    assert contents == [memory["content"]]
    assert trace["vector_candidates"] == 1
    assert float(trace["injected"][0]["score"]) >= 0.6


def test_unrelated_memory_is_not_force_recalled(accounts: list[str]) -> None:
    headers, identifier = _new_account(accounts)
    _grant(headers, "long_term_memory")
    _enable_memory(headers)
    conversation = _create_conversation(headers)
    _send(headers, conversation, "我打算明年学习吉他")
    memory = _active(headers)[0]

    # 弱相关向量命中不得仅靠 type/freshness 基线被强行注入
    store = _FakeMemoryStore([(memory["id"], 0.6)])
    contents, trace = _retrieve(_user_id(identifier), "最近紧绷，想找放松方法", store=store)

    assert contents == []
    assert trace["injected"] == []
    assert trace["low_score_dropped"] == 1


def test_deleted_and_expired_memories_are_never_injected(accounts: list[str]) -> None:
    headers, identifier = _new_account(accounts)
    _grant(headers, "long_term_memory")
    _enable_memory(headers)
    conversation = _create_conversation(headers)
    _send(headers, conversation, "我习惯每天早上七点跑步")
    deleted_memory = _active(headers)[0]
    assert client.delete(f"/api/v1/memories/{deleted_memory['id']}", headers=headers).status_code == 204

    # 即使 Milvus 仍残留该向量，也必须被 MySQL 回查拦截
    store = _FakeMemoryStore([(deleted_memory["id"], 1.0)])
    contents, trace = _retrieve(_user_id(identifier), "每天早上跑步", store=store)
    assert contents == []
    reasons = {item["memory_id"]: item["reason"] for item in trace["filtered"]}
    assert reasons[deleted_memory["id"]] == "deleted"

    _send(headers, conversation, "我习惯每天晚上看书")
    expired_memory = _active(headers)[0]
    user_id = _user_id(identifier)
    with SessionLocal() as session:
        row = session.scalar(select(Memory).where(Memory.public_id == expired_memory["id"]))
        assert row is not None
        row.valid_until = memory_service.utcnow() - timedelta(days=1)
        session.commit()

    store = _FakeMemoryStore([(expired_memory["id"], 1.0)])
    contents, trace = _retrieve(user_id, "每天晚上看书", store=store)
    assert contents == []
    reasons = {item["memory_id"]: item["reason"] for item in trace["filtered"]}
    assert reasons[expired_memory["id"]] == "expired"


def test_vector_failure_degrades_to_keyword_only(accounts: list[str]) -> None:
    headers, identifier = _new_account(accounts)
    _grant(headers, "long_term_memory")
    _enable_memory(headers)
    conversation = _create_conversation(headers)
    _send(headers, conversation, "我习惯每天早上七点跑步")
    memory = _active(headers)[0]

    store = _FakeMemoryStore(fail=True)
    contents, trace = _retrieve(_user_id(identifier), "每天早上跑步", store=store)

    assert contents == [memory["content"]], "向量故障时关键词检索仍需可用"
    assert trace["degraded"] is True
    assert trace["reason"] == "degraded_keyword_only"
    assert trace["vector_reason"] == "milvus_unavailable"


def test_revoked_consent_immediately_stops_retrieval(accounts: list[str]) -> None:
    headers, identifier = _new_account(accounts)
    _grant(headers, "long_term_memory")
    _enable_memory(headers)
    conversation = _create_conversation(headers)
    _send(headers, conversation, "我习惯每天早上七点跑步")
    memory = _active(headers)[0]

    _grant(headers, "long_term_memory", action="withdraw")
    store = _FakeMemoryStore([(memory["id"], 1.0)])
    contents, trace = _retrieve(_user_id(identifier), "每天早上跑步", store=store)

    assert contents == []
    assert trace["permission_reason"] == "consent_missing"
    assert store.search_calls == 0, "授权撤销后不得再触达向量索引"


def test_sensitive_memory_requires_sensitive_consent_at_retrieval(accounts: list[str]) -> None:
    headers, identifier = _new_account(accounts)
    _grant(headers, "long_term_memory")
    _grant(headers, "sensitive_memory")
    _enable_memory(headers)
    conversation = _create_conversation(headers)
    _send(headers, conversation, "我习惯每天服药")
    pending = _pending(headers)[0]
    confirmed = client.post(
        f"/api/v1/memories/{pending['id']}/confirm",
        headers=headers,
        json={"expected_version": 1},
    )
    assert confirmed.status_code == 200, confirmed.text

    _grant(headers, "sensitive_memory", action="withdraw")
    store = _FakeMemoryStore([(pending["id"], 1.0)])
    contents, trace = _retrieve(_user_id(identifier), "服药", store=store)

    assert contents == []
    reasons = {item["memory_id"]: item["reason"] for item in trace["filtered"]}
    assert reasons[pending["id"]] == "sensitive_consent_missing"


def test_vector_hits_are_isolated_by_user(accounts: list[str]) -> None:
    owner_headers, _ = _new_account(accounts)
    other_headers, other_identifier = _new_account(accounts)
    _grant(owner_headers, "long_term_memory")
    _enable_memory(owner_headers)
    _grant(other_headers, "long_term_memory")
    _enable_memory(other_headers)
    conversation = _create_conversation(owner_headers)
    _send(owner_headers, conversation, "我习惯每天早上七点跑步")
    owner_memory = _active(owner_headers)[0]

    # 向量索引错误地返回了他人记忆：必须被 MySQL 按 user_id 回查拦截
    store = _FakeMemoryStore([(owner_memory["id"], 1.0)])
    contents, trace = _retrieve(_user_id(other_identifier), "每天早上跑步", store=store)

    assert contents == []
    assert trace["merged_candidates"] == 0
    assert trace["injected"] == []


# ------------------------------------------------------------------ Outbox 索引同步


def _consume(
    session,
    memory_id: str,
    store,
    *,
    event_ids: list[int] | None = None,
    now=None,
) -> index_sync.SyncReport:
    ids = event_ids
    if ids is None:
        ids = list(
            session.scalars(
                select(OutboxEvent.id).where(
                    OutboxEvent.aggregate_id == memory_id,
                    OutboxEvent.status.in_((STATUS_PENDING, STATUS_FAILED)),
                )
            ).all()
        )
    if not ids:
        return index_sync.SyncReport()
    return index_sync.process_pending_events(
        session, event_ids=ids, store=store, limit=max(1, len(ids)), now=now
    )


def _upsert_events(session, memory_id: str) -> list[OutboxEvent]:
    return list(
        session.scalars(
            select(OutboxEvent)
            .where(
                OutboxEvent.aggregate_id == memory_id,
                OutboxEvent.event_type == "memory.index.upsert",
            )
            .order_by(OutboxEvent.id.asc())
        ).all()
    )


def test_memory_outbox_idempotent_and_version_protected(accounts: list[str]) -> None:
    headers, identifier = _new_account(accounts)
    _grant(headers, "long_term_memory")
    _enable_memory(headers)
    conversation = _create_conversation(headers)
    _send(headers, conversation, "我习惯每天早上七点跑步")
    memory = _active(headers)[0]

    store = _FakeMemoryStore()
    with SessionLocal() as session:
        report = _consume(session, memory["id"], store)
        assert report.published == 1
        row = session.scalar(select(Memory).where(Memory.public_id == memory["id"]))
        assert row is not None and row.index_status.value == "synced"
        assert store.upserts[-1].version == 1

    # 用户纠正后版本递增，索引写入以 MySQL 当前版本为准
    patched = client.patch(
        f"/api/v1/memories/{memory['id']}",
        headers=headers,
        json={"content": "用户习惯每天早上六点跑步", "expected_version": 1},
    )
    assert patched.status_code == 200, patched.text

    with SessionLocal() as session:
        assert _consume(session, memory["id"], store).published == 1
        assert store.upserts[-1].version == 2
        assert store.upserts[-1].vector, "索引同步必须携带 embedding"
        first_event = _upsert_events(session, memory["id"])[0]
        assert first_event.payload_json["version"] == 1

        # 乱序/重放：旧事件重新入队后仍写入 MySQL 当前版本，不覆盖新版本
        first_event.status = STATUS_PENDING
        first_event.attempts = 0
        first_event.available_at = memory_service.utcnow() - timedelta(seconds=1)
        session.commit()
        assert _consume(session, memory["id"], store, event_ids=[first_event.id]).published == 1
        assert store.upserts[-1].version == 2

        # 重复消费：同一事件再次执行仍幂等
        latest_event = _upsert_events(session, memory["id"])[-1]
        latest_event.status = STATUS_PENDING
        latest_event.attempts = 0
        latest_event.available_at = memory_service.utcnow() - timedelta(seconds=1)
        session.commit()
        assert _consume(session, memory["id"], store, event_ids=[latest_event.id]).published == 1
        assert store.upserts[-1].version == 2

    assert client.delete(f"/api/v1/memories/{memory['id']}", headers=headers).status_code == 204
    with SessionLocal() as session:
        assert _consume(session, memory["id"], store).published == 1
        assert store.deleted[-1] == memory["id"]
        row = session.scalar(select(Memory).where(Memory.public_id == memory["id"]))
        assert row is not None and row.index_status.value == "deleted"


def test_memory_outbox_retries_after_failure(accounts: list[str]) -> None:
    headers, _ = _new_account(accounts)
    _grant(headers, "long_term_memory")
    _enable_memory(headers)
    conversation = _create_conversation(headers)
    _send(headers, conversation, "我习惯每天早上七点跑步")
    memory = _active(headers)[0]

    failing = _FakeMemoryStore(fail=True)
    with SessionLocal() as session:
        failed = _consume(session, memory["id"], failing)
        assert failed.failed == 1
        event = _upsert_events(session, memory["id"])[0]
        session.refresh(event)
        assert event.status == STATUS_FAILED
        assert event.attempts == 1
        assert event.last_error_code == "milvus_unavailable"

        later = event.available_at + timedelta(seconds=1)
        store = _FakeMemoryStore()
        retried = _consume(session, memory["id"], store, now=later)
        assert retried.published == 1
        session.refresh(event)
        assert event.status == "published"
        assert event.last_error_code is None
        assert store.upserts[-1].version == 1

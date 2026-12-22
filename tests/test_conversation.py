"""Step 6 测试：会话 / 消息顺序号 / SSE 事件 / 断线恢复 / 幂等 / 跨用户隔离。

需要 MySQL 可用，否则跳过。
"""

from __future__ import annotations

import json

import pytest
from apps.api.main import app
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from mindcare.infrastructure.db.session import SessionLocal, engine
from mindcare.modules.conversation.application.service import delete_conversation
from mindcare.modules.conversation.domain.enums import ExecutionStatus
from mindcare.modules.conversation.infrastructure.models import (
    AgentExecution,
    AgentExecutionEvent,
    Conversation,
)
from mindcare.modules.identity.infrastructure.models import User, UserIdentity
from mindcare.shared.utils.ids import new_uuid


def _infra_ready() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001
        return False


pytestmark = pytest.mark.skipif(not _infra_ready(), reason="MySQL 未就绪，跳过会话测试")

client = TestClient(app)


def _data(resp):
    body = resp.json()
    assert "meta" in body, body
    return body.get("data")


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
            if identity is not None:
                user = session.get(User, identity.user_id)
                if user is not None:
                    session.delete(user)
        session.commit()


def _new_account(accounts: list[str]) -> dict[str, str]:
    identifier = f"137{new_uuid()[-12:].replace('-', '')[:8]}"
    accounts.append(identifier)
    return _register(identifier)


def _create_conversation(headers: dict[str, str], key: str | None = None) -> dict:
    resp = client.post(
        "/api/v1/conversations",
        headers={**headers, "Idempotency-Key": key or str(new_uuid())},
        json={"title": "测试会话"},
    )
    assert resp.status_code == 201, resp.text
    return _data(resp)


def _events(raw: str) -> list[dict]:
    parsed: list[dict] = []
    for block in raw.strip().split("\n\n"):
        if not block.strip():
            continue
        item: dict = {"id": None, "event": None, "data": None}
        for line in block.splitlines():
            if line.startswith("id: "):
                item["id"] = line[4:]
            elif line.startswith("event: "):
                item["event"] = line[7:]
            elif line.startswith("data: "):
                item["data"] = json.loads(line[6:])
        parsed.append(item)
    return parsed


def test_conversation_creation_idempotent(accounts: list[str]) -> None:
    headers = _new_account(accounts)
    key = str(new_uuid())

    first = _create_conversation(headers, key)
    second = _create_conversation(headers, key)
    assert first["public_id"] == second["public_id"]

    conflict = client.post(
        "/api/v1/conversations",
        headers={**headers, "Idempotency-Key": key},
        json={"title": "另一个标题"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "idempotency_conflict"


def test_idempotency_key_required(accounts: list[str]) -> None:
    headers = _new_account(accounts)
    resp = client.post("/api/v1/conversations", headers=headers, json={"title": None})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "idempotency_key_required"


def test_sync_message_flow_and_replay(accounts: list[str]) -> None:
    headers = _new_account(accounts)
    conversation = _create_conversation(headers)
    key = str(new_uuid())
    body = {"content": "最近总是睡不着", "response_mode": "sync"}

    first = client.post(
        f"/api/v1/conversations/{conversation['public_id']}/messages",
        headers={**headers, "Idempotency-Key": key},
        json=body,
    )
    assert first.status_code == 200, first.text
    result = _data(first)
    assert result["user_message"]["sequence"] == 1
    assert result["assistant_message"]["sequence"] == 2
    assert result["assistant_message"]["status"] == "completed"
    assert result["assistant_message"]["content_text"]
    assert result["execution"]["status"] == "succeeded"

    replay = client.post(
        f"/api/v1/conversations/{conversation['public_id']}/messages",
        headers={**headers, "Idempotency-Key": key},
        json=body,
    )
    assert replay.status_code == 200
    assert _data(replay)["assistant_message"]["public_id"] == result["assistant_message"]["public_id"]

    listed = client.get(
        f"/api/v1/conversations/{conversation['public_id']}/messages", headers=headers
    )
    assert listed.status_code == 200
    messages = _data(listed)
    assert [item["sequence"] for item in messages] == [1, 2]
    assert messages[0]["role"] == "user"


def test_message_pagination_cursor(accounts: list[str]) -> None:
    """消息历史分页：默认取最新一页，before_sequence 回溯，after_sequence 增量。"""
    headers = _new_account(accounts)
    conversation = _create_conversation(headers)
    base = f"/api/v1/conversations/{conversation['public_id']}/messages"

    for index in range(3):
        sent = client.post(
            base,
            headers={**headers, "Idempotency-Key": str(new_uuid())},
            json={"content": f"第 {index} 条消息", "response_mode": "sync"},
        )
        assert sent.status_code == 200, sent.text

    all_items = _data(client.get(base, headers=headers))
    assert [item["sequence"] for item in all_items] == [1, 2, 3, 4, 5, 6]

    latest = _data(client.get(f"{base}?limit=2", headers=headers))
    assert [item["sequence"] for item in latest] == [5, 6]

    older = _data(client.get(f"{base}?before_sequence=5&limit=2", headers=headers))
    assert [item["sequence"] for item in older] == [3, 4]

    newer = _data(client.get(f"{base}?after_sequence=4&limit=2", headers=headers))
    assert [item["sequence"] for item in newer] == [5, 6]


def test_stream_message_and_resume(accounts: list[str]) -> None:
    headers = _new_account(accounts)
    conversation = _create_conversation(headers)

    stream = client.post(
        f"/api/v1/conversations/{conversation['public_id']}/messages",
        headers={**headers, "Idempotency-Key": str(new_uuid()), "Accept": "text/event-stream"},
        json={"content": "今天有点焦虑", "response_mode": "stream"},
    )
    assert stream.status_code == 200, stream.text
    assert stream.headers["content-type"].startswith("text/event-stream")
    events = _events(stream.text)
    types = [item["event"] for item in events]
    assert types[0] == "message_start"
    assert types[-1] == "message_complete"
    assert types.count("content_delta") >= 2
    sequences = [int(item["data"]["sequence"]) for item in events]
    assert sequences == sorted(sequences)
    assert sequences == list(range(1, len(sequences) + 1))
    execution_id = events[0]["data"]["execution_id"]
    assert all(item["data"]["execution_id"] == execution_id for item in events)
    assert events[-1]["data"]["message_id"] == events[0]["data"]["message_id"]

    # 断线恢复：从第 2 条之后继续，应只拿到剩余事件
    resumed = client.get(
        f"/api/v1/agent-executions/{execution_id}/events?after_sequence=2&follow=false",
        headers=headers,
    )
    assert resumed.status_code == 200
    resumed_events = _events(resumed.text)
    assert resumed_events
    assert all(int(item["data"]["sequence"]) > 2 for item in resumed_events)
    assert resumed_events[-1]["event"] == "message_complete"

    # Last-Event-ID 与 after_sequence 取较大值
    via_header = client.get(
        f"/api/v1/agent-executions/{execution_id}/events?follow=false",
        headers={**headers, "Last-Event-ID": str(len(events))},
    )
    assert _events(via_header.text) == []

    # 另一用户不可访问
    other = _new_account(accounts)
    forbidden = client.get(
        f"/api/v1/agent-executions/{execution_id}/events?follow=false", headers=other
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "forbidden"


def test_cross_user_conversation_isolation(accounts: list[str]) -> None:
    owner = _new_account(accounts)
    other = _new_account(accounts)
    conversation = _create_conversation(owner)

    read = client.get(
        f"/api/v1/conversations/{conversation['public_id']}/messages", headers=other
    )
    assert read.status_code == 403

    write = client.post(
        f"/api/v1/conversations/{conversation['public_id']}/messages",
        headers={**other, "Idempotency-Key": str(new_uuid())},
        json={"content": "越权写入", "response_mode": "sync"},
    )
    assert write.status_code == 403
    assert write.json()["error"]["code"] == "forbidden"

    missing = client.get("/api/v1/conversations/not-exist/messages", headers=owner)
    assert missing.status_code == 404


def test_attachment_must_exist_and_owned(accounts: list[str]) -> None:
    owner = _new_account(accounts)
    conversation = _create_conversation(owner)
    resp = client.post(
        f"/api/v1/conversations/{conversation['public_id']}/messages",
        headers={**owner, "Idempotency-Key": str(new_uuid())},
        json={
            "content": "带附件",
            "attachments": [str(new_uuid())],
            "response_mode": "sync",
        },
    )
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "not_found"

    # 失败请求不应吃掉幂等键：换 key 可正常重试
    ok = client.post(
        f"/api/v1/conversations/{conversation['public_id']}/messages",
        headers={**owner, "Idempotency-Key": str(new_uuid())},
        json={"content": "无附件", "response_mode": "sync"},
    )
    assert ok.status_code == 200


def test_conversation_detail_patch_delete(accounts: list[str]) -> None:
    owner = _new_account(accounts)
    other = _new_account(accounts)
    conversation = _create_conversation(owner)
    cid = conversation["public_id"]

    detail = client.get(f"/api/v1/conversations/{cid}", headers=owner)
    assert detail.status_code == 200
    assert _data(detail)["public_id"] == cid

    # 他人 403、不存在 404
    assert client.get(f"/api/v1/conversations/{cid}", headers=other).status_code == 403
    assert client.get("/api/v1/conversations/not-exist", headers=owner).status_code == 404

    patched = client.patch(
        f"/api/v1/conversations/{cid}",
        headers=owner,
        json={"title": "重新命名的会话", "status": "archived"},
    )
    assert patched.status_code == 200, patched.text
    patched_data = _data(patched)
    assert patched_data["title"] == "重新命名的会话"
    assert patched_data["status"] == "archived"

    # 删除只能走 DELETE，PATCH 传 deleted 被拒
    denied = client.patch(
        f"/api/v1/conversations/{cid}", headers=owner, json={"status": "deleted"}
    )
    assert denied.status_code == 422
    assert denied.json()["error"]["code"] == "invalid_message"

    # 越权删除被拒
    assert client.delete(f"/api/v1/conversations/{cid}", headers=other).status_code == 403

    removed = client.delete(f"/api/v1/conversations/{cid}", headers=owner)
    assert removed.status_code == 204
    assert client.get(f"/api/v1/conversations/{cid}", headers=owner).status_code == 404
    listed = _data(client.get("/api/v1/conversations", headers=owner))
    assert all(item["public_id"] != cid for item in listed)
    # 重复删除：已删除 -> 404
    assert client.delete(f"/api/v1/conversations/{cid}", headers=owner).status_code == 404


def test_execution_status_and_cancel(accounts: list[str]) -> None:
    owner = _new_account(accounts)
    other = _new_account(accounts)
    conversation = _create_conversation(owner)
    cid = conversation["public_id"]

    sent = client.post(
        f"/api/v1/conversations/{cid}/messages",
        headers={**owner, "Idempotency-Key": str(new_uuid())},
        json={"content": "想聊聊最近的睡眠", "response_mode": "sync"},
    )
    assert sent.status_code == 200, sent.text
    result = _data(sent)
    execution_id = result["execution"]["public_id"]

    state = client.get(f"/api/v1/agent-executions/{execution_id}", headers=owner)
    assert state.status_code == 200, state.text
    state_data = _data(state)
    assert state_data["status"] == "succeeded"
    assert state_data["conversation_id"] == cid
    assert state_data["output_message_id"] == result["assistant_message"]["public_id"]
    assert state_data["last_sequence"] >= 3  # message_start + deltas + message_complete

    # 他人不可读执行状态；不存在 404
    assert client.get(f"/api/v1/agent-executions/{execution_id}", headers=other).status_code == 403
    assert client.get("/api/v1/agent-executions/not-exist", headers=owner).status_code == 404

    # 已到终态：再取消返回 409
    cancel = client.post(f"/api/v1/conversations/{cid}/cancel", headers=owner)
    assert cancel.status_code == 409
    assert cancel.json()["error"]["code"] == "no_active_execution"
    assert client.post(f"/api/v1/conversations/{cid}/cancel", headers=other).status_code == 403


def test_delete_conversation_cancels_active_execution(accounts: list[str]) -> None:
    """删除会话必须同时取消未完成执行，避免 Worker 继续写入已删除会话。"""
    headers = _new_account(accounts)
    conversation = _create_conversation(headers)
    cid = conversation["public_id"]

    with SessionLocal() as session:
        record = session.scalar(select(Conversation).where(Conversation.public_id == cid))
        user = session.get(User, record.user_id)
        execution = AgentExecution(
            user_id=user.id,
            conversation_id=record.id,
            graph_name="main_graph",
            graph_version="0.1",
            status=ExecutionStatus.QUEUED,
            trace_id=new_uuid().replace("-", ""),
        )
        session.add(execution)
        session.flush()
        execution_id = execution.id
        delete_conversation(session, user, cid)
        session.commit()

    with SessionLocal() as session:
        cancelled = session.get(AgentExecution, execution_id)
        assert cancelled.status == ExecutionStatus.CANCELLED
        assert cancelled.finished_at is not None
        events = list(
            session.scalars(
                select(AgentExecutionEvent).where(
                    AgentExecutionEvent.execution_id == execution_id
                )
            )
        )
        assert [item.event_type for item in events] == ["execution_status"]

    assert client.get(f"/api/v1/conversations/{cid}", headers=headers).status_code == 404



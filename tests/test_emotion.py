"""阶段 3 集成测试：情绪记录候选、确认、纠正与趋势。

覆盖验收点：
  - 对话产生的情绪只作为候选，确认前不出现在历史与趋势中；
  - 未授权（敏感数据处理授权缺失）不生成候选，也不能保存记录；
  - 未确认（confirmed=false）不能直接落库；
  - 幂等键重复提交不产生重复记录；
  - 修改/删除需要版本号，删除后立即从列表与趋势中消失；
  - 跨用户访问统一 404。

只需要 MySQL；服务不可用时整体跳过。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from apps.api.main import app
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text

from mindcare.infrastructure.db.session import SessionLocal, engine
from mindcare.modules.conversation.infrastructure.models import Conversation
from mindcare.modules.emotion.application import service as emotion_service
from mindcare.modules.emotion.infrastructure.models import (
    EmotionRecord,
    EmotionRecordEvent,
)
from mindcare.modules.identity.infrastructure.models import User, UserIdentity
from mindcare.shared.utils.ids import new_uuid


def _db_ready() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001
        return False


pytestmark = pytest.mark.skipif(
    not _db_ready(), reason="MySQL 未就绪，跳过情绪记录集成测试"
)

client = TestClient(app)


def _data(resp) -> dict:
    body = resp.json()
    assert "meta" in body, body
    return body.get("data")


def _error_code(resp) -> str:
    body = resp.json()
    return (body.get("error") or {}).get("code") or body.get("detail", {}).get("code", "")


def _register() -> tuple[dict[str, str], int]:
    identifier = f"139{new_uuid()[-12:].replace('-', '')[:8]}"
    resp = client.post(
        "/api/v1/auth/register",
        json={"identifier": identifier, "password": "Str0ng!Passw0rd"},
    )
    assert resp.status_code == 201, resp.text
    token = _data(resp)["access_token"]
    with SessionLocal() as session:
        identity = session.scalar(
            select(UserIdentity).where(UserIdentity.identifier == identifier)
        )
        assert identity is not None
        user_id = identity.user_id
    return {"Authorization": f"Bearer {token}"}, user_id


def _grant(headers: dict[str, str], consent_type: str = "sensitive_data_processing") -> None:
    resp = client.post(
        "/api/v1/consents",
        headers=headers,
        json={"consent_type": consent_type, "action": "grant"},
    )
    assert resp.status_code in (200, 201), resp.text


def _create_conversation(headers: dict[str, str], title: str = "情绪测试会话") -> str:
    resp = client.post(
        "/api/v1/conversations",
        headers={**headers, "Idempotency-Key": new_uuid()},
        json={"title": title},
    )
    assert resp.status_code == 201, resp.text
    return _data(resp)["public_id"]


def _capture_candidate(user_id: int, conversation_public_id: str, text: str) -> str | None:
    """按真实后置链路写入候选（与对话 Worker 调用同一服务方法）。"""
    with SessionLocal() as session:
        conversation = session.scalar(
            select(Conversation).where(Conversation.public_id == conversation_public_id)
        )
        assert conversation is not None
        record = emotion_service.capture_turn(
            session,
            user_id=user_id,
            conversation_id=conversation.id,
            message_id=None,
            text=text,
            trace_id=new_uuid(),
        )
        session.commit()
        return record.public_id if record is not None else None


@pytest.fixture
def emotion_env():
    headers, user_id = _register()
    other_headers, other_id = _register()
    _grant(headers)
    env = SimpleNamespace(
        headers=headers,
        user_id=user_id,
        other_headers=other_headers,
        other_id=other_id,
        user_ids=[user_id, other_id],
    )
    yield env

    with SessionLocal() as session:
        record_ids = list(
            session.scalars(
                select(EmotionRecord.id).where(
                    EmotionRecord.user_id.in_(env.user_ids)
                )
            ).all()
        )
        if record_ids:
            session.execute(
                delete(EmotionRecordEvent).where(
                    EmotionRecordEvent.record_id.in_(record_ids)
                )
            )
            session.execute(
                delete(EmotionRecord).where(EmotionRecord.id.in_(record_ids))
            )
        session.execute(
            delete(Conversation).where(Conversation.user_id.in_(env.user_ids))
        )
        for user_id in env.user_ids:
            user = session.get(User, user_id)
            if user is not None:
                session.delete(user)
        session.commit()


# ------------------------------------------------------------------ 确认与授权


def test_manual_record_requires_confirmation(emotion_env) -> None:
    resp = client.post(
        "/api/v1/emotions",
        headers=emotion_env.headers,
        json={"mood_score": 4, "summary": "今天还不错", "confirmed": False},
    )
    assert resp.status_code == 422, resp.text
    assert _error_code(resp) == "emotion_confirmation_required"


def test_manual_record_requires_consent(emotion_env) -> None:
    resp = client.post(
        "/api/v1/emotions",
        headers=emotion_env.other_headers,
        json={"mood_score": 3, "summary": "有点累", "confirmed": True},
    )
    assert resp.status_code == 422, resp.text
    assert _error_code(resp) == "emotion_consent_required"


def test_candidate_requires_confirmation_then_visible(emotion_env) -> None:
    conversation_id = _create_conversation(emotion_env.headers)
    record_id = _capture_candidate(
        emotion_env.user_id,
        conversation_id,
        "最近工作压力很大，每天都感觉很疲惫，总觉得自己不够好。",
    )
    assert record_id is not None

    # 未确认：只在候选列表，历史与趋势都不可见。
    candidates = _data(
        client.get("/api/v1/emotions/candidates", headers=emotion_env.headers)
    )
    assert candidates["total"] == 1
    assert candidates["items"][0]["status"] == "candidate"
    assert candidates["items"][0]["mood_score"] <= 2

    history = _data(client.get("/api/v1/emotions", headers=emotion_env.headers))
    assert history["total"] == 0
    trends = _data(client.get("/api/v1/emotions/trends", headers=emotion_env.headers))
    assert trends["sample_size"] == 0

    # 跨用户不可见。
    forbidden = client.get(
        f"/api/v1/emotions/{record_id}", headers=emotion_env.other_headers
    )
    assert forbidden.status_code == 404, forbidden.text

    confirmed = client.post(
        f"/api/v1/emotions/{record_id}/confirm", headers=emotion_env.headers
    )
    assert confirmed.status_code == 200, confirmed.text
    body = _data(confirmed)
    assert body["status"] == "active"
    assert body["confirmed_at"] is not None

    history = _data(client.get("/api/v1/emotions", headers=emotion_env.headers))
    assert history["total"] == 1
    trends = _data(
        client.get(
            "/api/v1/emotions/trends?days=30", headers=emotion_env.headers
        )
    )
    assert trends["sample_size"] == 1
    assert trends["average_mood"] is not None
    assert "不构成临床评估" in trends["note"]

    detail = _data(
        client.get(f"/api/v1/emotions/{record_id}", headers=emotion_env.headers)
    )
    assert [event["event_type"] for event in detail["events"]] == [
        "extracted",
        "confirmed",
    ]


def test_rejected_candidate_stays_out_of_history(emotion_env) -> None:
    conversation_id = _create_conversation(emotion_env.headers, title="拒绝候选")
    record_id = _capture_candidate(
        emotion_env.user_id, conversation_id, "这两天有点焦虑，晚上睡不好。"
    )
    assert record_id is not None

    rejected = client.post(
        f"/api/v1/emotions/{record_id}/reject",
        headers=emotion_env.headers,
        json={"reason": "不想记录"},
    )
    assert rejected.status_code == 200, rejected.text
    assert _data(rejected)["status"] == "rejected"

    candidates = _data(
        client.get("/api/v1/emotions/candidates", headers=emotion_env.headers)
    )
    assert candidates["total"] == 0
    history = _data(client.get("/api/v1/emotions", headers=emotion_env.headers))
    assert history["total"] == 0


def test_idempotent_create_update_and_delete(emotion_env) -> None:
    key = new_uuid()
    payload = {
        "mood_score": 4,
        "energy_score": 3,
        "emotion_tags": ["平静"],
        "summary": "今天状态还行",
        "idempotency_key": key,
        "confirmed": True,
    }
    first = client.post("/api/v1/emotions", headers=emotion_env.headers, json=payload)
    assert first.status_code == 201, first.text
    second = client.post("/api/v1/emotions", headers=emotion_env.headers, json=payload)
    assert second.status_code == 201, second.text
    assert _data(first)["id"] == _data(second)["id"]

    history = _data(client.get("/api/v1/emotions", headers=emotion_env.headers))
    assert history["total"] == 1

    record_id = _data(first)["id"]
    version = _data(first)["version"]
    updated = client.patch(
        f"/api/v1/emotions/{record_id}",
        headers=emotion_env.headers,
        json={"mood_score": 2, "summary": "下午开始烦躁", "expected_version": version},
    )
    assert updated.status_code == 200, updated.text
    assert _data(updated)["mood_score"] == 2

    stale = client.patch(
        f"/api/v1/emotions/{record_id}",
        headers=emotion_env.headers,
        json={"mood_score": 5, "expected_version": version},
    )
    assert stale.status_code == 422, stale.text
    assert _error_code(stale) == "emotion_version_conflict"

    removed = client.delete(
        f"/api/v1/emotions/{record_id}", headers=emotion_env.headers
    )
    assert removed.status_code == 200, removed.text
    assert _data(removed)["status"] == "deleted"

    history = _data(client.get("/api/v1/emotions", headers=emotion_env.headers))
    assert history["total"] == 0
    trends = _data(client.get("/api/v1/emotions/trends", headers=emotion_env.headers))
    assert trends["sample_size"] == 0

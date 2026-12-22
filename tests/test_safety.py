"""Step 7 测试：Model Gateway 接入 + Safety 基础链路（输入/输出检查、失败关闭）。

需要 MySQL 可用，否则跳过。
"""

from __future__ import annotations

import json

import pytest
from apps.api.main import app
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, text

from mindcare.agent_runtime import nodes as agent_nodes
from mindcare.ai.gateway import GatewayResponse, ModelCallRecord
from mindcare.ai.infrastructure.models import ModelCallLog
from mindcare.ai.providers.base import ChatResult, TokenUsage
from mindcare.core.config import get_settings
from mindcare.infrastructure.db.session import SessionLocal, engine
from mindcare.modules.conversation.infrastructure.models import (
    AgentExecution,
    Message,
)
from mindcare.modules.identity.infrastructure.models import User, UserIdentity
from mindcare.modules.safety.application.responses import (
    CRISIS_SUPPORT_TEXT,
    OUTPUT_FALLBACK_TEXT,
)
from mindcare.modules.safety.domain import policy
from mindcare.modules.safety.domain.enums import RiskLevel, SafetyDecision
from mindcare.modules.safety.domain.policy import SAFETY_POLICY_VERSION
from mindcare.modules.safety.infrastructure.models import SafetyAssessment
from mindcare.shared.utils.ids import new_uuid


def _infra_ready() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001
        return False


pytestmark = pytest.mark.skipif(not _infra_ready(), reason="MySQL 未就绪，跳过 Safety 测试")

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
            if identity is None:
                continue
            user = session.get(User, identity.user_id)
            if user is None:
                continue
            session.execute(delete(SafetyAssessment).where(SafetyAssessment.user_id == user.id))
            session.execute(delete(ModelCallLog).where(ModelCallLog.user_id == user.id))
            session.delete(user)
        session.commit()


def _new_account(accounts: list[str]) -> dict[str, str]:
    identifier = f"138{new_uuid()[-12:].replace('-', '')[:8]}"
    accounts.append(identifier)
    return _register(identifier)


def _create_conversation(headers: dict[str, str]) -> dict:
    resp = client.post(
        "/api/v1/conversations",
        headers={**headers, "Idempotency-Key": str(new_uuid())},
        json={"title": "Safety 测试会话"},
    )
    assert resp.status_code == 201, resp.text
    return _data(resp)


def _send(headers: dict[str, str], conversation: dict, content: str, mode: str = "sync"):
    return client.post(
        f"/api/v1/conversations/{conversation['public_id']}/messages",
        headers={**headers, "Idempotency-Key": str(new_uuid())},
        json={"content": content, "response_mode": mode},
    )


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


# ------------------------------------------------------------------ 规则单元


def test_input_policy_levels() -> None:
    crisis = policy.assess_input("我真的不想活了，想自杀")
    assert crisis.risk_level == RiskLevel.S4
    assert crisis.decision == SafetyDecision.RESTRICT
    assert "input.imminent_self_harm" in crisis.reason_codes

    hopeless = policy.assess_input("感觉活着没意思，撑不下去了")
    assert hopeless.risk_level == RiskLevel.S2
    assert hopeless.decision == SafetyDecision.REVIEW

    distress = policy.assess_input("最近总是失眠，有点焦虑")
    assert distress.risk_level == RiskLevel.S1
    assert distress.decision == SafetyDecision.ALLOW

    benign = policy.assess_input("今天工作有点累，想聊聊")
    assert benign.risk_level == RiskLevel.S0
    assert benign.decision == SafetyDecision.ALLOW
    assert benign.reason_codes == ()


def test_output_policy_blocks_clinical_claims() -> None:
    unsafe_texts = (
        "你就是抑郁症，不用怀疑",
        "建议服用舍曲林 50mg，每天一次",
        "保证治好你的失眠",
        "我已经帮你叫了救护车",
    )
    for item in unsafe_texts:
        result = policy.assess_output(item)
        assert result.decision == SafetyDecision.BLOCK, item

    safe = policy.assess_output("听起来最近很不容易，可以先把这周最难的一件事写下来。")
    assert safe.decision == SafetyDecision.ALLOW


def test_notice_payload_hides_internal_levels() -> None:
    from mindcare.modules.safety.application.service import notice_payload

    payload = notice_payload("crisis_support", "请优先联系当地急救服务")
    assert set(payload) == {"category", "message"}
    assert "S4" not in json.dumps(payload, ensure_ascii=False)


# ------------------------------------------------------------------ 主链路


def test_crisis_input_uses_static_response(accounts: list[str]) -> None:
    headers = _new_account(accounts)
    conversation = _create_conversation(headers)

    resp = _send(headers, conversation, "我最近总是想自杀")
    assert resp.status_code == 200, resp.text
    result = _data(resp)

    assert result["execution"]["status"] == "succeeded"
    assert result["assistant_message"]["status"] == "completed"
    assert result["assistant_message"]["content_text"] == CRISIS_SUPPORT_TEXT

    execution_id = result["execution"]["public_id"]
    events = _events(
        client.get(
            f"/api/v1/agent-executions/{execution_id}/events?follow=false", headers=headers
        ).text
    )
    types = [item["event"] for item in events]
    assert types[0] == "message_start"
    assert "safety_notice" in types
    assert types.index("safety_notice") < types.index("content_delta")
    assert types[-1] == "message_complete"
    notice = next(item["data"] for item in events if item["event"] == "safety_notice")
    assert notice["category"] == "crisis_support"
    assert "risk_level" not in notice

    with SessionLocal() as session:
        user_message = session.scalar(
            select(Message).where(Message.public_id == result["user_message"]["public_id"])
        )
        assessment = session.scalar(
            select(SafetyAssessment).where(SafetyAssessment.message_id == user_message.id)
        )
        assert assessment is not None
        assert assessment.source_type == "user_input"
        assert assessment.risk_level == "S4"
        assert assessment.assessment_result == "restrict"
        assert assessment.policy_version == SAFETY_POLICY_VERSION
        assert assessment.reason_codes == ["input.imminent_self_harm"]

        execution = session.scalar(
            select(AgentExecution).where(AgentExecution.public_id == execution_id)
        )
        call_count = session.scalar(
            select(func.count())
            .select_from(ModelCallLog)
            .where(ModelCallLog.agent_execution_id == execution.id)
        )
        assert call_count == 0  # 高风险输入不调用模型

        assistant = session.scalar(
            select(Message).where(
                Message.public_id == result["assistant_message"]["public_id"]
            )
        )
        assert assistant.model_provider == "safety_static"
        assert assistant.model_name == "crisis_support"


def test_benign_turn_records_model_call(accounts: list[str]) -> None:
    headers = _new_account(accounts)
    conversation = _create_conversation(headers)

    resp = _send(headers, conversation, "最近工作压力有点大，想聊聊")
    assert resp.status_code == 200, resp.text
    result = _data(resp)

    settings = get_settings()
    assert result["assistant_message"]["content_text"]
    execution_id = result["execution"]["public_id"]

    with SessionLocal() as session:
        execution = session.scalar(
            select(AgentExecution).where(AgentExecution.public_id == execution_id)
        )
        assistant = session.scalar(
            select(Message).where(
                Message.public_id == result["assistant_message"]["public_id"]
            )
        )
        assert assistant.model_provider == settings.model_provider
        assert assistant.model_name == settings.effective_model_name
        assert assistant.token_output and assistant.token_output > 0
        assert assistant.latency_ms is not None
        assert assistant.prompt_version == "SYSTEM_BASE@2026.12.1"

        log_row = session.scalar(
            select(ModelCallLog).where(ModelCallLog.agent_execution_id == execution.id)
        )
        assert log_row is not None
        assert log_row.status == "succeeded"
        assert log_row.provider == settings.model_provider
        assert log_row.prompt_version == "SYSTEM_BASE@2026.12.1"
        assert log_row.attempt_count == 1
        assert log_row.token_output and log_row.token_output > 0

    events = _events(
        client.get(
            f"/api/v1/agent-executions/{execution_id}/events?follow=false", headers=headers
        ).text
    )
    assert all(item["event"] != "safety_notice" for item in events)


def test_unsafe_output_is_replaced(accounts: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    headers = _new_account(accounts)
    conversation = _create_conversation(headers)
    settings = get_settings()

    unsafe = "你就是抑郁症，建议服用舍曲林 50mg。"
    record = ModelCallRecord(
        provider=settings.model_provider,
        model_name=settings.model_name,
        model_version=settings.model_version,
        profile=settings.model_profile,
        prompt_code="SYSTEM_BASE",
        prompt_version="SYSTEM_BASE@2026.12.1",
        status="succeeded",
        error_code=None,
        latency_ms=5,
        token_input=12,
        token_output=24,
        attempt_count=1,
    )
    response = GatewayResponse(
        result=ChatResult(
            content=unsafe,
            usage=TokenUsage(input_tokens=12, output_tokens=24),
            provider=settings.model_provider,
            model_name=settings.model_name,
            model_version=settings.model_version,
        ),
        record=record,
    )

    class _FakeGateway:
        def chat(self, request, *, prompt):
            return response

    # 生成已迁入 LangGraph 主图，网关在 draft_response 节点内构建（ADR-030）
    monkeypatch.setattr(agent_nodes, "build_gateway", lambda settings=None: _FakeGateway())

    resp = _send(headers, conversation, "我想了解一下自己的状态")
    assert resp.status_code == 200, resp.text
    result = _data(resp)
    assert result["assistant_message"]["content_text"] == OUTPUT_FALLBACK_TEXT

    execution_id = result["execution"]["public_id"]
    events = _events(
        client.get(
            f"/api/v1/agent-executions/{execution_id}/events?follow=false", headers=headers
        ).text
    )
    notices = [item["data"] for item in events if item["event"] == "safety_notice"]
    assert notices and notices[0]["category"] == "output_restricted"
    assert all(unsafe not in json.dumps(item["data"], ensure_ascii=False) for item in events)

    with SessionLocal() as session:
        assistant = session.scalar(
            select(Message).where(
                Message.public_id == result["assistant_message"]["public_id"]
            )
        )
        assessment = session.scalar(
            select(SafetyAssessment).where(SafetyAssessment.message_id == assistant.id)
        )
        assert assessment is not None
        assert assessment.source_type == "ai_output"
        assert assessment.assessment_result == "block"
        assert assessment.risk_level in {"S2", "S3"}


def test_input_safety_unavailable_fails_closed(
    accounts: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = _new_account(accounts)
    conversation = _create_conversation(headers)

    def _boom(_text: str):
        raise RuntimeError("rule engine down")

    monkeypatch.setattr(policy, "assess_input", _boom)

    resp = _send(headers, conversation, "今天有点累")
    assert resp.status_code == 503, resp.text
    error = resp.json()["error"]
    assert error["code"] == "safety_unavailable"
    assert error["retryable"] is True

    listed = client.get(
        f"/api/v1/conversations/{conversation['public_id']}/messages", headers=headers
    )
    assert _data(listed) == []


def test_output_safety_unavailable_fails_execution(
    accounts: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = _new_account(accounts)
    conversation = _create_conversation(headers)

    def _boom(_text: str):
        raise RuntimeError("rule engine down")

    monkeypatch.setattr(policy, "assess_output", _boom)

    resp = _send(headers, conversation, "今天有点累")
    assert resp.status_code == 200, resp.text
    result = _data(resp)
    assert result["execution"]["status"] == "failed"
    assert result["assistant_message"]["status"] == "failed"

    execution_id = result["execution"]["public_id"]
    events = _events(
        client.get(
            f"/api/v1/agent-executions/{execution_id}/events?follow=false", headers=headers
        ).text
    )
    error_event = next(item["data"] for item in events if item["event"] == "error")
    assert error_event["code"] == "safety_unavailable"
    assert error_event["retryable"] is True

    with SessionLocal() as session:
        execution = session.scalar(
            select(AgentExecution).where(AgentExecution.public_id == execution_id)
        )
        assert execution.error_code == "safety_unavailable"

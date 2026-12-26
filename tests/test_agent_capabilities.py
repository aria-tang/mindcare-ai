"""阶段 5：受控能力 / HITL / 节点级预算与追踪测试。

覆盖：
  - State 最小化：字段白名单与凭据禁用键；
  - 节点追踪：耗时、状态、失败原因与上限；
  - 门禁纯函数：能力白名单、参数脱敏与校验、Safety 优先、重试/超时预算；
  - 端到端：Growth 能力先暂停待确认，确认后落库、拒绝后不落库、重复提交幂等；
  - 主动关怀子图：节点追踪与统计返回。

MySQL 不可用的用例自动跳过。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from apps.api.main import app
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select, text

from mindcare.agent_runtime import guards, hitl
from mindcare.agent_runtime.capabilities import (
    capability_guard,
    route_after_decision,
    route_after_guard,
    route_after_propose,
)
from mindcare.agent_runtime.care_graph import run_care_dispatch
from mindcare.agent_runtime.graph import build_main_graph
from mindcare.agent_runtime.routing import route_after_plan_intent
from mindcare.agent_runtime.state import (
    ALLOWED_STATE_KEYS,
    FORBIDDEN_STATE_KEYS,
    MAX_TRACES,
    AgentState,
    merge_traces,
)
from mindcare.agent_runtime.telemetry import trace_nodes, traced
from mindcare.infrastructure.db.session import SessionLocal, engine
from mindcare.modules.conversation.domain.enums import PendingActionStatus
from mindcare.modules.conversation.infrastructure.models import (
    AgentExecution,
    Conversation,
    PendingAction,
)
from mindcare.modules.growth.infrastructure.models import GrowthGoal
from mindcare.modules.identity.infrastructure.models import User, UserIdentity
from mindcare.shared.utils.ids import new_uuid

client = TestClient(app)


def _infra_ready() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001
        return False


def _data(resp):
    body = resp.json()
    assert "meta" in body, body
    return body.get("data")


# ---------------------------------------------------------------- State 最小化


def test_state_allowlist_matches_declaration() -> None:
    """State 字段全部登记在 ALLOWED_STATE_KEYS，新增字段必须显式评审。"""
    assert ALLOWED_STATE_KEYS == frozenset(AgentState.__annotations__)


def test_state_declaration_has_no_credentials_or_prompt_dump() -> None:
    """State 声明中不允许出现凭据、完整 Prompt 或原始文件内容字段。"""
    assert not (ALLOWED_STATE_KEYS & FORBIDDEN_STATE_KEYS)


def test_merge_traces_is_bounded() -> None:
    """节点追踪追加后截断，保留最新的 MAX_TRACES 条。"""
    left = [{"node": f"n{index}"} for index in range(MAX_TRACES)]
    merged = merge_traces(left, [{"node": "last"}])
    assert len(merged) == MAX_TRACES
    assert merged[-1] == {"node": "last"}
    assert merged[0] == left[1]


# ---------------------------------------------------------------- 节点追踪


def test_traced_records_latency_and_custom_status() -> None:
    """装饰器记录节点名、分支、耗时与降级原因。"""

    @traced("demo_node", branch="test")
    def node(state: dict) -> dict:
        return {"_trace_status": "blocked", "_trace_reason": "demo_reason", "value": 1}

    update = node({"execution_public_id": "exec-demo"})
    assert update["value"] == 1
    assert "_trace_status" not in update
    entry = update["node_traces"][0]
    assert entry["node"] == "demo_node"
    assert entry["branch"] == "test"
    assert entry["status"] == "blocked"
    assert entry["reason"] == "demo_reason"
    assert entry["latency_ms"] >= 0


def test_traced_reraises_and_keeps_state_clean() -> None:
    """节点异常必须原样抛出（fail-closed），不得伪造追踪成功。"""

    @traced("boom")
    def node(state: dict) -> dict:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        node({})


# ---------------------------------------------------------------- 门禁


def test_resolve_spec_rejects_unknown_capability() -> None:
    """能力名必须在白名单内，模型/客户端自定义名称一律拒绝。"""
    assert guards.resolve_spec("growth").action_type == "growth.create_goal"
    with pytest.raises(guards.CapabilityNotAllowed):
        guards.resolve_spec("admin.delete_user")


def test_sanitize_params_rejects_credentials_and_truncates() -> None:
    """凭据类参数直接拒绝；长文本截断为短摘要。"""
    with pytest.raises(guards.CapabilityInputInvalid):
        guards.sanitize_params({"token": "abc"})
    cleaned = guards.sanitize_params({"title": "x" * 400})
    assert len(cleaned["title"]) == guards.MAX_PARAM_VALUE_LENGTH


def test_validate_params_enforces_required_and_allowed_fields() -> None:
    """字段白名单与长度上限在门禁阶段拦截；growth 标题允许缺省。"""
    spec = guards.resolve_spec("growth")
    assert guards.validate_params(spec, {"title": "每天散步"})["title"] == "每天散步"
    # 标题可由 capability_propose 从用户原话规则式解析，因此门禁不作为必填拦截
    assert guards.validate_params(spec, {}) == {}
    with pytest.raises(guards.CapabilityInputInvalid):
        guards.validate_params(spec, {"title": "ok", "user_id": 1})
    with pytest.raises(guards.CapabilityInputInvalid):
        guards.validate_params(spec, {"title": "x" * 200})


def test_capability_guard_blocks_restricted_turn() -> None:
    """Safety 优先：受限回合不进入确认流程，直接 blocked。"""
    update = capability_guard(
        {
            "restricted": True,
            "requested_capabilities": ["growth"],
            "capability_params": {"title": "每天散步"},
        }
    )
    assert update["capability_result"]["outcome"] == "blocked"
    assert update["capability_result"]["code"] == "capability_safety_blocked"
    assert update["node_traces"][0]["status"] == "blocked"
    assert route_after_guard(update) == "capability_done"


def test_capability_guard_blocks_unknown_capability() -> None:
    """未知能力即使在图内被注入也会被门禁拦截。"""
    update = capability_guard(
        {"restricted": False, "requested_capabilities": ["shell"], "capability_params": {}}
    )
    assert update["capability_result"]["code"] == "capability_not_allowed"


def test_routing_helpers_cover_capability_branches() -> None:
    """路由只返回静态白名单节点，确认/拒绝分别进入执行与跳过。"""
    assert route_after_plan_intent({"requested_capabilities": ["growth"]}) == "capability_guard"
    assert route_after_plan_intent({"requested_capabilities": ["shell"]}) == ["merge_results"]
    assert (
        route_after_propose({"capability_result": {"outcome": "awaiting_confirmation"}})
        == "capability_await"
    )
    assert route_after_propose({"capability_result": {"outcome": "blocked"}}) == "capability_done"
    assert route_after_decision({"hitl_decision": "approve"}) == "capability_execute"
    assert route_after_decision({"hitl_decision": "reject"}) == "capability_skip"


def test_run_with_budget_retries_then_succeeds() -> None:
    """可重试故障在预算内重试，最终返回成功结果与尝试次数。"""
    calls = {"count": 0}

    def flaky() -> str:
        calls["count"] += 1
        if calls["count"] < 2:
            raise TimeoutError("temporary")
        return "ok"

    result, attempts = guards.run_with_budget(
        flaky, attempts=2, timeout_seconds=1.0, backoff_seconds=0.0, retry_on=(TimeoutError,)
    )
    assert (result, attempts) == ("ok", 2)


def test_run_with_budget_raises_after_budget_exhausted() -> None:
    """超出时间预算必须抛 CapabilityTimeout，调用方不得继续提交副作用。"""

    def slow() -> None:
        raise TimeoutError("always")

    with pytest.raises(guards.CapabilityTimeout):
        guards.run_with_budget(
            slow, attempts=1, timeout_seconds=0.0, backoff_seconds=0.0, retry_on=(TimeoutError,)
        )


def test_hitl_idempotency_key_is_stable() -> None:
    """同一线程同一动作的幂等键稳定，重复暂停不会产生多条记录。"""
    first = hitl.idempotency_key("thread-1", "growth", "growth.create_goal")
    second = hitl.idempotency_key("thread-1", "growth", "growth.create_goal")
    assert first == second
    assert first.startswith("hitl:thread-1:growth:")


# ---------------------------------------------------------------- 端到端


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


def _register(accounts: list[str]) -> tuple[dict, str]:
    identifier = f"138{new_uuid()[-12:].replace('-', '')[:8]}"
    accounts.append(identifier)
    resp = client.post(
        "/api/v1/auth/register",
        json={"identifier": identifier, "password": "Str0ng!Passw0rd"},
    )
    assert resp.status_code == 201, resp.text
    headers = {"Authorization": f"Bearer {_data(resp)['access_token']}"}
    return headers, identifier


def _start_conversation(headers: dict) -> str:
    conversation = _data(
        client.post(
            "/api/v1/conversations",
            headers={**headers, "Idempotency-Key": str(new_uuid())},
            json={"title": "阶段 5 受控能力"},
        )
    )
    return conversation["public_id"]


def _send_growth(headers: dict, conversation_id: str, title: str) -> dict:
    sent = client.post(
        f"/api/v1/conversations/{conversation_id}/messages",
        headers={**headers, "Idempotency-Key": str(new_uuid())},
        json={
            "content": "帮我建一个成长目标",
            "response_mode": "sync",
            "capability_request": {"capabilities": ["growth"], "params": {"title": title}},
        },
    )
    assert sent.status_code == 200, sent.text
    return _data(sent)


def _pending_row(execution_public_id: str) -> PendingAction | None:
    with SessionLocal() as session:
        execution_id = session.scalar(
            select(AgentExecution.id).where(AgentExecution.public_id == execution_public_id)
        )
        if execution_id is None:
            return None
        return session.scalar(
            select(PendingAction)
            .where(PendingAction.execution_id == execution_id)
            .order_by(PendingAction.id.desc())
        )


@pytest.mark.skipif(not _infra_ready(), reason="MySQL 未就绪，跳过 HITL 端到端测试")
def test_growth_capability_pauses_then_executes_on_approval(accounts: list[str]) -> None:
    """确认前不落库；确认后才创建目标，且重复确认幂等。"""
    headers, _ = _register(accounts)
    conversation_id = _start_conversation(headers)
    title = "每天散步 20 分钟"

    result = _send_growth(headers, conversation_id, title)
    execution_id = result["execution"]["public_id"]

    with SessionLocal() as session:
        goals = session.scalars(select(GrowthGoal).where(GrowthGoal.title == title)).all()
        assert goals == []
        action = session.scalar(
            select(PendingAction).where(PendingAction.capability == "growth").order_by(
                PendingAction.id.desc()
            )
        )
        assert action is not None
        assert action.status == PendingActionStatus.PENDING
        assert action.prompt_text
        action_public_id = action.public_id
        # 记录只保存脱敏参数，不含对话原文
        assert "帮我建一个成长目标" not in (action.prompt_text or "")

    approve = client.post(
        f"/api/v1/agent-executions/{execution_id}/pending-actions/{action_public_id}/decide",
        headers=headers,
        json={"decision": "approve"},
    )
    assert approve.status_code == 200, approve.text
    body = approve.json()
    payload = body.get("data", body)
    assert payload["status"] == "executed"
    assert payload["result"]["title"] == title

    # 确认后模型回复必须回写到助手消息（中断轮只有确认卡片，无正文）
    messages = _data(
        client.get(f"/api/v1/conversations/{conversation_id}/messages", headers=headers)
    )
    assert any(
        item["role"] == "assistant" and item["content_text"].strip() for item in messages
    )

    with SessionLocal() as session:
        goals = session.scalars(select(GrowthGoal).where(GrowthGoal.title == title)).all()
        assert len(goals) == 1
        stored = session.scalar(
            select(PendingAction).where(PendingAction.public_id == action_public_id)
        )
        assert stored is not None
        assert stored.status == PendingActionStatus.EXECUTED

    # 幂等：再次确认返回既有结果，不重复创建
    again = client.post(
        f"/api/v1/agent-executions/{execution_id}/pending-actions/{action_public_id}/decide",
        headers=headers,
        json={"decision": "approve"},
    )
    assert again.status_code == 200, again.text
    with SessionLocal() as session:
        assert len(session.scalars(select(GrowthGoal).where(GrowthGoal.title == title)).all()) == 1


@pytest.mark.skipif(not _infra_ready(), reason="MySQL 未就绪，跳过 HITL 标题解析测试")
def test_growth_capability_parses_title_from_conversation(accounts: list[str]) -> None:
    """未显式传 title 时从用户原话解析标题，不编造目标。"""
    headers, _ = _register(accounts)
    conversation_id = _start_conversation(headers)

    sent = client.post(
        f"/api/v1/conversations/{conversation_id}/messages",
        headers={**headers, "Idempotency-Key": str(new_uuid())},
        json={
            "content": "我想养成每天散步的习惯",
            "response_mode": "sync",
            "capability_request": {"capabilities": ["growth"], "params": {}},
        },
    )
    assert sent.status_code == 200, sent.text
    execution_id = _data(sent)["execution"]["public_id"]

    action = _pending_row(execution_id)
    assert action is not None
    assert action.status == PendingActionStatus.PENDING
    assert action.payload_json["title"] == "我想养成每天散步的习惯"


@pytest.mark.skipif(not _infra_ready(), reason="MySQL 未就绪，跳过 HITL 拒绝测试")
def test_growth_capability_reject_creates_no_goal(accounts: list[str]) -> None:
    """拒绝：动作状态置 rejected，且不产生任何业务记录。"""
    headers, _ = _register(accounts)
    conversation_id = _start_conversation(headers)
    title = "拒绝后不应存在"

    result = _send_growth(headers, conversation_id, title)
    execution_id = result["execution"]["public_id"]
    with SessionLocal() as session:
        action = session.scalar(
            select(PendingAction).where(PendingAction.capability == "growth").order_by(
                PendingAction.id.desc()
            )
        )
        assert action is not None
        action_public_id = action.public_id

    reject = client.post(
        f"/api/v1/agent-executions/{execution_id}/pending-actions/{action_public_id}/decide",
        headers=headers,
        json={"decision": "reject"},
    )
    assert reject.status_code == 200, reject.text
    body = reject.json()
    payload = body.get("data", body)
    assert payload["status"] == "rejected"

    with SessionLocal() as session:
        assert session.scalars(select(GrowthGoal).where(GrowthGoal.title == title)).all() == []


@pytest.mark.skipif(not _infra_ready(), reason="MySQL 未就绪，跳过超时测试")
def test_expired_pending_action_is_not_executed(accounts: list[str]) -> None:
    """超时未决动作置 expired，且确认接口不会执行业务动作。"""
    headers, _ = _register(accounts)
    conversation_id = _start_conversation(headers)
    title = "超时后不应执行"

    result = _send_growth(headers, conversation_id, title)
    execution_id = result["execution"]["public_id"]
    with SessionLocal() as session:
        action = session.scalar(
            select(PendingAction).where(PendingAction.capability == "growth").order_by(
                PendingAction.id.desc()
            )
        )
        assert action is not None
        action_public_id = action.public_id
        action.expires_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1)
        session.commit()

    approve = client.post(
        f"/api/v1/agent-executions/{execution_id}/pending-actions/{action_public_id}/decide",
        headers=headers,
        json={"decision": "approve"},
    )
    assert approve.status_code == 200, approve.text
    body = approve.json()
    payload = body.get("data", body)
    assert payload["status"] == "expired"
    with SessionLocal() as session:
        assert session.scalars(select(GrowthGoal).where(GrowthGoal.title == title)).all() == []


@pytest.mark.skipif(not _infra_ready(), reason="MySQL 未就绪，跳过节点追踪测试")
def test_replay_produces_identical_node_trace(accounts: list[str]) -> None:
    """同一初始 State 跑两次，节点追踪序列完全一致（可回放）。"""
    headers, identifier = _register(accounts)
    conversation_public_id = _start_conversation(headers)
    with SessionLocal() as session:
        identity = session.scalar(
            select(UserIdentity).where(UserIdentity.identifier == identifier)
        )
        assert identity is not None
        user_id = identity.user_id
        conversation_id = session.scalar(
            select(Conversation.id).where(
                Conversation.public_id == conversation_public_id
            )
        )
        assert conversation_id is not None

    graph = build_main_graph(InMemorySaver())
    base = {
        "user_id": user_id,
        "conversation_id": conversation_id,
        "message_id": None,
        "assistant_message_id": None,
        "execution_id": 1,
        "execution_public_id": "replay-demo",
        "thread_id": "replay-thread",
        "trace_id": "trace-demo",
        "request_id": "trace-demo",
        "locale": "zh-CN",
        "timezone": "Asia/Shanghai",
        "user_message": "你好",
        "restricted": False,
        "warnings": [],
        "node_traces": [],
        "status": "running",
    }
    first = graph.invoke(base, config={"configurable": {"thread_id": "replay-1"}})
    second = graph.invoke(base, config={"configurable": {"thread_id": "replay-2"}})
    assert trace_nodes(first) == trace_nodes(second)
    assert trace_nodes(first)[0] == "input_safety"
    assert "output_safety" in trace_nodes(first)
    assert all(item["latency_ms"] >= 0 for item in first["node_traces"])


@pytest.mark.skipif(not _infra_ready(), reason="MySQL 未就绪，跳过关怀子图测试")
def test_care_subgraph_records_node_traces() -> None:
    """主动关怀批次经过受控子图，返回统计与节点追踪。"""
    result = run_care_dispatch()
    assert "stats" in result
    nodes = [item["node"] for item in result["node_traces"]]
    assert nodes[0] == "care_batch_guard"
    assert "care_summarize" in nodes

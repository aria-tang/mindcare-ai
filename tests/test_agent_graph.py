"""LangGraph 主图测试（V2.3 第十五部分 / §15.13）。

覆盖：
  - 条件边只路由到静态白名单节点，零能力时直接汇合；
  - 并行分支告警 reducer 有上限，汇合结果确定；
  - 主图节点集合与文档节点清单一致；
  - Checkpointer 后端选择（memory 显式配置、Redis 可用时的读写）；
  - 端到端：执行记录写入 thread_id，Checkpoint 与业务状态并存。

MySQL 不可用的用例自动跳过。
"""

from __future__ import annotations

import pytest
from apps.api.main import app
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select, text

from mindcare.agent_runtime import checkpointer as checkpointer_module
from mindcare.agent_runtime.graph import GRAPH_VERSION, build_main_graph
from mindcare.agent_runtime.routing import route_after_input_safety, select_capabilities
from mindcare.agent_runtime.state import MAX_WARNINGS, merge_warnings
from mindcare.ai.gateway import ModelGateway
from mindcare.ai.providers.base import (
    ChatProvider,
    ChatRequest,
    ChatResult,
    ProviderCapabilities,
    TokenUsage,
)
from mindcare.core.config import get_settings
from mindcare.infrastructure.db.session import SessionLocal, engine
from mindcare.modules.conversation.domain.enums import ExecutionStatus
from mindcare.modules.conversation.infrastructure.models import AgentExecution
from mindcare.modules.identity.infrastructure.models import User, UserIdentity
from mindcare.shared.utils.ids import new_uuid


def _infra_ready() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001
        return False


client = TestClient(app)


def _data(resp):
    body = resp.json()
    assert "meta" in body, body
    return body.get("data")


# ---------------------------------------------------------------- 纯函数


def test_route_after_input_safety_covers_both_branches() -> None:
    """Input Safety 命中限制走静态支持分支，其余进入常规流程。"""
    assert route_after_input_safety({"restricted": True}) == "safety_response"  # type: ignore[typeddict-item]
    assert route_after_input_safety({"restricted": False}) == "assemble_context"  # type: ignore[typeddict-item]


def test_select_capabilities_only_returns_whitelisted_nodes() -> None:
    """条件边只允许白名单节点；未知能力被忽略，零分支直接汇合。"""
    assert select_capabilities({"selected_capabilities": ["memory", "rag"]}) == [  # type: ignore[typeddict-item]
        "memory_retrieval",
        "rag_retrieval",
    ]
    assert select_capabilities({"selected_capabilities": ["memory", "growth"]}) == [  # type: ignore[typeddict-item]
        "memory_retrieval"
    ]
    assert select_capabilities({"selected_capabilities": []}) == ["merge_results"]  # type: ignore[typeddict-item]
    assert select_capabilities({}) == ["merge_results"]  # type: ignore[typeddict-item]


def test_merge_warnings_is_bounded_and_ordered() -> None:
    """并行分支告警追加后截断，保留最新的 MAX_WARNINGS 条。"""
    left = [{"code": "a", "index": index} for index in range(MAX_WARNINGS)]
    merged = merge_warnings(left, [{"code": "b", "index": 0}])
    assert len(merged) == MAX_WARNINGS
    assert merged[-1] == {"code": "b", "index": 0}
    assert merged[0] == left[1]


def test_main_graph_contains_documented_nodes() -> None:
    """主图节点清单与 §15.2.2 对齐（含阶段 5 的受控能力与 HITL 节点）。"""
    nodes = set(build_main_graph().get_graph().nodes)
    assert {
        "input_safety",
        "assemble_context",
        "plan_intent",
        "memory_retrieval",
        "rag_retrieval",
        "merge_results",
        "draft_response",
        "output_safety",
        "safety_response",
        "capability_guard",
        "capability_await",
        "capability_execute",
    } <= nodes


# ---------------------------------------------------------------- Checkpointer


def test_checkpointer_memory_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    """显式配置 memory 时使用进程内实现（仅开发/测试）。"""
    settings = get_settings()
    monkeypatch.setattr(settings, "checkpoint_backend", "memory")
    checkpointer_module.reset_checkpointer()
    try:
        assert isinstance(checkpointer_module.build_checkpointer(), InMemorySaver)
    finally:
        checkpointer_module.reset_checkpointer()


def test_checkpointer_redis_backend_or_dev_fallback() -> None:
    """默认后端可构建；Redis 缺少模块时开发环境降级为内存实现。"""
    checkpointer_module.reset_checkpointer()
    saver = checkpointer_module.get_checkpointer()
    backend = type(saver).__name__
    assert backend in {"RedisSaver", "InMemorySaver"}
    if get_settings().is_production:
        assert backend == "RedisSaver"


def test_thread_id_is_server_generated_uuid() -> None:
    """thread_id 由服务端生成，长度固定且两次调用不相同。"""
    first = checkpointer_module.new_thread_id()
    second = checkpointer_module.new_thread_id()
    assert len(first) == 36
    assert first != second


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


@pytest.mark.skipif(not _infra_ready(), reason="MySQL 未就绪，跳过主图端到端测试")
def test_execution_records_thread_and_checkpoint(accounts: list[str]) -> None:
    """一次普通对话：执行记录带 thread_id，Redis Checkpoint 与业务状态并存。"""
    identifier = f"136{new_uuid()[-12:].replace('-', '')[:8]}"
    accounts.append(identifier)
    resp = client.post(
        "/api/v1/auth/register",
        json={"identifier": identifier, "password": "Str0ng!Passw0rd"},
    )
    assert resp.status_code == 201, resp.text
    headers = {"Authorization": f"Bearer {_data(resp)['access_token']}"}

    conversation = _data(
        client.post(
            "/api/v1/conversations",
            headers={**headers, "Idempotency-Key": str(new_uuid())},
            json={"title": "主图测试"},
        )
    )
    sent = client.post(
        f"/api/v1/conversations/{conversation['public_id']}/messages",
        headers={**headers, "Idempotency-Key": str(new_uuid())},
        json={"content": "最近总是睡不好，有什么可以做的吗", "response_mode": "sync"},
    )
    assert sent.status_code == 200, sent.text
    result = _data(sent)
    assert result["execution"]["status"] == "succeeded"

    with SessionLocal() as session:
        execution = session.scalar(
            select(AgentExecution).where(
                AgentExecution.public_id == result["execution"]["public_id"]
            )
        )
        assert execution is not None
        assert execution.status == ExecutionStatus.SUCCEEDED
        assert execution.graph_version == GRAPH_VERSION
        assert execution.thread_id is not None
        assert len(execution.thread_id) == 36
        thread_id = execution.thread_id

    saver = checkpointer_module.get_checkpointer()
    snapshot = saver.get_tuple({"configurable": {"thread_id": thread_id}})
    assert snapshot is not None
    # Checkpoint 只保存图状态；业务状态仍以 MySQL 为准（§15.7.1）
    assert snapshot.checkpoint["channel_values"]["status"] == "succeeded"
    assert (snapshot.checkpoint["channel_values"].get("safe_response") or {}).get("text")


class _RecordingProvider(ChatProvider):
    """记录发给模型的完整消息序列，用于验证多轮上下文注入。"""

    name = "record"
    model_name = "record-v1"
    model_version = "test"

    def __init__(self) -> None:
        self.requests: list[ChatRequest] = []

    @classmethod
    def from_settings(cls, settings) -> _RecordingProvider:  # noqa: ANN001
        return cls()

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities()

    def chat(self, request: ChatRequest, *, timeout_seconds: float) -> ChatResult:
        self.requests.append(request)
        return ChatResult(
            content="我在听，你愿意多说一点吗？",
            usage=TokenUsage(input_tokens=10, output_tokens=6),
            provider=self.name,
            model_name=self.model_name,
            model_version=self.model_version,
        )


@pytest.mark.skipif(not _infra_ready(), reason="MySQL 未就绪，跳过多轮上下文测试")
def test_multi_turn_history_is_sent_to_model(
    accounts: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """第二轮请求必须携带第一轮的用户消息与助手回复（ADR-0014）。"""
    provider = _RecordingProvider()
    gateway = ModelGateway(
        provider,
        profile="conversation_default",
        timeout_seconds=5,
        max_attempts=1,
        backoff_seconds=0,
    )
    monkeypatch.setattr("mindcare.agent_runtime.nodes.build_gateway", lambda _settings=None: gateway)

    identifier = f"137{new_uuid()[-12:].replace('-', '')[:8]}"
    accounts.append(identifier)
    resp = client.post(
        "/api/v1/auth/register",
        json={"identifier": identifier, "password": "Str0ng!Passw0rd"},
    )
    assert resp.status_code == 201, resp.text
    headers = {"Authorization": f"Bearer {_data(resp)['access_token']}"}

    conversation = _data(
        client.post(
            "/api/v1/conversations",
            headers={**headers, "Idempotency-Key": str(new_uuid())},
            json={"title": "多轮上下文"},
        )
    )
    first_text = "最近工作压力很大，每天都觉得很累"
    second_text = "还是睡不着，早上起来更累了"
    for content_text in (first_text, second_text):
        sent = client.post(
            f"/api/v1/conversations/{conversation['public_id']}/messages",
            headers={**headers, "Idempotency-Key": str(new_uuid())},
            json={"content": content_text, "response_mode": "sync"},
        )
        assert sent.status_code == 200, sent.text
        assert _data(sent)["execution"]["status"] == "succeeded"

    assert len(provider.requests) == 2
    second = provider.requests[1]
    roles = [message.role for message in second.messages]
    contents = [message.content for message in second.messages]

    assert roles[0] == "system"
    assert first_text in contents
    assert "我在听，你愿意多说一点吗？" in contents
    assert contents[-1] == second_text
    # 当前回合的用户消息只出现一次（不重复注入历史）
    assert contents.count(second_text) == 1

"""Phase 1 测试：真实模型 Provider（DeepSeek / OpenAI-compatible）与装配约束。

覆盖：
  - 请求/响应协议映射（模型名、消息、stream=false、Token 用量）；
  - HTTP 状态与传输异常的错误分类，以及可重试性；
  - 错误文本不包含用户原文、Prompt 或凭证；
  - 凭证缺失时装配显式失败（不回退 stub）。
"""

from __future__ import annotations

import urllib.error

import pytest

from mindcare.ai.gateway import ModelCallError, ModelConfigurationError, ModelGateway, build_gateway
from mindcare.ai.prompts import PromptCode, get_prompt
from mindcare.ai.providers.base import (
    ChatMessage,
    ChatRequest,
    ProviderError,
    ProviderErrorClass,
    TokenUsage,
)
from mindcare.ai.providers.deepseek import DeepSeekChatProvider, _classify_status, _http_post_json
from mindcare.core.config import Settings

PROMPT = get_prompt(PromptCode.SYSTEM_BASE)
USER_TEXT = "我最近工作压力很大，晚上总是睡不着"
REQUEST = ChatRequest(messages=(ChatMessage(role="user", content=USER_TEXT),))


def _provider(transport, *, model_name: str = "deepseek-chat") -> DeepSeekChatProvider:
    return DeepSeekChatProvider(
        api_key="test-key-not-real",
        base_url="https://api.example.com/v1",
        model_name=model_name,
        model_version="2026.12",
        transport=transport,
    )


def _ok_payload(content: str = "我听到你说的了，我们先从今晚的睡眠说起。") -> dict:
    return {
        "id": "chatcmpl-test",
        "model": "deepseek-chat",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": 42, "completion_tokens": 17, "total_tokens": 59},
    }


# ---------------------------------------------------------------- 协议映射


def test_request_and_response_mapping() -> None:
    captured: dict = {}

    def transport(url, payload, headers, timeout_seconds):
        captured.update(url=url, payload=payload, headers=headers, timeout=timeout_seconds)
        return _ok_payload()

    result = _provider(transport).chat(REQUEST, timeout_seconds=7.5)

    assert captured["url"] == "https://api.example.com/v1/chat/completions"
    assert captured["payload"]["model"] == "deepseek-chat"
    assert captured["payload"]["stream"] is False
    assert captured["payload"]["messages"] == [{"role": "user", "content": USER_TEXT}]
    assert captured["headers"]["Authorization"].startswith("Bearer ")
    assert captured["timeout"] == 7.5

    assert result.content.startswith("我听到")
    assert result.provider == "deepseek"
    assert result.model_name == "deepseek-chat"
    assert result.usage == TokenUsage(input_tokens=42, output_tokens=17)


def test_usage_is_estimated_when_provider_omits_it() -> None:
    payload = _ok_payload()
    payload.pop("usage")
    result = _provider(lambda *_: payload).chat(REQUEST, timeout_seconds=5)

    assert result.usage.input_tokens > 0
    assert result.usage.output_tokens > 0


def test_empty_content_is_bad_response() -> None:
    with pytest.raises(ProviderError) as excinfo:
        _provider(lambda *_: _ok_payload(content="   ")).chat(REQUEST, timeout_seconds=5)
    assert excinfo.value.error_class is ProviderErrorClass.BAD_RESPONSE


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"choices": []},
        {"choices": [{"message": {"content": 1}}]},
        {"choices": ["bad"]},
    ],
)
def test_malformed_payload_is_bad_response(payload: dict) -> None:
    with pytest.raises(ProviderError) as excinfo:
        _provider(lambda *_: payload).chat(REQUEST, timeout_seconds=5)
    assert excinfo.value.error_class is ProviderErrorClass.BAD_RESPONSE


# ---------------------------------------------------------------- 错误分类


@pytest.mark.parametrize(
    ("status", "expected", "retryable"),
    [
        (401, ProviderErrorClass.AUTH, False),
        (403, ProviderErrorClass.AUTH, False),
        (429, ProviderErrorClass.RATE_LIMITED, True),
        (400, ProviderErrorClass.BAD_REQUEST, False),
        (503, ProviderErrorClass.UNAVAILABLE, True),
    ],
)
def test_status_classification(status: int, expected: ProviderErrorClass, retryable: bool) -> None:
    error = ProviderError(_classify_status(status))
    assert error.error_class is expected
    assert error.retryable is retryable


def test_http_error_does_not_leak_response_body(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_urlopen(request, timeout):  # noqa: ANN001
        raise urllib.error.HTTPError(
            url="https://api.example.com/v1/chat/completions",
            code=401,
            msg="Unauthorized",
            hdrs=None,
            fp=None,
        )

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    with pytest.raises(ProviderError) as excinfo:
        _http_post_json("https://api.example.com/v1/chat/completions", {}, {}, 3)

    assert excinfo.value.error_class is ProviderErrorClass.AUTH
    assert "http_status=401" in str(excinfo.value)
    assert USER_TEXT not in str(excinfo.value)


def test_socket_timeout_is_classified_as_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_urlopen(request, timeout):  # noqa: ANN001
        raise urllib.error.URLError(TimeoutError("timed out"))

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    with pytest.raises(ProviderError) as excinfo:
        _http_post_json("https://api.example.com/v1/chat/completions", {}, {}, 3)

    assert excinfo.value.error_class is ProviderErrorClass.TIMEOUT
    assert excinfo.value.retryable is True


def test_connection_failure_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_urlopen(request, timeout):  # noqa: ANN001
        raise urllib.error.URLError(ConnectionRefusedError("refused"))

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    with pytest.raises(ProviderError) as excinfo:
        _http_post_json("https://api.example.com/v1/chat/completions", {}, {}, 3)

    assert excinfo.value.error_class is ProviderErrorClass.UNAVAILABLE


# ---------------------------------------------------------------- Gateway 装配


def test_build_gateway_requires_deepseek_credential() -> None:
    with pytest.raises(ModelConfigurationError):
        build_gateway(
            Settings(
                model_provider="deepseek",
                deepseek_api_key="",
                model_name="",
            )
        )


def test_build_gateway_uses_provider_default_model_name() -> None:
    gateway = build_gateway(
        Settings(
            model_provider="deepseek",
            deepseek_api_key="test-key-not-real",
            model_name="",
            deepseek_model="deepseek-chat",
        )
    )
    assert gateway.provider.name == "deepseek"
    assert gateway.provider.model_name == "deepseek-chat"


def test_gateway_retries_rate_limited_once() -> None:
    calls = {"count": 0}

    def transport(url, payload, headers, timeout_seconds):
        calls["count"] += 1
        if calls["count"] == 1:
            raise ProviderError(ProviderErrorClass.RATE_LIMITED, "http_status=429")
        return _ok_payload()

    gateway = ModelGateway(
        _provider(transport),
        profile="conversation_default",
        timeout_seconds=5,
        max_attempts=2,
        backoff_seconds=0,
    )
    response = gateway.chat(REQUEST, prompt=PROMPT)

    assert calls["count"] == 2
    assert response.record.status == "succeeded"
    assert response.record.attempt_count == 2
    assert response.record.provider == "deepseek"


def test_gateway_auth_failure_is_not_retried() -> None:
    calls = {"count": 0}

    def transport(url, payload, headers, timeout_seconds):
        calls["count"] += 1
        raise ProviderError(ProviderErrorClass.AUTH, "http_status=401")

    gateway = ModelGateway(
        _provider(transport),
        profile="conversation_default",
        timeout_seconds=5,
        max_attempts=3,
        backoff_seconds=0,
    )
    with pytest.raises(ModelCallError) as excinfo:
        gateway.chat(REQUEST, prompt=PROMPT)

    assert calls["count"] == 1
    assert excinfo.value.code == "model_auth_error"
    assert excinfo.value.retryable is False
    assert USER_TEXT not in str(excinfo.value)

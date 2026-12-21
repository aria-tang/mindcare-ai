"""Step 7 测试：Model Gateway（Provider 协议、超时、重试、错误分类、Prompt 版本）。"""

from __future__ import annotations

import time

import pytest

from mindcare.ai.gateway import (
    ModelCallError,
    ModelConfigurationError,
    ModelGateway,
    build_gateway,
)
from mindcare.ai.prompts import PromptCode, get_prompt, list_prompts
from mindcare.ai.providers.base import (
    ChatMessage,
    ChatProvider,
    ChatRequest,
    ChatResult,
    ProviderCapabilities,
    ProviderError,
    ProviderErrorClass,
    TokenUsage,
)
from mindcare.core.config import Settings

PROMPT = get_prompt(PromptCode.SYSTEM_BASE)
REQUEST = ChatRequest(messages=(ChatMessage(role="user", content="我最近总是睡不着"),))


class _OkProvider(ChatProvider):
    name = "fake-ok"
    model_name = "fake-model"
    model_version = "v-test"

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities()

    def chat(self, request: ChatRequest, *, timeout_seconds: float) -> ChatResult:
        return ChatResult(
            content="我听到你说的了。",
            usage=TokenUsage(input_tokens=12, output_tokens=6),
            provider=self.name,
            model_name=self.model_name,
            model_version=self.model_version,
        )


class _FlakyProvider(_OkProvider):
    name = "fake-flaky"

    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.calls = 0

    def chat(self, request: ChatRequest, *, timeout_seconds: float) -> ChatResult:
        self.calls += 1
        if self.calls <= self.failures:
            raise ProviderError(ProviderErrorClass.UNAVAILABLE)
        return super().chat(request, timeout_seconds=timeout_seconds)


class _AuthFailProvider(_OkProvider):
    name = "fake-auth"

    def __init__(self) -> None:
        self.calls = 0

    def chat(self, request: ChatRequest, *, timeout_seconds: float) -> ChatResult:
        self.calls += 1
        raise ProviderError(ProviderErrorClass.AUTH)


class _SlowProvider(_OkProvider):
    name = "fake-slow"

    def chat(self, request: ChatRequest, *, timeout_seconds: float) -> ChatResult:
        time.sleep(0.3)
        return super().chat(request, timeout_seconds=timeout_seconds)


class _EmptyProvider(_OkProvider):
    name = "fake-empty"

    def chat(self, request: ChatRequest, *, timeout_seconds: float) -> ChatResult:
        return ChatResult(
            content="   ",
            usage=TokenUsage(input_tokens=1, output_tokens=0),
            provider=self.name,
            model_name=self.model_name,
            model_version=self.model_version,
        )


def _gateway(provider: ChatProvider, *, max_attempts: int = 1, timeout: float = 1.0) -> ModelGateway:
    return ModelGateway(
        provider,
        profile="conversation_default",
        timeout_seconds=timeout,
        max_attempts=max_attempts,
        backoff_seconds=0.0,
    )


def test_stub_provider_via_config() -> None:
    gateway = build_gateway(
        Settings(
            model_provider="stub",
            model_name="stub-test",
            model_version="2026.12-test",
            model_timeout_seconds=1,
            model_max_attempts=1,
            model_retry_backoff_seconds=0,
        )
    )
    response = gateway.chat(REQUEST, prompt=PROMPT)

    assert "睡不着" in response.result.content
    assert response.record.status == "succeeded"
    assert response.record.provider == "stub"
    assert response.record.model_name == "stub-test"
    assert response.record.model_version == "2026.12-test"
    assert response.record.prompt_version == PROMPT.version_ref
    assert response.record.token_input and response.record.token_input > 0
    assert response.record.token_output and response.record.token_output > 0
    assert response.record.attempt_count == 1
    assert response.record.latency_ms >= 0


def test_unknown_provider_is_configuration_error() -> None:
    with pytest.raises(ModelConfigurationError):
        build_gateway(Settings(model_provider="not-registered"))


def test_timeout_is_enforced_and_not_retried_when_attempts_exhausted() -> None:
    gateway = _gateway(_SlowProvider(), max_attempts=1, timeout=0.05)
    with pytest.raises(ModelCallError) as excinfo:
        gateway.chat(REQUEST, prompt=PROMPT)
    error = excinfo.value
    assert error.code == "model_timeout"
    assert error.retryable is True
    assert error.record.status == "failed"
    assert error.record.error_code == "model_timeout"
    assert error.record.attempt_count == 1


def test_retryable_error_recovers_on_second_attempt() -> None:
    provider = _FlakyProvider(failures=1)
    gateway = _gateway(provider, max_attempts=2)
    response = gateway.chat(REQUEST, prompt=PROMPT)

    assert provider.calls == 2
    assert response.record.status == "succeeded"
    assert response.record.attempt_count == 2


def test_auth_error_is_not_retried() -> None:
    provider = _AuthFailProvider()
    gateway = _gateway(provider, max_attempts=3)
    with pytest.raises(ModelCallError) as excinfo:
        gateway.chat(REQUEST, prompt=PROMPT)

    assert provider.calls == 1
    assert excinfo.value.code == "model_auth_error"
    assert excinfo.value.retryable is False


def test_empty_response_is_bad_response() -> None:
    gateway = _gateway(_EmptyProvider(), max_attempts=2)
    with pytest.raises(ModelCallError) as excinfo:
        gateway.chat(REQUEST, prompt=PROMPT)

    assert excinfo.value.code == "model_bad_response"
    assert excinfo.value.retryable is False


def test_prompt_registry_is_versioned() -> None:
    templates = list_prompts()
    assert templates
    assert PROMPT.code == PromptCode.SYSTEM_BASE.value
    assert PROMPT.version == "2026.12.1"
    assert PROMPT.version_ref == "SYSTEM_BASE@2026.12.1"
    assert len(PROMPT.checksum) == 64
    assert "不替代" in PROMPT.text

    with pytest.raises(KeyError):
        get_prompt("NOT_EXISTS")  # type: ignore[arg-type]

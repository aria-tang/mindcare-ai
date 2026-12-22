"""DeepSeek / OpenAI-compatible Chat 适配器（ADR-0014）。

职责边界：
  - 只负责协议映射：ChatRequest → `/chat/completions` → ChatResult；
  - 错误按 `ProviderErrorClass` 分类，决定 Gateway 是否重试；
  - 任何异常文本都不得包含 API Key、完整 Prompt 或用户原文，只保留状态码与协议字段名。

底层使用标准库 `urllib`，不引入供应商 SDK：协议是 OpenAI-compatible 的稳定子集。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from mindcare.ai.providers.base import (
    ChatProvider,
    ChatRequest,
    ChatResult,
    ProviderCapabilities,
    ProviderError,
    ProviderErrorClass,
    TokenUsage,
)
from mindcare.core.config import Settings

# 传输层签名：url, payload, headers, timeout_seconds → 解析后的 JSON
Transport = Callable[[str, dict[str, Any], dict[str, str], float], dict[str, Any]]

# 粗略 Token 估算（响应未带 usage 时的兜底）：中文按 1.5 字符/token，英文按 4 字符/token
_DEFAULT_MAX_OUTPUT_TOKENS = 1024


def _estimate_tokens(text: str) -> int:
    ascii_chars = sum(1 for char in text if ord(char) < 128)
    other_chars = len(text) - ascii_chars
    return max(1, int(ascii_chars / 4 + other_chars / 1.5))


def _http_post_json(
    url: str, payload: dict[str, Any], headers: dict[str, str], timeout_seconds: float
) -> dict[str, Any]:
    """真实 HTTP 传输；只把状态码/协议字段反映到异常，不携带请求与响应正文。"""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url, data=body, headers={**headers, "Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        raise ProviderError(_classify_status(exc.code), f"http_status={exc.code}") from None
    except TimeoutError as exc:
        raise ProviderError(ProviderErrorClass.TIMEOUT, "socket_timeout") from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", None)
        if isinstance(reason, TimeoutError):
            raise ProviderError(ProviderErrorClass.TIMEOUT, "connect_timeout") from exc
        raise ProviderError(ProviderErrorClass.UNAVAILABLE, "connect_failed") from exc
    except OSError as exc:  # 连接重置等传输层错误
        raise ProviderError(ProviderErrorClass.UNAVAILABLE, "transport_error") from exc

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ProviderError(ProviderErrorClass.BAD_RESPONSE, "invalid_json") from exc
    if not isinstance(parsed, dict):
        raise ProviderError(ProviderErrorClass.BAD_RESPONSE, "unexpected_payload")
    return parsed


def _classify_status(status: int) -> ProviderErrorClass:
    if status in (401, 403):
        return ProviderErrorClass.AUTH
    if status == 429:
        return ProviderErrorClass.RATE_LIMITED
    if status in (400, 404, 422):
        return ProviderErrorClass.BAD_REQUEST
    if status >= 500:
        return ProviderErrorClass.UNAVAILABLE
    return ProviderErrorClass.UNKNOWN


class DeepSeekChatProvider(ChatProvider):
    """OpenAI-compatible Chat Completions 适配器。"""

    name = "deepseek"

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model_name: str,
        model_version: str,
        temperature: float = 0.7,
        max_output_tokens: int = _DEFAULT_MAX_OUTPUT_TOKENS,
        transport: Transport | None = None,
    ) -> None:
        self._api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model_name = model_name
        self.model_version = model_version
        self.temperature = temperature
        self.max_output_tokens = max_output_tokens
        self._transport = transport or _http_post_json

    @classmethod
    def from_settings(cls, settings: Settings) -> DeepSeekChatProvider:
        return cls(
            api_key=settings.deepseek_api_key,
            base_url=settings.deepseek_base_url,
            model_name=settings.effective_model_name,
            model_version=settings.model_version,
        )

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(chat=True, embedding=False, rerank=False)

    @property
    def endpoint(self) -> str:
        return f"{self.base_url}/chat/completions"

    def chat(self, request: ChatRequest, *, timeout_seconds: float) -> ChatResult:
        payload: dict[str, Any] = {
            "model": self.model_name,
            "messages": [
                {"role": message.role, "content": message.content} for message in request.messages
            ],
            "stream": False,
            "temperature": self.temperature,
            "max_tokens": request.max_output_tokens or self.max_output_tokens,
        }
        headers = {"Authorization": f"Bearer {self._api_key}"}
        data = self._transport(self.endpoint, payload, headers, timeout_seconds)

        content = self._extract_content(data)
        if not content.strip():
            raise ProviderError(ProviderErrorClass.BAD_RESPONSE, "empty_content")
        return ChatResult(
            content=content,
            usage=self._extract_usage(data, request, content),
            provider=self.name,
            model_name=self.model_name,
            model_version=self.model_version,
        )

    # ------------------------------------------------------------------ 内部

    @staticmethod
    def _extract_content(data: dict[str, Any]) -> str:
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ProviderError(ProviderErrorClass.BAD_RESPONSE, "missing_choices")
        first = choices[0]
        if not isinstance(first, dict):
            raise ProviderError(ProviderErrorClass.BAD_RESPONSE, "invalid_choice")
        message = first.get("message")
        if not isinstance(message, dict):
            raise ProviderError(ProviderErrorClass.BAD_RESPONSE, "missing_message")
        content = message.get("content")
        if not isinstance(content, str):
            raise ProviderError(ProviderErrorClass.BAD_RESPONSE, "invalid_content")
        return content

    @staticmethod
    def _extract_usage(
        data: dict[str, Any], request: ChatRequest, content: str
    ) -> TokenUsage:
        usage = data.get("usage")
        if isinstance(usage, dict):
            prompt_tokens = usage.get("prompt_tokens")
            completion_tokens = usage.get("completion_tokens")
            if isinstance(prompt_tokens, int) and isinstance(completion_tokens, int):
                return TokenUsage(input_tokens=prompt_tokens, output_tokens=completion_tokens)
        # 供应商未返回 usage 时按字符估算，保证调用记录可用（不据此计费）
        return TokenUsage(
            input_tokens=sum(_estimate_tokens(message.content) for message in request.messages),
            output_tokens=_estimate_tokens(content),
        )

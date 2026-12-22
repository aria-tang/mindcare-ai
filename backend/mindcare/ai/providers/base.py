"""Provider 统一协议（V2.3 §7.2 / §8.3）。

适配器负责：请求/响应映射、超时、错误分类、Token 统计与能力声明。
业务模块只依赖本文件的协议类型，不感知供应商 SDK。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from mindcare.core.config import Settings


class ProviderErrorClass(StrEnum):
    """供应商错误分类，决定是否可安全重试。"""

    TIMEOUT = "timeout"
    RATE_LIMITED = "rate_limited"
    UNAVAILABLE = "unavailable"
    AUTH = "auth"
    BAD_REQUEST = "bad_request"
    BAD_RESPONSE = "bad_response"
    UNKNOWN = "unknown"


# 仅这三类可安全重试；鉴权、参数与响应格式问题重试无意义
RETRYABLE_ERROR_CLASSES = {
    ProviderErrorClass.TIMEOUT,
    ProviderErrorClass.RATE_LIMITED,
    ProviderErrorClass.UNAVAILABLE,
}


class ProviderError(Exception):
    """适配器抛出的统一错误；不携带 Prompt / 用户正文。"""

    def __init__(self, error_class: ProviderErrorClass, message: str = "") -> None:
        self.error_class = error_class
        super().__init__(message or error_class.value)

    @property
    def retryable(self) -> bool:
        return self.error_class in RETRYABLE_ERROR_CLASSES


@dataclass(frozen=True)
class ChatMessage:
    role: str  # system / user / assistant
    content: str


@dataclass(frozen=True)
class ChatRequest:
    messages: tuple[ChatMessage, ...]
    max_output_tokens: int | None = None


@dataclass(frozen=True)
class TokenUsage:
    """Token 统计。当前 stub 以字符数估算，接入真实模型后由适配器回填真实用量。"""

    input_tokens: int
    output_tokens: int


@dataclass(frozen=True)
class ChatResult:
    content: str
    usage: TokenUsage
    provider: str
    model_name: str
    model_version: str


@dataclass(frozen=True)
class ProviderCapabilities:
    """能力声明：阶段 5 只有 chat，embedding/rerank 在后续阶段接入。"""

    chat: bool = True
    embedding: bool = False
    rerank: bool = False


class ChatProvider(Protocol):
    name: str
    model_name: str
    model_version: str

    @classmethod
    def from_settings(cls, settings: Settings) -> ChatProvider:
        """按运行配置装配适配器；配置缺失时抛错，禁止静默降级。"""
        ...

    def capabilities(self) -> ProviderCapabilities: ...

    def chat(self, request: ChatRequest, *, timeout_seconds: float) -> ChatResult: ...

"""Model Gateway（V2.3 §7.1 / §7.2 / §8.3）。

职责：
  - 通过配置选择 Provider 与模型 Profile，业务模块不接触供应商 SDK；
  - 统一超时（强制上限）、安全重试（仅超时/限流/不可用）、错误分类；
  - 产出可审计的调用记录（Provider、模型版本、Prompt 版本、Token、延迟、尝试次数），
    记录中不包含 Prompt 正文或用户消息。
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass

from mindcare.ai.prompts import PromptTemplate
from mindcare.ai.providers import PROVIDERS
from mindcare.ai.providers.base import (
    ChatProvider,
    ChatRequest,
    ChatResult,
    ProviderError,
    ProviderErrorClass,
)
from mindcare.core.config import Settings, get_settings
from mindcare.core.logging import get_logger

log = get_logger("ai.gateway")

# 超时强制在 Gateway 侧执行（适配器自身超时作为第二道防线）。
# 超时线程无法强杀，因此真实供应商适配器必须同时设置底层超时（ADR-019）。
_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="model-gateway")

_ERROR_CODES = {
    ProviderErrorClass.TIMEOUT: "model_timeout",
    ProviderErrorClass.RATE_LIMITED: "model_rate_limited",
    ProviderErrorClass.UNAVAILABLE: "model_unavailable",
    ProviderErrorClass.AUTH: "model_auth_error",
    ProviderErrorClass.BAD_REQUEST: "model_bad_request",
    ProviderErrorClass.BAD_RESPONSE: "model_bad_response",
    ProviderErrorClass.UNKNOWN: "model_unknown_error",
}


class ModelConfigurationError(RuntimeError):
    """Provider/Profile 配置不可用，属部署配置错误，不重试。"""


@dataclass(frozen=True)
class ModelCallRecord:
    provider: str
    model_name: str
    model_version: str
    profile: str
    prompt_code: str
    prompt_version: str
    status: str  # succeeded / failed
    error_code: str | None
    latency_ms: int
    token_input: int | None
    token_output: int | None
    attempt_count: int


@dataclass(frozen=True)
class GatewayResponse:
    result: ChatResult
    record: ModelCallRecord


class ModelCallError(RuntimeError):
    """Gateway 统一失败类型；不含供应商原始错误文本与 Prompt 正文。"""

    def __init__(self, record: ModelCallRecord, *, retryable: bool) -> None:
        self.record = record
        self.code = record.error_code or "model_unknown_error"
        self.retryable = retryable
        super().__init__(self.code)


def build_gateway(settings: Settings | None = None) -> ModelGateway:
    """按配置组装 Gateway；配置错误直接抛错（不静默降级为 stub）。

    ADR-0014：默认 Provider 为真实模型；凭证缺失属部署配置错误，必须在调用前显式失败。
    """
    current = settings or get_settings()
    provider_cls = PROVIDERS.get(current.model_provider)
    if provider_cls is None:
        raise ModelConfigurationError(f"未登记的模型 Provider: {current.model_provider}")
    if current.model_provider == "deepseek" and not current.deepseek_api_key.strip():
        raise ModelConfigurationError(
            f"缺少模型凭证：环境变量 {current.model_credential_reference} 未配置"
        )
    provider: ChatProvider = provider_cls.from_settings(current)
    return ModelGateway(
        provider,
        profile=current.model_profile,
        timeout_seconds=current.model_timeout_seconds,
        max_attempts=current.model_max_attempts,
        backoff_seconds=current.model_retry_backoff_seconds,
    )


class ModelGateway:
    def __init__(
        self,
        provider: ChatProvider,
        *,
        profile: str,
        timeout_seconds: float,
        max_attempts: int,
        backoff_seconds: float,
    ) -> None:
        self.provider = provider
        self.profile = profile
        self.timeout_seconds = timeout_seconds
        self.max_attempts = max(1, max_attempts)
        self.backoff_seconds = max(0.0, backoff_seconds)

    def chat(self, request: ChatRequest, *, prompt: PromptTemplate) -> GatewayResponse:
        started = time.monotonic()
        attempt = 0
        while True:
            attempt += 1
            try:
                result = self._invoke(request)
            except ProviderError as exc:
                retryable = exc.retryable
                if retryable and attempt < self.max_attempts:
                    log.warning(
                        "ai.model_call.retrying",
                        provider=self.provider.name,
                        error_class=exc.error_class.value,
                        attempt=attempt,
                    )
                    time.sleep(self.backoff_seconds * attempt)
                    continue
                record = self._record(
                    prompt,
                    started=started,
                    attempt=attempt,
                    status="failed",
                    error_code=_ERROR_CODES[exc.error_class],
                    tokens=None,
                )
                log.warning(
                    "ai.model_call.failed",
                    provider=record.provider,
                    model=record.model_name,
                    error_code=record.error_code,
                    attempt_count=record.attempt_count,
                    latency_ms=record.latency_ms,
                )
                raise ModelCallError(record, retryable=retryable) from exc
            except Exception as exc:  # noqa: BLE001 - 未分类异常统一按 unknown 处理
                record = self._record(
                    prompt,
                    started=started,
                    attempt=attempt,
                    status="failed",
                    error_code=_ERROR_CODES[ProviderErrorClass.UNKNOWN],
                    tokens=None,
                )
                log.error(
                    "ai.model_call.failed",
                    provider=record.provider,
                    model=record.model_name,
                    error_code=record.error_code,
                    attempt_count=record.attempt_count,
                    latency_ms=record.latency_ms,
                )
                raise ModelCallError(record, retryable=False) from exc

            record = self._record(
                prompt,
                started=started,
                attempt=attempt,
                status="succeeded",
                error_code=None,
                tokens=(result.usage.input_tokens, result.usage.output_tokens),
            )
            log.info(
                "ai.model_call.completed",
                provider=record.provider,
                model=record.model_name,
                model_version=record.model_version,
                profile=record.profile,
                prompt_version=record.prompt_version,
                token_input=record.token_input,
                token_output=record.token_output,
                latency_ms=record.latency_ms,
                status=record.status,
            )
            return GatewayResponse(result=result, record=record)

    # ------------------------------------------------------------------ 内部

    def _invoke(self, request: ChatRequest) -> ChatResult:
        future = _EXECUTOR.submit(
            self.provider.chat, request, timeout_seconds=self.timeout_seconds
        )
        try:
            result = future.result(timeout=self.timeout_seconds)
        except FutureTimeoutError as exc:
            raise ProviderError(ProviderErrorClass.TIMEOUT) from exc
        if not result.content.strip():
            raise ProviderError(ProviderErrorClass.BAD_RESPONSE)
        return result

    def _record(
        self,
        prompt: PromptTemplate,
        *,
        started: float,
        attempt: int,
        status: str,
        error_code: str | None,
        tokens: tuple[int, int] | None,
    ) -> ModelCallRecord:
        return ModelCallRecord(
            provider=self.provider.name,
            model_name=getattr(self.provider, "model_name", "unknown"),
            model_version=getattr(self.provider, "model_version", "unknown"),
            profile=self.profile,
            prompt_code=prompt.code,
            prompt_version=prompt.version_ref,
            status=status,
            error_code=error_code,
            latency_ms=int((time.monotonic() - started) * 1000),
            token_input=tokens[0] if tokens else None,
            token_output=tokens[1] if tokens else None,
            attempt_count=attempt,
        )

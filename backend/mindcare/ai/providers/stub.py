"""本地 stub 适配器（开发期唯一启用的 Provider）。

约束：
  - 不访问网络、不依赖供应商 SDK，输出为确定性支持性话术；
  - 不做诊断、不给用药建议、不承诺紧急救援，避免在无专业审核时产生临床内容；
  - Token 用量按字符数估算（与既有 `messages.token_output` 口径一致）。
"""

from __future__ import annotations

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


class StubChatProvider(ChatProvider):
    name = "stub"

    def __init__(self, *, model_name: str = "mindcare-stub-v0", model_version: str = "2026.12") -> None:
        self.model_name = model_name
        self.model_version = model_version

    @classmethod
    def from_settings(cls, settings: Settings) -> StubChatProvider:
        """仅供单元测试/离线回退使用，不是默认运行 Provider（ADR-0014）。"""
        return cls(model_name=settings.effective_model_name, model_version=settings.model_version)

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(chat=True, embedding=False, rerank=False)

    def chat(self, request: ChatRequest, *, timeout_seconds: float) -> ChatResult:
        user_text = ""
        for message in reversed(request.messages):
            if message.role == "user":
                user_text = message.content
                break
        if not user_text.strip():
            raise ProviderError(ProviderErrorClass.BAD_REQUEST, "缺少用户输入")

        topic = user_text.strip().replace("\n", " ")[:30]
        content = (
            "我听到你说的了。\n"
            f"关于“{topic}”，我们先不急着下结论。\n"
            "可以先做一件很小的事：把此刻的感受写下来，或做三次缓慢的呼吸。\n"
            "如果你愿意，我们可以一步步聊聊最近发生了什么。"
        )
        return ChatResult(
            content=content,
            usage=TokenUsage(
                input_tokens=sum(len(item.content) for item in request.messages),
                output_tokens=len(content),
            ),
            provider=self.name,
            model_name=self.model_name,
            model_version=self.model_version,
        )

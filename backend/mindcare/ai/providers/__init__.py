"""Provider 适配器注册表。

`deepseek` 为默认运行 Provider（OpenAI-compatible，ADR-0014）；
`stub` 仅用于单元测试与离线回退，禁止作为生产默认值。
接入其他供应商时在此登记适配器，业务层无需改动。
"""

from __future__ import annotations

from mindcare.ai.providers.deepseek import DeepSeekChatProvider
from mindcare.ai.providers.stub import StubChatProvider

PROVIDERS = {
    "deepseek": DeepSeekChatProvider,
    "stub": StubChatProvider,
}

__all__ = ["PROVIDERS", "DeepSeekChatProvider", "StubChatProvider"]

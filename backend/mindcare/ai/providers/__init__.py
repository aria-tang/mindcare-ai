"""Provider 适配器注册表。

当前仅登记 `stub`：开发阶段不调用外部模型（ADR-012 / ADR-019）。
接入真实供应商时在此登记适配器，业务层无需改动。
"""

from __future__ import annotations

from mindcare.ai.providers.stub import StubChatProvider

PROVIDERS = {
    "stub": StubChatProvider,
}

__all__ = ["PROVIDERS", "StubChatProvider"]

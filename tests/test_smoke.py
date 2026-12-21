"""Step 1 冒烟测试：Python 版本、配置加载、健康端点、日志脱敏。

验收门槛（阶段 1 / DB-01 前置）：
  - Python 3.13 / uv 环境通过
  - 配置可加载
  - 应用可启动并响应 /health
"""

from __future__ import annotations

import sys

import httpx
from apps.api.main import app

from mindcare.core.config import get_settings
from mindcare.core.logging import REDACTED, _redact_sensitive


def test_python_version_is_313() -> None:
    assert sys.version_info >= (3, 13), f"需要 Python 3.13，当前 {sys.version}"


def test_config_loads() -> None:
    settings = get_settings()
    assert settings.app_env in {"test", "development", "staging", "production"}
    assert settings.database_url.startswith("mysql+pymysql://")
    assert settings.app_secret_reference != ""


def test_sensitive_fields_redacted() -> None:
    event = {"user_password": "p@ss", "access_token": "abc", "content_text": "正文", "safe": "ok"}
    out = _redact_sensitive(None, "info", event)
    assert out["user_password"] == REDACTED
    assert out["access_token"] == REDACTED
    assert out["content_text"] == REDACTED
    assert out["safe"] == "ok"


async def test_health_endpoint() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"

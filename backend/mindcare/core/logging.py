"""结构化日志（structlog）+ 敏感字段脱敏。

对齐总文档 §9：日志不得输出明文 Token、密码、完整对话正文、对象存储 Secret。
"""

from __future__ import annotations

import logging
import sys
from collections.abc import MutableMapping
from typing import Any

import structlog
from structlog.typing import FilteringBoundLogger

# 命中这些键（大小写不敏感子串）的字段值会被脱敏
SENSITIVE_KEY_PARTS = (
    "password",
    "secret",
    "token",
    "authorization",
    "cookie",
    "content_text",
    "message_text",
    "prompt",
)

REDACTED = "***REDACTED***"


def _redact_sensitive(
    _: Any, __: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    for key in list(event_dict.keys()):
        if any(part in key.lower() for part in SENSITIVE_KEY_PARTS):
            event_dict[key] = REDACTED
    return event_dict


def configure_logging(*, log_level: str = "INFO", as_json: bool = False) -> None:
    """配置日志渲染，应用启动时调用一次。"""
    level = getattr(logging, log_level.upper(), logging.INFO)

    renderer: Any = (
        structlog.processors.JSONRenderer(ensure_ascii=False)
        if as_json
        else structlog.dev.ConsoleRenderer()
    )

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _redact_sensitive,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
        cache_logger_on_first_use=True,
    )

    # 同时收敛 stdlib 日志（uvicorn / sqlalchemy）级别
    logging.basicConfig(level=level, stream=sys.stderr, format="%(message)s")
    logging.getLogger().setLevel(level)


def get_logger(name: str | None = None) -> FilteringBoundLogger:
    return structlog.get_logger(name)

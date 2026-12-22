"""Celery Worker 入口。

启动（按文档 §7.6 分队列隔离；对话生成、索引同步与维护清理可同一 Worker 消费）：

    uv run celery -A apps.worker.main:celery_app worker -Q ai,indexing,maintenance -c 2 -l info

定时清理需要另起 beat（单实例）：

    uv run celery -A apps.worker.main:celery_app beat -l info

Windows 下如需事件循环兼容，可追加 `--pool=solo`（仅开发环境）。
"""

from __future__ import annotations

from mindcare.core.celery_app import celery_app
from mindcare.core.config import get_settings
from mindcare.core.logging import configure_logging, get_logger
from mindcare.modules.conversation import tasks as _conversation_tasks  # noqa: F401
from mindcare.modules.maintenance import tasks as _maintenance_tasks  # noqa: F401

_settings = get_settings()
configure_logging(log_level=_settings.app_log_level, as_json=_settings.app_log_json)
get_logger("worker").info("worker.boot", app_env=_settings.app_env)

__all__ = ["celery_app"]

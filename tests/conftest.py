"""测试共用夹具。"""

from __future__ import annotations

import os

# 测试隔离：避免读取本地真实 .env 中的生产占位凭证
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("APP_LOG_LEVEL", "ERROR")
# 测试永不调用真实模型：强制 stub Provider（环境变量优先级高于 .env，ADR-0014）
os.environ["MODEL_PROVIDER"] = "stub"
os.environ["MODEL_NAME"] = ""
# 对话生成任务在测试进程内同步执行（eager），无需启动独立 Worker；
# 真实队列行为由 `python scripts/check_worker.py` 的端到端冒烟覆盖。
os.environ.setdefault("CELERY_TASK_ALWAYS_EAGER", "true")

"""Checkpointer 构建（ADR-030：Redis 为默认实现）。

约定：
  - 使用 LangGraph 官方 Checkpointer 接口；生产只允许 Redis（RedisJSON + RediSearch）；
  - Checkpoint 只用于图状态恢复，不作为业务事实权威源，业务状态始终在 MySQL；
  - `thread_id` 由服务端随机生成（`uuid4`），与 `agent_executions.thread_id` 一一对应，
    从不接受客户端传入的线程标识；
  - TTL 默认 24 小时（`CHECKPOINT_TTL_MINUTES`），命中过期即视为不可恢复，
    执行状态以 MySQL 为准；
  - 开发机若无 Redis 模块（如 redis:6），降级为进程内内存实现并打印告警；
    生产环境禁止降级，直接抛错。
"""

from __future__ import annotations

import threading
from uuid import uuid4

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.redis import RedisSaver

from mindcare.core.config import get_settings
from mindcare.core.logging import get_logger

log = get_logger("agent_runtime.checkpointer")

_lock = threading.Lock()
_checkpointer: BaseCheckpointSaver | None = None


def new_thread_id() -> str:
    """服务端生成的执行线程标识（不可猜测，不复用客户端字符串）。"""
    return str(uuid4())


def build_checkpointer() -> BaseCheckpointSaver:
    """按配置构建 Checkpointer；Redis 不可用时按环境决定降级或失败。"""
    settings = get_settings()
    backend = (settings.checkpoint_backend or "").strip().lower()
    if backend == "memory":
        log.warning("agent.checkpointer.memory_backend", reason="configured")
        return InMemorySaver()
    if backend != "redis":
        raise ValueError(f"未支持的 Checkpointer 后端: {settings.checkpoint_backend}")

    saver = RedisSaver(
        redis_url=settings.checkpoint_redis_url,
        ttl={"default_ttl": settings.checkpoint_ttl_minutes, "refresh_on_read": True},
    )
    try:
        # 建立 RediSearch 索引（幂等）；Redis 缺少 RedisJSON/RediSearch 时在此失败
        saver.setup()
    except Exception as exc:  # noqa: BLE001 - 区分生产失败与开发降级
        if settings.is_production:
            raise
        log.warning(
            "agent.checkpointer.redis_unavailable",
            url=settings.checkpoint_redis_url,
            error_type=type(exc).__name__,
            fallback="memory",
        )
        return InMemorySaver()
    log.info(
        "agent.checkpointer.redis_ready",
        url=settings.checkpoint_redis_url,
        ttl_minutes=settings.checkpoint_ttl_minutes,
    )
    return saver


def get_checkpointer() -> BaseCheckpointSaver:
    """进程内单例；Failure 只发生一次，避免每次执行都重试建索引。"""
    global _checkpointer
    if _checkpointer is None:
        with _lock:
            if _checkpointer is None:
                _checkpointer = build_checkpointer()
    return _checkpointer


def reset_checkpointer() -> None:
    """测试用：清空进程内单例（配置或 Redis 状态变化后重新构建）。"""
    global _checkpointer
    with _lock:
        _checkpointer = None

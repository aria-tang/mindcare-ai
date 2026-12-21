"""集中发号（ADR-016）。

`messages.sequence` 与 `agent_execution_events.sequence` 都改为由 Redis 原子分配：
  - Key：`mindcare:seq:{kind}:{owner_id}`（kind = conversation / execution）
  - Lua 脚本保证「以 MySQL 当前最大值兜底播种 + 自增」原子完成；当 Redis 计数
    落后于 MySQL 最大值（例如降级期间直接落库），下一次调用会自动追平
  - Key 设置 TTL；即使过期，下次也会用 MySQL 最大值重新播种，序号仍单调不重复
  - Redis 不可用时退化为 `db_max + 1`（调用方此时必须持有会话行锁），保证可用性
"""

from __future__ import annotations

from functools import lru_cache

from redis import Redis
from redis.exceptions import RedisError

from mindcare.core.config import get_settings
from mindcare.core.logging import get_logger

_SEED_AND_INCR = """
local current = redis.call('GET', KEYS[1])
if current == false or tonumber(current) < tonumber(ARGV[1]) then
  redis.call('SET', KEYS[1], ARGV[1])
end
return redis.call('INCR', KEYS[1])
"""

_SEQUENCE_TTL_SECONDS = 7 * 24 * 3600

log = get_logger("sequences")


@lru_cache(maxsize=1)
def _client() -> Redis:
    return Redis.from_url(get_settings().redis_cache_url, decode_responses=True)


def _key(kind: str, owner_id: int) -> str:
    return f"mindcare:seq:{kind}:{owner_id}"


def next_sequence(kind: str, owner_id: int, db_max: int) -> int:
    """分配下一个序号；`db_max` 为数据库当前最大序号（用于首次播种）。"""
    key = _key(kind, owner_id)
    try:
        client = _client()
        value = int(client.eval(_SEED_AND_INCR, 1, key, db_max))
        client.expire(key, _SEQUENCE_TTL_SECONDS)
        return value
    except (RedisError, OSError) as exc:
        log.warning("sequence.redis_unavailable", kind=kind, owner_id=owner_id, error=str(exc))
        return db_max + 1


def release(kind: str, owner_id: int) -> None:
    """清理发号键（会话/执行被删除时调用，避免残留）。"""
    try:
        _client().delete(_key(kind, owner_id))
    except (RedisError, OSError):  # noqa: BLE001 - 清理失败不影响业务
        return

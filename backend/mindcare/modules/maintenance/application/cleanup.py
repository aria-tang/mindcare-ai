"""过期数据清理（V2.3 §19.2 `maintenance` 队列：清理与过期数据生命周期）。

两类记录，均按过期字段 + 既有索引批量处理：
  - `file_objects`：预签名过期后仍停在 pending 的上传意图 -> 软删除 + 删残留对象；
  - `idempotency_keys`：`expires_at` 已过的幂等键 -> 物理删除（重放不再复用旧结果）。

清理本身幂等：同一批数据重复执行只会得到 0 条，因此单次失败由下一调度周期补齐，
不在任务内做重试（避免与在线任务抢占 `maintenance` 之外的资源）。
"""

from __future__ import annotations

from dataclasses import dataclass

from mindcare.core.logging import get_logger
from mindcare.infrastructure.db.session import SessionLocal
from mindcare.modules.files.application.service import expire_stale_upload_intents
from mindcare.modules.platform.idempotency import purge_expired as purge_expired_idempotency

log = get_logger("maintenance.cleanup")


@dataclass(frozen=True)
class PurgeResult:
    expired_upload_intents: int
    purged_idempotency_keys: int

    def as_dict(self) -> dict[str, int]:
        return {
            "expired_upload_intents": self.expired_upload_intents,
            "purged_idempotency_keys": self.purged_idempotency_keys,
        }


def purge_expired() -> PurgeResult:
    """在一个事务内清理两类过期数据，返回本次清理条数。"""
    with SessionLocal() as session:
        result = PurgeResult(
            expired_upload_intents=expire_stale_upload_intents(session),
            purged_idempotency_keys=purge_expired_idempotency(session),
        )
        session.commit()
    log.info(
        "maintenance.purge_expired",
        expired_upload_intents=result.expired_upload_intents,
        purged_idempotency_keys=result.purged_idempotency_keys,
    )
    return result

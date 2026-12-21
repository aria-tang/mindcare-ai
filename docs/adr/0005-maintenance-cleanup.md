# ADR 记录：过期数据清理（pending 上传意图 / 幂等键）

依据 V2.3 §19.2（`maintenance` 队列职责：清理、对账、过期数据生命周期）、
§13.7.1（上传意图与预签名有效期）、§14.5（幂等键 TTL）与阶段 3 验收项
「过期上传会话不可继续确认」，补齐上一阶段遗留的两处"只写不删"。

## ADR-017 过期数据清理走 `maintenance` 队列 + beat 每小时调度

- 状态：Accepted（开发期）
- 日期：2026-12-21
- 背景：
  - `POST /files/upload-intents` 会落一条 `scan_status=pending` / `lifecycle_status=active`
    的记录并签发 15 分钟预签名 PUT。客户端放弃上传后，记录永久停在 pending：
    既污染按扫描状态的查询，也让"过期上传会话"一直可以继续确认（记录本身没有过期标记）。
  - `idempotency_keys` 有 `expires_at`（默认 24h TTL）但从未删除：表无限增长；
    过期后 `begin` 仍会加载旧行，若该行停在 `processing` 会一直返回
    `IdempotencyInProgress`（可重试 409）而永远不会自愈。
- 决策：
  - 清理逻辑留在领域层，接收 `Session`、返回条数、由调用方提交事务（便于不经队列测试）：
    - `files/application/service.py::expire_stale_upload_intents`
    - `platform/idempotency.py::purge_expired`
  - 上传意图过期口径 = 预签名 TTL（`UPLOAD_INTENT_TTL_SECONDS=900`）+ 容错窗口
    （`UPLOAD_INTENT_GRACE_SECONDS=3600`），避免与"正在传输中的大文件"打架。
    只处理 `scan_status=pending` 且 `lifecycle_status=active`（命中 `ix_file_objects_scan_created`）。
  - 清理动作是**软删除**：`active -> deleting -> deleted` + `deleted_at`，先删 MinIO 残留对象
    （对象通常根本不存在，删除失败不阻断结论），并写 `file_access_logs(action=expire, actor=NULL)`
    留审计。`scan_status` 保持 `pending`，不为清理伪造扫描结论。
  - 幂等键清理 = 删除 `expires_at < now` 的行（命中 `ix_idempotency_expiry`），每轮最多 1000 条；
    过期后重放由 `begin` 重新占用新行，语义与 ADR-014 一致。
  - 编排：新增 `backend/mindcare/modules/maintenance/`（`application/cleanup.py` + `tasks.py`），
    任务 `mindcare.maintenance.purge_expired` 由 `core/celery_app.py` 路由到 `maintenance` 队列
    （§19.2 低优先级清理），并在 `beat_schedule` 中每小时触发一次，
    `options.expires=3000`：Worker 积压时不补跑已无意义的旧调度。
  - **不自动重试**：清理幂等，单次失败由下一调度周期补齐，避免维护任务重试抢占在线资源。
  - 未新增列或索引，因此不产生迁移（`alembic check` 仍为零漂移）。
- 影响：
  - 过期 pending 意图在 `POST /files/{id}/complete` 时按 `lifecycle_status=deleted` 返回 404，
    落实"过期上传会话不可继续确认"。
  - `idempotency_keys` 规模收敛到「TTL 内的活跃请求」量级，长期运行不再线性膨胀。
  - 开发环境需让 Worker 同时消费 `maintenance`（`-Q ai,maintenance`），并单实例运行 beat：
    `uv run celery -A apps.worker.main:celery_app beat -l info`。
  - 硬删除/归档、配额统计、MinIO Bucket 生命周期规则（DEC-013）仍留待后续阶段。
- 验证（本阶段实测）：
  - `pytest -q` 54 passed（新增 `tests/test_maintenance.py`：真实 MySQL 下断言"只清理过期、
    不动未过期与已通过扫描的记录"，并断言任务路由与 beat 配置）。
  - `ruff check backend apps tests` 干净；`alembic check` → No new upgrade operations detected。
  - 真实队列冒烟：`worker -Q maintenance --pool=solo` 消费用 `send_task(..., queue="maintenance")`
    投递的任务，返回 `{'expired_upload_intents': 0, 'purged_idempotency_keys': 0}`。

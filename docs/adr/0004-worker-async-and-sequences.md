# ADR 记录：Worker 异步执行与集中发号

依据 V2.3 §4.8（Celery 队列）、§7.6（任务策略）、§3（`apps/worker/` 工程结构）、
§17.7（SSE 事件）与 ADR-013 的预告（"转入任务队列后改集中发号"），
把对话生成从请求内联改为 Worker 消费 `ai` 队列，并落地集中发号。

## ADR-015 对话生成移出请求：Celery `ai` 队列 + 失败不自动重试

- 状态：Accepted（开发期）
- 日期：2026-12-21
- 背景：
  - Step 6 的生成逻辑（`stream_turn`）跑在 HTTP 请求内，与 §4.8「生成走异步队列」冲突；
    请求进程一旦中断（客户端断开、重启、超时）生成即丢失，且无法水平扩容 Worker。
  - 生成耗时（真实模型 5–10s）会长期占用 API 进程，影响并发。
- 决策：
  - 新增 `mindcare/core/celery_app.py`，队列划分沿用文档：`safety / critical / default /
    ai / file / indexing / notification / maintenance`；**本阶段只启用 `ai`**。
  - 任务 `mindcare.chat.execute_turn`（`conversation/tasks.py`）只做"消费 + 转交"，
    真实逻辑在 `conversation/application/executor.py::execute_turn`，便于不经队列直接测试。
  - 路由：`task_default_queue="ai"` + `task_routes={"mindcare.chat.execute_turn": {"queue": "ai"}}`；
    Worker 启动 `celery -A apps.worker.main:celery_app worker -Q ai -c 2`。
  - 可靠性参数：`task_acks_late=True`、`worker_prefetch_multiplier=1`、软限 120s / 硬限 180s、
    `result_expires=3600`。
  - **不自动重试**（`max_retries=0`）：生成失败已由执行器写入终态（`agent_executions.status=failed`
    + `error` 事件），重试会与事件序号、幂等语义冲突；需要重试时由上层显式发起新执行。
  - 接口职责收窄为：落库用户消息/执行记录 → 提交事务 → `delay()` 入队 → 
    流式走事件回放、同步走等待终态。Worker 不直接面向客户端。
  - 测试环境用 `CELERY_TASK_ALWAYS_EAGER=true`（`tests/conftest.py` 默认开启）在进程内同步执行，
    不依赖独立 Worker；真实队列行为由独立 Worker + uvicorn 的端到端冒烟验证。
- 影响：
  - 生成与请求彻底解耦：客户端断线不影响生成，重连按 `after_sequence` 续传；
    API 可多副本，Worker 可独立扩缩容。
  - 新增运行依赖：Redis（broker db1 / backend db2）必须可用；Broker 不可用时
    `delay()` 直接失败，执行记录停留在 `queued`（不做静默降级，避免掩盖基础设施故障）。
  - 同步模式（`response_mode=sync`）语义变为"等待终态"：超过
    `chat_sync_wait_seconds`（默认 30s）返回 202 + 当前状态，客户端改用事件接口继续取。
  - 实时 Safety / 危机干预**不进队列**（文档要求实时预检在请求内），本阶段不涉及。

## ADR-016 集中发号：Redis 原子自增 + MySQL 兜底播种

- 状态：Accepted
- 日期：2026-12-21
- 背景：ADR-013 的 `MAX(sequence)+1` 依赖"单写者/行锁"。生成移入 Worker 后，
  同一执行的事件由 Worker 写、用户消息由 API 写，`MAX+1` 既多一次查询也可能互相阻塞。
- 决策：`mindcare/modules/platform/sequences.py::next_sequence(kind, owner_id, db_max)`
  - Key：`mindcare:seq:{kind}:{owner_id}`，`kind ∈ {conversation, execution}`，
    `owner_id` 为内部 BIGINT 主键（不对外暴露）。
  - Lua 脚本一次性完成"播种 + 自增"：当 key 不存在**或小于 MySQL 当前最大值**时先 `SET db_max`，
    再 `INCR`。因此 Redis 计数落后（降级期直写、实例重建）时会自动追平，不会发重号。
  - Key 设 7 天 TTL；过期后下次以 MySQL 最大值为种子重新播种，序号仍单调不重复。
  - Redis 不可用时退化为 `db_max + 1`，并 `log.warning("sequence.redis_unavailable")`；
    该路径要求调用方已持有会话行锁（`prepare_turn` / `start_assistant_message` 均满足）。
  - 列语义不变：`messages.sequence` 仍为会话内单调递增，`UNIQUE(conversation_id, sequence)`
    与 `UNIQUE(execution_id, sequence)` 仍是最终一致性保障。
- 影响：
  - 正常路径下顺序号分配不再查 `MAX`（仅保留一次用于兜底种子），并发写入不互相阻塞。
  - Redis 是"发号器"而非事实源：清空 Redis 只会让序号跳号，不会重号或丢号；
    调用方仍持有行锁，降级路径也不会退化为并发冲突。
  - 副作用：生成失败回滚时已分配的序号不回退，SSE 序列允许出现空洞
    （客户端按 `id > Last-Event-ID` 续传，语义不受影响）。
  - ADR-013 中"`MAX+1`"的实现约定在本轮被本 ADR 取代，其余约束（行锁、唯一约束）继续有效。

## 补充：本阶段未覆盖的项

- 未做：任务失败告警、队列积压监控。
  （`beat` 定时任务与 `maintenance` 队列的过期数据清理已在 ADR-017 补齐。）
- 未做：Worker 优雅停机时的在途任务迁移（依赖 `acks_late` 的重新投递，属于部署阶段）。
- 未做：多 Worker 并发写同一会话的顺序号顺序性证明（序号唯一且单调递增，
  但"用户消息先于助手消息"仍由会话行锁串行化保证）。

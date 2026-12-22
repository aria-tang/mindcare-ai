# ADR-030：LangGraph 主图与 Redis Checkpointer

- 状态：已接受（开发期）
- 日期：2026-12-22
- 对应：总文档 V2.3 第十五部分（§15.1–§15.15）、§15.14 的 L0/L1/L2、ADR-011（本 ADR 取代其「不引入 LangGraph」结论）

## 背景

阶段 6 因 Checkpointer 选型未完成而推迟了 LangGraph 接入（ADR-011）：执行器用写死的节点顺序
（输入复核 → 记忆检索 → 知识检索 → 模型生成 → 输出复审 → 分片推送 → 落终态），
断线恢复靠自建 `agent_execution_events`。随着记忆（阶段 6）、RAG（阶段 7）、Safety（阶段 5）
各自独立成形，继续在单个函数里串行调用已经难以表达文档要求的路由、并行与状态恢复能力。

用户裁定：按第十五部分落地 LangGraph 主图，Checkpointer **选 Redis**，即结束 ADR-011 的挂起状态。

## 决策

### 1. 依赖锁定（§15.15 第 1 条）

| 包 | 版本 | 说明 |
|---|---|---|
| `langgraph` | 1.3.5 | 主图、条件边、并行分支、`Send` 语义由该版本提供 |
| `langchain-core` | 1.9.6 | LangGraph 运行时依赖 |
| `langgraph-checkpoint` | 4.4.1 | Checkpointer 接口与序列化 |
| `langgraph-checkpoint-redis` | 0.7.0 | 官方 Redis Checkpointer |

全部写入 `pyproject.toml` 并锁定在 `uv.lock`。Python 3.13 下 `uv sync` 可复现。
本阶段不引入 LangChain 的 Chain/Agent 抽象，只使用 LangGraph 的图编排能力。

### 2. Checkpointer：Redis（官方实现 + 隔离实例）

- 使用 `langgraph.checkpoint.redis.RedisSaver`（同步），`ttl={"default_ttl": CHECKPOINT_TTL_MINUTES,
  "refresh_on_read": True}`，默认 24 小时。
- 该实现依赖 **RedisJSON + RediSearch**：`redis:6-alpine`（缓存/队列实例）不满足。
  因此新增独立服务 `redis-checkpoint`（`redis:8-alpine`，宿主机 6390，`--maxmemory-policy noeviction`），
  与缓存/队列隔离：Checkpoint 数据不应被缓存淘汰策略清除，也不与业务缓存争用内存。
- 开发机在 Redis 不可用（缺模块/连不上）时降级为 `InMemorySaver` 并打印
  `agent.checkpointer.redis_unavailable`；**生产环境（`APP_ENV=production`）禁止降级**，直接抛错。
- `CHECKPOINT_BACKEND=memory` 可显式关闭持久化（仅用于无 Redis 模块的本地开发与离线测试）。

### 3. `thread_id` 与执行记录映射（§15.7.1 / §15.7.3）

- `thread_id` 由服务端 `uuid4()` 生成（`agent_runtime/checkpointer.py::new_thread_id`），
  不接受客户端传入；执行内不再按会话复用线程，一次执行一个线程。
- 新增列 `agent_executions.thread_id CHAR(36) NULL UNIQUE`（迁移 `a9d80a9dfa3b`）。
  列可为空仅为兼容迁移前的历史执行；新执行一律写入，执行器在缺失时补写。
- `graph_name` / `graph_version` 保持原有语义，编排方式变更后 `GRAPH_VERSION` 由 `v1` 升为 `v2`，
  历史 `v1` 执行记录仍可读。

### 4. 图结构（对应 §15.2.1 / §15.2.2）

```text
START -> input_safety -（限制/危机）-> safety_response -> END
                      -（允许）-> assemble_context -> plan_intent
       -> {memory_retrieval | rag_retrieval}（按需并行） -> merge_results
       -> draft_response -> output_safety -> END
```

| 节点 | 复用实现 | 失败策略 |
|---|---|---|
| `input_safety` | `safety.application.service.ensure_input_assessment` | 异常向上抛 → 执行 failed（fail-closed） |
| `safety_response` | `safety.application.responses` 静态话术 | 不调用模型 |
| `assemble_context` | 服务端配置（最小化：只放开关与 locale/时区） | 不越权补读 |
| `plan_intent` | 规则式能力选择 + 白名单过滤 | 未知能力丢弃并记 `warnings` |
| `memory_retrieval` | `memory.application.service` | 降级为 `memory_result.degraded`，不阻断对话 |
| `rag_retrieval` | `knowledge.application.retrieval` | 区分 `low`/`none`/`unavailable`，不伪造引用 |
| `merge_results` | 固定顺序拼装系统上下文块 | 结果确定、可重复 |
| `draft_response` | `ai.gateway` + `ai.prompts` | `ModelCallError`/配置错误 → 执行 failed（可重试标记沿用网关结论） |
| `output_safety` | `safety.application.service.assess_output_or_fail` | 命中限制替换为兜底文本；异常 fail-closed |

- 能力 fan-out 用条件边返回**节点名列表**（静态白名单 `routing.CAPABILITY_NODES`），
  零能力时直接进入 `merge_results`；不使用 `Send` 动态分发，避免把节点名交给模型。
- State 见 `agent_runtime/state.py`：只放服务端注入 ID、路由计划、检索摘要与最终文本；
  `warnings` 用 reducer 追加并截断到 20 条，防止 Checkpoint 无限增长。

### 5. 与事件表、SSE、取消的分工

- 文档的 `persist_and_emit` 节点**不放进图内**：消息落库、`agent_execution_events` 追加、
  分片推送与取消检查仍由 Worker（`conversation/application/executor.py`）在流式边界完成。
  理由：这三件事共用同一事务与同一 ORM 会话，图内节点并行执行时会跨线程共享会话；
  事件表本身已经是对外事件源，不需要第二套发布路径。
- 因此对外契约（SSE 事件类型、`sequence` 发号、`after_sequence` 续传、取消协作语义、
  幂等键固化）完全不变，前端与 API 层无改动。
- 节点不写业务事实表：检索记录（`retrieval_runs`）在节点内独立事务写入，
  回复消息落库后用 `public_id` 回填 `message_id`（`retrieval.attach_run_by_public_id`）。

### 6. 已知偏差与后续（§15.14）

| 项 | 现状 |
|---|---|
| L3 Memory/RAG 子图 | 未拆子图，按节点组实现（§15.1.3 允许 MVP 用受约束节点组） |
| L4 HITL `interrupt`/`resume` | 未实现；`waiting_user`/`expired` 状态与审批 API 留待工具审批阶段 |
| `authorize_actions` / `execute_actions` | 未入图；现有工具推荐只做只读建议，无副作用 |
| Growth/Practice、Proactive Care 子图 | 保持阶段 8/10 的 Service 直接调用，未迁入主图 |
| 节点级取消检查 | 仅流式边界检查；图内的模型调用/检索前后检查待与超时策略一并落地 |
| Checkpoint 加密与清理任务 | 未实现；当前靠 24 小时 TTL 回收，State 不含凭据与完整档案 |
| Token 逐片流式 | 仍为「完整生成 + 整体审查后发送」（§15.15 第 3 条的默认策略） |
| `current_node` / `waiting_since` 等审计列 | 未新增，执行进度仍以事件表为准 |

## 影响

- 新增依赖 4 个包与一个 Redis 8 实例；开发环境多一条 `docker compose up -d redis-checkpoint`。
- 每次执行多一次图编译缓存命中 + 若干 Checkpoint 写入；生成结果与事件流对客户端无变化。
- 执行可观测性提升：`agent_executions.thread_id` 可直接定位 Checkpoint 线程，
  便于后续做恢复、重放与调试。
- 若 Redis Checkpoint 数据丢失，仅失去图状态恢复能力，业务事实（消息、执行状态、事件）
  不受影响（§15.13.2 验收项）。

## 测试

`tests/test_agent_graph.py`：条件边白名单与零分支、`warnings` reducer 上限、主图节点清单、
Checkpointer 后端选择与 `thread_id` 生成、端到端执行记录 `thread_id` 与 Checkpoint 可读。
既有 `tests/test_conversation.py`、`tests/test_safety.py` 覆盖普通回合、SSE 续传、取消与危机分支。

# ADR 记录：Step 6 会话 / SSE 主链路的决策

依据 V2.3 §14.4（DDL）、§17.7（SSE 事件契约）、§18.2（执行记录）与用户裁定
「Step 6 不引入 LangGraph」，记录以下决策与偏差。

## ADR-011 本阶段不引入 LangGraph / Checkpointer

- 状态：Accepted（开发期）
- 日期：2026-12-21
- 背景：第十六部分要求先锁定 LangGraph 版本并完成 Checkpointer 选型评审（Redis vs MySQL），
  该评审尚未完成；同时 §18.2 的执行记录表是产品契约，不依赖编排框架。
- 决策：
  - 本阶段 `agent_executions` 不建 `thread_id` / `checkpoint_ns` 列，仅保留
    `graph_name` / `graph_version` / `status` / `trace_id` 等可迁移字段。
  - 断线恢复用自建 `agent_execution_events`（执行内 `sequence` 单调递增，
    与 SSE `id:` 一致）实现，等价于 Checkpointer 的"可重放事件流"能力。
  - 未来接入 LangGraph 时：`graph_name/graph_version` 直接映射图标识，
    事件表继续作为对外事件源（Checkpointer 存内部状态），表结构无需破坏性变更。
- 影响：当前"执行"是进程内同步生成，没有跨进程恢复与人工中断（interrupt）能力；
  这两项随 LangGraph 与任务队列一并落地。
  → 生成已迁入 Celery Worker（ADR-015），断线恢复仍由事件表承担；
  人工中断（interrupt）与 Checkpointer 选型仍未开始。

## ADR-012 回复生成器为占位实现（不接真实模型）

- 状态：Accepted（临时）
- 日期：2026-12-21
- 背景：模型供应商、参数、计费与安全策略均属待决项，本阶段只验证主链路。
- 决策：`conversation/application/responder.py` 提供确定性的 `plan_reply()`，
  输出固定支持性话术（分段返回，供 SSE 逐段推送），不调用任何外部模型，
  也不产出真实 `citation`（来源引用留给 RAG 阶段）。
- 影响：
  - `messages.model_provider="stub"`、`model_name="mindcare-stub-v0"`、`prompt_version="chat_v0"`，
    可在数据层区分占位回复；接入真实模型后替换同名字段，表结构不变。
  - `messages.token_output` 当前为字符数估算，不是真实计费 token。
  - 接入真实模型时只需替换 `plan_reply()`（保持"可迭代分片"语义），
    SSE、幂等、事件持久化均不需要改动。

## ADR-013 顺序号生成方式

- 状态：Superseded（由 ADR-016 取代，见 `0004-worker-async-and-sequences.md`）
- 日期：2026-12-21
- 决策：
  - `messages.sequence`：会话级 `MAX(sequence)+1`，写入前对 `conversations` 行
    `SELECT ... FOR UPDATE`，保证同一会话内严格单调、无空洞。
  - `agent_execution_events.sequence`：执行级 `MAX(sequence)+1`，执行只有单一写入者
    （当前为请求内生成器）。
- 影响：多 Worker 并发写同一会话时行锁会成为瓶颈（正确性不受影响）。
  转入任务队列后建议改为集中发号（Redis INCR 或独立 sequence 表），列语义不变。
  → 生成迁入 Worker 后已按 ADR-016 改为 Redis 集中发号。

## ADR-014 幂等键语义

- 状态：Accepted
- 日期：2026-12-21
- 决策：
  - `scope = user:{public_id}:{METHOD}:{path}`，避免跨用户 / 跨接口复用同一 key。
  - 请求摘要 = 规范化 JSON 的 SHA-256；同 key 不同摘要 -> 409 `idempotency_conflict`。
  - 首请求未完成时重复到达 -> 409 `idempotency_in_progress`（`retryable=true`）。
  - 流式请求在"用户消息 + 执行记录"落库后即固化响应（指向同一 `execution_id`），
    重放时按 `agent_execution_events` 重放事件，不重复生成。
  - 参数校验失败（如附件不存在）会删除本次幂等行，允许客户端修正后用同一 key 重试。
- 影响：幂等键 TTL 24 小时（`idempotency_keys.expires_at`），过期幂等键与 pending
  上传意图的清理已由 ADR-017 的 `maintenance` 任务承担。

## 补充：本阶段未覆盖的项

- 输入安全审核（Input Safety）与危机干预分级未接入，SSE 仅预留 `safety_notice` 事件类型。
  位置留在阶段 4 / 阶段 8，不在 Step 6 伪造规则。
- 消息附件仅做"归属 + 已扫描 + 未删除"校验，尚未做模型侧多模态解析。

## ADR-018 Step 6 收尾：会话 CRUD、取消执行、执行状态查询、上传意图幂等

- 状态：Accepted（开发期）
- 日期：2026-12-21
- 背景：Step 6 首版只覆盖"创建会话 / 发消息（SSE + 幂等）/ 消息列表 / 事件重放"，
  与 §13.5 接口清单和 DB-03 验收仍有四处缺口：
  1. 会话详情、改标题/归档、删除（`GET/PATCH/DELETE /conversations/{id}`）缺失；
  2. 页面要求的"取消当前执行"与 `GET /agent-executions/{id}` 状态查询缺失，
     同步模式超时返回 202 后客户端只能拿到事件流，没有轻量状态入口；
  3. `POST /files/upload-intents` 没有幂等键，DB-03 验收「上传幂等和失败补偿」未落地；
  4. 删除会话后 Worker 仍可能继续向该会话写入消息。
- 决策：
  - 会话 CRUD 全部复用 `get_conversation_scoped`（不存在/已删除 404、越权 403）；
    `PATCH` 只接受 `title` 与 `status=active|archived`，`status=deleted` 返回 422
    （删除必须走 `DELETE`）。
  - `DELETE /conversations/{id}` 为**软删除**：`status=deleted` + `deleted_at`，立即阻断访问；
    派生数据（消息/事件/附件）按保留策略异步清理，不在请求内级联删除。
  - 删除会话时把该会话内 `queued/running` 的执行一并置为 `cancelled`
    （`finished_at` + `execution_status` 事件），避免 Worker 写入已删除会话。
  - `POST /conversations/{id}/cancel` 取消最近一个未完成执行；无可取消执行返回
    **409 `no_active_execution`**（状态冲突语义，重复取消不会被当成成功）。
    取消是**协作式**的：执行器在每个 `content_delta` 提交后 `refresh` 执行状态，
    命中 `cancelled` 即停止生成，把助手消息置为 `cancelled`。
  - `GET /agent-executions/{id}` 返回 `status/error_code/时间戳/output_message_id/last_sequence`，
    `last_sequence` 可直接作为 `/events?after_sequence=` 的续传游标；不返回 Prompt 或工具信息。
  - 上传意图幂等：`POST /files/upload-intents` **要求** `Idempotency-Key`（与所有副作用 POST 一致）。
    幂等行只存 `file_public_id`，**不存预签名 URL**（URL 短时且属敏感信息）；
    重放时按 `file_public_id` 重新签发 PUT URL，因此 `file_id` 稳定、URL 可刷新。
    同一 Key 不同请求体 -> 409 `idempotency_conflict`；意图已被清理/失效 -> 409 `upload_intent_expired`；
    声明校验失败 -> 删除本次幂等行（失败补偿），客户端修正后可用同一 Key 重试。
  - 新增 SSE 事件类型 `execution_status`（§17.7 允许事件），用于取消等状态变更。
- 影响：
  - 前端可完成"会话历史 + 重命名/归档/删除 + 取消生成 + 断线后查状态续传"闭环。
  - `POST /files/upload-intents` 变为必须带 `Idempotency-Key`（400 `idempotency_key_required`），
    属接口契约变更，README 已同步；旧调用方需补请求头。
  - 无模型/迁移变更：所有字段与索引沿用 DB-03 首版（`alembic check` 零漂移）。
- 未做：会话消息级联删除的异步任务、消息重新生成（regenerate）、消息反馈（feedback）
  与 `POST /agent-executions/{id}/resume`（Interrupt 相关，属 HITL 阶段）。


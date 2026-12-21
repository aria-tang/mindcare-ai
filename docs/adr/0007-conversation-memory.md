# ADR-021 / ADR-022：Conversation Memory 实现口径与索引一致性

- 状态：已接受（开发期）
- 日期：2026-12-21
- 适用阶段：阶段 6（Step 8）

## 背景

总文档 §4.4 / §4.6 / §5.3 / §13.6 / §21.5 定义了 Conversation Memory 的完整形态：
候选提取 → 敏感识别 → 用户确认 → 原子记忆 → 向量检索 → 版本与来源 → 删除与索引失效。
阶段 6 的硬约束是：

1. 开发期**不得调用外部模型或外部 embedding 服务**（数据本地化红线，沿用 ADR-019）；
2. 记忆必须是"用户可查、可纠正、可删除"的事实，模型推测不得静默成为用户事实；
3. 删除后旧向量不得再被检索命中；
4. 本次范围内 Milvus 语义检索与 RAG（阶段 7）尚未接入。

## 决策

### ADR-021：阶段 6 采用"本地规则提取 + MySQL 关键词检索"

- **Extractor**：`memory/domain/policy.py` 内的确定性规则（第一人称偏好/目标/居住/关系句式），
  不调用模型；只解析**用户消息**，助手输出不参与提取，因此不存在"模型推断自动入库"路径。
  领域层保留 `MemorySourceType.MODEL_INFERRED` 与 `CandidateOperation`，自动保存白名单
  （`allows_auto_save`）显式排除非 `user_stated` 来源，供阶段 7 接入模型提取时复用。
- **敏感性识别**：关键词 + 手机号正则；命中 `restricted`（自伤/自杀相关）一律不自动保存；
  命中 `sensitive`（健康、联系方式、财务）必须**逐条确认**，且需要 `sensitive_memory` 授权，
  未授权时连候选都不落库。
- **检索**：MVP 为 MySQL 结构化条件 + 关键词（CJK 走「整词 + 二元组」LIKE），
  严格 `user_id` + `status=active` + 有效期过滤；结果写 `memory_access_logs` 留痕。
  检索异常在 Worker 内被吞掉并记日志，不阻断一般对话，也绝不以"假装记得"兜底。
- **摘要**：阶段摘要为规则式抽取（最近 N 条消息首句），逐条写 `memory_summary_sources`，
  摘要不可取代原始记忆与原始消息。
- **授权**：补齐 `consent_records` 的 `long_term_memory` / `sensitive_memory` 两个范围与
  `GET/POST /api/v1/consents` 最小接口（阶段 3 只落了表与枚举）。记忆开关
  `memory_settings` 默认关闭，开启前必须已授权。

### ADR-022：删除先阻断检索，索引一致性交给 Outbox

- `memories` 是唯一权威源；`index_status` 只表达"待同步/待删除"，不伪造"已同步"。
- 删除为逻辑删除：同一事务内 `status=deleted` + `index_status=delete_pending` +
  `outbox_events(memory.index.delete)`；检索入口按 `status=active` 过滤，因此**旧向量即使残留
  也不会被使用**（阶段 7 的向量检索必须先回表校验状态）。
- `outbox_events` 为通用表（聚合类型/ID、事件类型、payload、状态、可用时间、重试次数），
  阶段 7 增加发布器与 Milvus 消费，本次不实现消费者，避免"假消费"。

## 影响与限制

- 记忆覆盖度受规则词表限制：非典型表述不会提取（漏记），同义改写会产生新候选（可能重复），
  评估集与阈值见 `tests/test_memory_eval.py`（precision/recall ≥ 0.85，输出误记率/漏记率）。
- 关键词检索不是语义检索，同义表述可能召回失败；阶段 7 接入 embedding + rerank 后替换。
- 阶段摘要目前由规则拼装，非模型摘要；阶段 7 若改为模型摘要，需要新增 Prompt 版本与来源校验。
- 记忆进入上下文的方式为附加一条 `system` 消息（最多 `MEMORY_CONTEXT_MAX_ITEMS` 条），
  Prompt 主模板版本未变更。

## 验收（已通过）

- 授权/开关：未授权开启返回 `403 consent_required`；默认关闭时任何回合都不写记忆。
- 敏感：默认不自动保存，必须在 `pending` 列表确认后才进入检索；撤回敏感授权后不再落库候选。
- 用户控制：列表/详情/版本/PATCH 纠正（乐观锁 409）/确认/拒绝/删除均可用；跨用户 403。
- 删除：接口返回 204 后检索立即为空，`index_status=delete_pending` 且 Outbox 存在删除事件。
- 摘要：达到 `MEMORY_SUMMARY_MIN_MESSAGES` 后生成，来源序号数量与 `message_count` 一致。
- 回归：`uv run pytest -q`（88 passed）、`uv run ruff check backend apps tests database`、
  `uv run alembic check` 均通过。

## 后续

阶段 7（Knowledge/RAG）需要：embedding/rerank Provider、Milvus 集合与 Outbox 发布器、
知识库摄取链路，以及把记忆与知识检索合并为统一的上下文预算管理。

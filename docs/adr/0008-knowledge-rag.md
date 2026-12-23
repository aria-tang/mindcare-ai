# ADR-023 / ADR-024：Knowledge RAG 本地化实现与索引一致性

- 状态：已接受（开发期）
- 日期：2026-12-22
- 适用阶段：阶段 7（Step 9）

## 背景

总文档 §4.5 / §5.3 / §13.7 与阶段 7 验收要求：

1. 原始文件只存 MinIO，MySQL 存文档/版本/Chunk/任务/检索记录；
2. 支持解析、分块、embedding、Milvus Collection、过滤检索、rerank 与质量评估；
3. 文档更新不得混用新旧版本；删除后旧索引不得继续返回；
4. 无结果/低质量时不得伪造引用；
5. 索引同步失败可重试、可告警、可对账，且向量能由源数据重建；
6. 开发期沿用 ADR-019：**不调用外部 LLM / embedding 服务**。

## 决策

### ADR-023：本地确定性 Embedding + 规则解析/分块 + 本地词面 Rerank

- **Embedding**：`ai/embeddings.py` 实现 `local-hash-v1`：ASCII 词 + CJK 单字 + CJK 二元组，
  blake2b 稳定哈希到 256 维，`1+log(tf)` 加权后 L2 归一化，余弦即点积。
  跨进程确定性（不用 Python 内置 hash），因此 Milvus 向量随时可由 `knowledge_chunks.content` 重建。
  升级真实 embedding 时必须提升 `EMBEDDING_MODEL` 并重建索引，旧向量按版本号区分。
- **解析**：`knowledge/infrastructure/parser.py` 支持 `md/txt`（UTF-8）与 `pdf`（pypdf 按页提取）；
  图片/扫描件明确失败（`pdf_no_text` / `unsupported_format`），不做 OCR 猜测。
- **分块**：`knowledge/domain/chunking.py` 按空行段落 + 句子边界装箱（默认 400 字符、重叠 60），
  Chunk 保留 `page_from/page_to` 与 Markdown 标题路径，供引用定位。
- **Rerank**：`knowledge/domain/ranking.py` 融合向量分（0.6）与本地词面覆盖率（0.4），
  质量阈值 `KNOWLEDGE_MIN_RELEVANCE` / `KNOWLEDGE_HIGH_RELEVANCE` 可配置；
  `none/low` 一律不产生 citations。
- **Milvus**：`knowledge/infrastructure/vector_store.py` 只存主键、向量与过滤字段
  （`version_id/document_id/knowledge_base_id`），不存正文；集合
  `MILVUS_COLLECTION_KNOWLEDGE`（知识）与 `MILVUS_COLLECTION_MEMORY`（阶段 6 记忆事件消费）。

### ADR-024：MySQL 为唯一事实源，Outbox 发布 + 对账 + 重建

- **写入**：摄取 Worker 按版本快照从 MinIO 读取文件 → 解析 → 分块 → 写 `knowledge_chunks`
  （`index_status=pending_sync`）→ 版本 `published` 且 `documents.published_version` 切换 →
  同一事务写 `outbox_events(knowledge.version.index)`。旧版本置 `superseded` 并写
  `knowledge.version.delete`，索引清理异步执行。
- **检索校验**：Milvus 只负责召回；命中后必须回 MySQL 校验
  `document=active`、`version=published`、`version.version=published_version`、Chunk 未删除。
  因此**旧版本/已删除文档的残留向量不可能被使用**，删除先在 MySQL 阻断检索。
- **发布器**：`knowledge/application/index_sync.py` 消费 `knowledge.version.index/delete`、
  `knowledge.document.delete` 与阶段 6 的 `memory.index.upsert/delete`；事件按 id 顺序处理，
  但处理时回读权威状态，乱序也幂等。失败按指数退避（上限 300s）重试，超过
  `OUTBOX_MAX_ATTEMPTS` 进入死信（`last_error_code=dead_letter` + error 日志）；
  `processing` 使用 `available_at` 租约，Worker 崩溃后自动回收。
- **对账**：`reconcile_index` 逐发布版本比较 MySQL Chunk 与 Milvus 主键：缺失重新入队、
  多余删除、状态回写 `synced`；`full=True` 时全量扫描孤儿向量。重建接口先按当前发布版本
  重新登记事件，可选择先清空集合。
- **引用**：仅当质量 `ok/high` 时，将 Chunk 摘要写入 `message_sources` 并推送 SSE `citation`
  事件；`retrieval_runs/retrieval_run_items` 记录参数、候选分与是否使用，`message_id` 在回复
  落库后回填。低质量时只给模型一句"资料不足、禁止编造引用"的降级指令。
- **评估**：`tests/data/rag_eval_set.json` 为人工标注评估集，
  `domain/evaluation.py` 计算 Recall@K / MRR / nDCG@K（二值增益）与 top1 人工相关性；
  离线评估在 `tests/test_rag_eval.py` 执行，在线评估可用
  `application/evaluation.evaluate_live` 并落 `retrieval_evaluations`。

## 阶段 6 补充：内容审核与可见性门禁

- **决策**：知识文档的检索可见性由两个条件共同决定——`status=active`（已发布）
  且 `review_status=approved`（审核通过）。`knowledge_documents` 新增
  `review_status/reviewed_by_admin_id/reviewed_at` 与来源元数据
  （`source_title/source_publisher/source_url/source_published_on/applicable_scope/copyright_note`）；
  审核动作追加写入 `knowledge_document_reviews`，不覆盖历史结论。
- **内容变更即失效**：发布新版本时 `review_status` 自动回到 `pending`，
  避免旧审核结论覆盖新内容；下架（`archive`）立即退出检索范围。
- **落地方式**：内容以 `backend/mindcare/content/packs` 为单一数据源，
  由 `python -m mindcare.content` 幂等导入（MinIO 原文 → 摄取 → 审核通过 → 索引同步）。
- **影响**：检索门禁从「发布即可见」变为「发布 + 审核」；存量文档默认 `draft`
  不会自动上线，需按流程重新审核。

## 影响与限制

- 哈希词袋 embedding 不具备真正语义泛化：同义改写（"睡不着" vs "入睡困难"）召回有限，
  评估集指标只代表当前本地实现；替换真实 embedding 后需要重跑评估与重建索引。
- PDF 只提取文本层，表格/扫描件不做结构化解析；图片内容不进入索引。
- Milvus Collection 使用动态字段（仅过滤所需字段），生产建议固定 schema 并配置独立凭证。
- 知识文档是管理端发布的全局内容，检索过滤维度为知识域（`knowledge_bases`）；
  用户私有数据仍只存在记忆模块，不进入知识集合。
- 会话回复通过附加 `system` 消息注入资料，Prompt 主模板版本不变；引用事件为新增事件类型，
  客户端需按 `citation` 渲染来源。
- 开发期 `CELERY_TASK_ALWAYS_EAGER` 可能让摄取在请求内同步执行；Broker 不可用时任务保持
  `queued`，管理端可重试，不会伪造成功。

## 验收（对应阶段 7）

- 原始文件仅存 MinIO：迁移不含二进制列，摄取从 `file_objects.object_key` 读取并校验 SHA-256。
- 版本切换：`tests/test_knowledge.py::test_version_switch_and_delete_never_return_old_index`
  删除向量后旧主题不再返回，新主题仅返回 v2。
- 删除阻断：文档逻辑删除后检索 `none`，Milvus 中该文档主键为空。
- 过滤：传入不存在的知识域返回无结果；`test_ingestion_publishes_and_retrieval_is_scoped`。
- 不伪造引用：低质量/无结果 `citations=[]`，`retrieval_runs.result_count=0`。
- 同步可靠性：`test_outbox_retries_then_reconcile_repairs_index` 覆盖失败退避、成功重试、
  缺失补索引与多余向量删除。
- 评估集：`tests/test_rag_eval.py::test_eval_set_meets_baseline`（Recall@3 / MRR / nDCG@3）。

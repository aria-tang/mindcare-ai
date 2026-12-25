# MindCare AI

智能心理咨询问答系统。产品与技术基线见 `../MindCare_AI_PRD_Technical_Design_V1.0.md`。

## 环境要求

- Python **3.13**（由 uv 自动安装管理）
- [uv](https://docs.astral.sh/uv/) ≥ 0.5
- Docker Desktop（Step 2 起需要）

## 快速开始

```powershell
cd "\Mindcare Agent\Project\mindcare-ai"
# 激活（Windows）
.venv\Scripts\activate

# 安装 Python 3.13 并同步依赖（首次会自动下载 Python 3.13）
uv python install 3.13
uv sync

# 验证
uv run python -V
uv run pytest -v

# 启动 API
uv run uvicorn apps.api.main:app --reload --port 8000
# 打开 http://localhost:8000/health
# Worker
uv run celery -A apps.worker.main:celery_app worker -Q ai,indexing,maintenance,notification --pool=solo -l info
# beat（-s 指到临时目录，避免在仓库根目录留下 celerybeat-schedule）
uv run celery -A apps.worker.main:celery_app beat -l info -s "$env:TEMP\mindcare-celerybeat-schedule"
# 前端
cd apps/web; npm run dev
# 普通用户登录url
http://localhost:5174/login
# 管理员登录url
http://localhost:5173/admin/login
```

## 基础设施（Step 2）

端口已统一 +10 偏移，避免与本机其他项目冲突，且仅绑定 127.0.0.1：

| 服务 | 宿主机端口 | 容器端口 |
|---|---|---|
| MySQL | 3316 | 3306 |
| Redis | 6389 | 6379 |
| Redis（LangGraph Checkpoint） | 6390 | 6379 |
| MinIO S3 / Console | 9010 / 9011 | 9000 / 9001 |
| Milvus SDK / 健康检查 | 19540 / 9101 | 19530 / 9091 |
| Attu（可选 GUI） | 8011 | 3000 |

Checkpoint 实例单独部署（`redis:8-alpine`，内置 RedisJSON + RediSearch，`noeviction`）：
`redis:6-alpine` 不被 `langgraph-checkpoint-redis` 支持，缓存/队列实例保持不变（ADR-030）。

```powershell
docker compose up -d            # 启动 MySQL/Redis/MinIO/etcd/Milvus（全部复用本地已有镜像）
docker compose ps               # 期望全部 healthy
uv run python infrastructure/scripts/check_infra.py   # 四项连通性校验
docker compose --profile tools up -d attu             # 可选：Milvus GUI (localhost:8011)
```

数据库账号：`mindcare_admin`（应用账号，仅对 `mindcare` 库有权限）。

## 数据库迁移（Step 3 / DB-01、DB-02）

```powershell
uv run alembic upgrade head     # 空库升级
uv run alembic current          # 应输出 a9d80a9dfa3b (head，含主图 thread_id)
```

## 鉴权与文件接口（Step 5）

前台（audience=`mindcare-user`）：`/api/v1/auth/{register,login,refresh,logout}`、
`/api/v1/auth/sessions`（列表）、`DELETE /api/v1/auth/sessions/{public_id}`、
`POST /api/v1/auth/logout-all`、`/api/v1/me`
后台（audience=`mindcare-admin`）：`/api/v1/admin/auth/{login,refresh,logout,me}`

文件（响应契约见 ADR-008）：
1. `POST /api/v1/files/upload-intents` 创建上传意图（**必须带 `Idempotency-Key`**，返回预签名 PUT URL，15 分钟有效；重放复用同一 `file_id` 并重新签 URL）
2. 客户端直传 MinIO
3. `POST /api/v1/files/{public_id}/complete` 完成确认（服务端 stat + 内容扫描，`scan_status=clean` 后才可用）
4. `GET /api/v1/files/{public_id}/download-url`、`GET /api/v1/files`、`DELETE /api/v1/files/{public_id}`

- JWT 密钥 `JWT_SECRET` 仅存本地 `.env`，不入库、不提交 Git；生产由 Secret 注入。
- 公共 ID 统一 UUIDv4（`CHAR(36)`）；内部主键仍为自增 BIGINT，不对外暴露。
- 文件白名单：`pdf / md / jpg / png`；前端限制 10MB（`frontend_max_bytes`），后端硬上限 20MB（`server_max_bytes`）。
- `scan_status=clean` 的扫描器口径 = 扩展名 + MIME + 魔数 + 大小 + Markdown UTF-8，**不含病毒扫描**（ADR-007）。
- 上传意图的预签名 URL 15 分钟有效；超过「TTL + 1 小时」仍为 `pending` 的意图由
  `maintenance` 任务软删除，此后 `complete` 返回 404（ADR-017）。
- 创建管理员：`uv run python infrastructure/scripts/create_admin.py admin 'Adm1n!Secur3' super_admin`

## 会话与流式对话（Step 6）

- `POST /api/v1/conversations`、`GET /api/v1/conversations`（POST 需 `Idempotency-Key`）
- `GET/PATCH/DELETE /api/v1/conversations/{id}`：详情 / 改标题与归档（`title`、`status=active|archived`）/
  软删除（立即 404，并取消该会话内未完成执行）
- `GET /api/v1/conversations/{id}/messages?after_sequence=&limit=`（会话内 `sequence` 升序）
- `POST /api/v1/conversations/{id}/messages`：必须带 `Idempotency-Key`；
  `response_mode=stream` 或 `Accept: text/event-stream` 返回 SSE，否则同步返回完整结果
- `POST /api/v1/conversations/{id}/cancel`：取消当前执行（无进行中执行返回 409 `no_active_execution`）
- `GET /api/v1/agent-executions/{id}`：执行状态 + `last_sequence` 续传游标
- `GET /api/v1/agent-executions/{id}/events?after_sequence=&follow=`：断线恢复，
  也支持 `Last-Event-ID` 请求头（取二者较大值）

SSE 事件：`message_start` / `content_delta` / `citation` / `safety_notice` / `message_complete` /
`execution_status`（取消等状态变更）/ `error`，
每个事件带 `event_id`、`sequence`、`execution_id`，`id:` 行与 `sequence` 一致。
事件先落库再推送，因此任何时刻断开都能按序列重放（ADR-011）。

注意：`citation` 只在知识检索质量为 `ok/high` 且已索引到 Milvus 时产生（阶段 7）；
回复由 Model Gateway 调用 `.env` 配置的真实模型生成（ADR-0014）。

## 模型网关与 Safety（Step 7 / 阶段 5）

- 业务模块只调用 `mindcare.ai.gateway.ModelGateway`；Provider 登记在
  `backend/mindcare/ai/providers/`：默认 `deepseek`（OpenAI-compatible，ADR-0014），
  `stub` 仅用于单元测试与离线回退。
  配置项：`MODEL_PROVIDER` / `MODEL_PROFILE` / `MODEL_NAME` / `MODEL_VERSION` /
  `MODEL_TIMEOUT_SECONDS` / `MODEL_MAX_ATTEMPTS` / `MODEL_RETRY_BACKOFF_SECONDS`。
- 真实模型凭证沿用本地 `.env` 既有变量名：`DEEPSEEK_API_KEY` / `DEEPSEEK_BASE_URL` /
  `DEEPSEEK_MODEL`（`MODEL_NAME` 留空时回落到 `DEEPSEEK_MODEL`）。
  密钥只从环境/Secret 注入，代码、日志、接口与调用记录都不包含其值。
- 超时、有限重试（仅超时/限流/不可用）、错误分类由 Gateway 统一处理；
  未登记 Provider 或 `deepseek` 缺少凭证直接落 `model_configuration_error`，
  不静默降级为 `stub`。
- 多轮上下文：`draft_response` 注入本会话最近 `CONVERSATION_HISTORY_MAX_MESSAGES`
  条历史（受 `CONVERSATION_HISTORY_MAX_CHARS` 限制）；历史只在请求内读取，
  不写入 AgentState / Checkpoint。
- Prompt 模板在 `backend/mindcare/ai/prompts/*.md`，版本写在文件头；
  当前系统模板为 `SYSTEM_BASE@2026.12.1`，版本号写入消息与调用日志。
- 每次模型调用（含失败）写 `model_call_logs`：Provider、模型版本、Prompt 版本、
  Token、延迟、尝试次数、错误码；不存 Prompt 正文与用户消息。
- 测试通过 `tests/conftest.py` 强制 `MODEL_PROVIDER=stub`，测试进程永不外呼真实模型。
- Safety 输入检查在请求线程内同步执行：检查异常返回 **503 `safety_unavailable`**
  （`retryable=true`），不产生消息、不消耗幂等键。
- 输入命中 S3/S4：跳过模型，返回静态危机支持文案 + `safety_notice(category=crisis_support)`；
  输出命中诊断/用药/疗效承诺/虚假救援话术：整段替换为安全说明 +
  `safety_notice(category=output_restricted)`；输出复审在推送任何 `content_delta` 前完成。
- 评估写入 `safety_assessments`（来源、策略版本、决策、等级、规则编码），
  不存原始敏感文本；策略版本为 `safety-policy-2026.12-v0`（draft，待专业评审）。
- 当前限制：输出先完整生成再分片推送（无 token 级流式）；上下文窗口裁剪、
  embedding/rerank、地区化危机资源与人工升级留待后续阶段（ADR-019 / ADR-020）。

## Conversation Memory（Step 8 / 阶段 6）

长期记忆默认**关闭**，必须先授予授权再开启，配置项：`MEMORY_AUTO_SAVE_NORMAL` /
`MEMORY_RETRIEVAL_LIMIT` / `MEMORY_CONTEXT_MAX_ITEMS` / `MEMORY_SUMMARY_MIN_MESSAGES`；
混合检索参数见下文「混合检索」。

- 授权：`GET/POST /api/v1/consents`（`long_term_memory`、`sensitive_memory` 为独立范围，
  记录追加不覆盖，状态取最后一次）。
- 开关：`GET/PATCH /api/v1/memory/settings`；开启前无授权返回 `403 consent_required`。
- 管理：`GET /api/v1/memories?status=&category=&q=`、`GET /api/v1/memories/pending`、
  `GET /api/v1/memories/{id}`、`GET /api/v1/memories/{id}/versions`、
  `PATCH /api/v1/memories/{id}`（内容/分类，需 `expected_version`，冲突 409）、
  `POST /api/v1/memories/{id}/confirm`、`POST /api/v1/memories/{id}/reject`、
  `DELETE /api/v1/memories/{id}`（逻辑删除，204）。
- 摘要：`GET /api/v1/memory/summaries?conversation_id=`，含来源消息 `sequence` 列表。
- 提取为本地规则（ADR-021）：只解析用户消息，普通偏好可自动保存；健康/联系方式/财务等敏感
  候选必须逐条确认，受限（自伤相关）候选不自动保存；未授权敏感范围时连候选都不落库。
- 检索为 MySQL 关键词 + Milvus 向量混合召回（`memory/application/*`）：
  权限统一校验（授权/开关/敏感授权）→ 关键词候选 + 向量 Top-K → 按 Memory ID 合并去重 →
  按 `user_id` 回查 MySQL 权威数据 → 状态/有效期/敏感性过滤 → 相关性评分与分级 →
  低分丢弃 → 构建上下文；结果写 `memory_access_logs`，检索 Trace 写入
  `memory_result.retrieval`（候选数、过滤原因、注入记忆与分数、降级原因）。
- 评分：`0.35 × keyword + 0.50 × vector + 0.10 × type + 0.05 × freshness`；默认
  `>= 0.60` 高相关、`>= 0.40` 谨慎注入、`< 0.40` 丢弃，另设证据门槛
  （keyword ≥ 0.50 或 vector ≥ 0.75），避免弱相关仅靠 type/freshness 基线被注入。
  参数可经 `MEMORY_SCORE_WEIGHT_*` / `MEMORY_INJECT_*_THRESHOLD` /
  `MEMORY_STRONG_*_THRESHOLD` / `MEMORY_FRESHNESS_HALF_LIFE_DAYS` 覆盖，评估集见
  `tests/test_memory_eval.py`。
- 降级：Embedding/Milvus 异常时只跑关键词检索，权限检查不跳过；本轮告警
  `memory_vector_degraded`。
- 删除先阻断检索（`status=deleted`），并写 `outbox_events(memory.index.delete)`；
  `mindcare.memory.publish_outbox` 每 30s 消费 `memory.index.upsert|delete`，写入/删除
  Milvus 前先回读 MySQL 当前版本，因此重放/乱序旧事件不会覆盖新版本，失败按退避重试。
- 回合结束时由 Worker 异步提取候选并刷新阶段摘要，失败不影响已完成的回复与终态。

## Knowledge 与 RAG（Step 9 / 阶段 7）

存储职责：原始文件只进 MinIO；MySQL 存知识域/文档/版本/Chunk/摄取任务/检索记录；
Milvus 只存向量与必要元数据（Chunk 公共 ID 即主键），可随时由 MySQL 重建。

- 管理接口（`admin:knowledge:read|write`）：`POST/GET /api/v1/admin/knowledge/bases`、
  `POST/GET /api/v1/admin/knowledge/documents`、`GET /documents/{id}`、
  `POST /documents/{id}/versions|archive|restore|reindex`、`DELETE /documents/{id}`（204）、
  `GET /ingestion-jobs/{id}`、`POST /ingestion-jobs/{id}/retry`、
  `POST /index/rebuild`、`POST /index/reconcile`、`GET /retrieval-runs`、`GET /evaluations`。
- 摄取链路：`POST /documents` 建文档 + 版本 + 任务，投递 Celery `indexing` 队列解析
  （md/txt/pdf，pypdf 抽文本），分块后**只写 MySQL Chunk（`pending_sync`）与 Outbox
  `knowledge.version.index`**，不在请求/任务事务内调用 Milvus。
- 版本切换：同一文档只允许一个 `published` 版本，新版本发布时旧版本转 `superseded`
  并写 `knowledge.version.delete`；检索按 `published_version` 过滤并回表校验，
  旧版本残留向量不会被返回。删除文档同理：先失效发布版本，再异步删索引。
- 同步一致性（ADR-024）：`mindcare.knowledge.publish_outbox` 由 beat 每 30s 触发，
  回读 MySQL 权威状态做幂等 upsert/delete；失败按指数退避（上限 300s，最多
  `OUTBOX_MAX_ATTEMPTS` 次）转死信并记 `outbox.dead_letter` 告警；
  `reconcile_index` 每小时对账（补缺失、删多余/孤儿、回写 `synced`），
  `POST /index/rebuild` 支持全量重建（可 `drop_index`）。
- 检索与引用：`search_ranked` 走 Milvus 向量召回 + 本地词面 rerank（向量权重
  `KNOWLEDGE_RERANK_VECTOR_WEIGHT`），按 `KNOWLEDGE_MIN_RELEVANCE` /
  `KNOWLEDGE_HIGH_RELEVANCE` 判定 `none/low/ok/high`；只有 `ok/high` 才写
  `message_sources` 并推送 SSE `citation` 事件，`none/low` 不伪造引用，
  而是给模型一条降级说明。Milvus 不可用时降级为 `index_unavailable`，不阻断回复。
- Embedding（Phase 2 / ADR-0015）：默认本地 **BGE-M3 dense（1024 维）**，
  模型目录由 `BGE_M3_MODEL_PATH` 指定，进程内单例加载，批量编码；
  维度与 `EMBEDDING_DIM` 不一致时抛 `EmbeddingUnavailableError`，
  检索降级为 `embedding_unavailable`（不伪造引用、不阻断对话）。
  `local-hash-v1`（256 维，ASCII 词 + CJK 单字/二元组 + blake2b）保留给离线单测与回退。
  Milvus 集合按模型版本命名（`mindcare_knowledge_chunks_bge_m3_v1` /
  `mindcare_memory_vectors_bge_m3_v1`），旧 256 维集合保留作为回滚路径。
  rerank 仍为本地词面实现（`local-lexical-v1`），不调用外部服务。
- 质量评估：`tests/data/rag_eval_set.json`（3 篇文档、5 条人工标注 query，含 human_top1）
  与 `tests/test_rag_eval.py` 输出 Recall@K / MRR / nDCG@K 基线；
  `GET /api/v1/admin/knowledge/evaluations` 查看历史评估记录。

## Tool Library 与 Recommendation（Step 10 / 阶段 8）

分层工具库：分类 -> 工具元数据 -> 版本内容 -> 专业审核 -> 发布；推荐只读取
「已发布工具 + 已审核发布版本」，并记录工具版本、理由码与策略版本（ADR-025）。

- 管理接口（`admin:tools:read|write`）：`POST/GET /api/v1/admin/tools/categories`、
  `POST/GET /api/v1/admin/tools`、`PATCH /tools/{id}`、
  `POST /tools/{id}/versions`、`POST /versions/{vid}/submit|review|current`、
  `POST /tools/{id}/publish|disable`、`GET /analysis/feedback`、
  `GET /executions`、`GET /approvals`、`POST /approvals/{id}/decision`。
- 状态机：工具 `draft -> reviewing -> published -> disabled`；版本
  `draft -> pending -> approved / rejected`。发布前必须有 `approved` 版本，
  未审核版本不得成为当前版本；下架立即从用户列表与推荐候选中消失。
- 用户接口：`GET /api/v1/practice-tools/categories`、`GET /practice-tools`、
  `GET /practice-tools/{id}`、`GET /recommendations?surface=home|explore`、
  `POST /recommendations/{id}/feedback`（`accept|ignore|defer|reject`）、
  `GET /recommendations/history`。
- 推荐过滤顺序：候选（published + approved）-> Safety 阻断（restrict/block/escalate
  或 S3/S4）-> 禁忌（风险等级/人群/未授权范围）-> 拒绝抑制（默认 30 天）-> 打分。
  Safety 阻断返回空推荐，不做降级推荐；风险等级、禁忌与审核状态以服务端为准。
- 理由码与可解释性：`goal_match` / `condition_match` / `low_difficulty` /
  `short_duration` / `history_accepted` / `risk_appropriate` / `non_personalized`；
  每条推荐落 `strategy_version=tool-rec-2026.12-v1`、`rank_score`、`context_snapshot`
  与 `risk_check`。
- 授权：个性化推荐使用 `sensitive_data_processing` 授权；未授权时只返回非个性化通用
  推荐并标记 `no_personalization_consent`，不使用个人情境。用户拒绝后不重复推送、
  不升级话术（不施压）。
- 配置项：`TOOL_RECOMMENDATION_LIMIT` / `TOOL_RECOMMENDATION_SUPPRESSION_DAYS`。
- 离线评估：`tests/data/tool_rec_eval_set.json`（5 条情境样本，含期望与禁止工具），
  `tests/test_tools.py::test_offline_evaluation_set_reproducible` 输出 precision@k，
  要求禁忌违规 `= 0`；指标不代表临床疗效。

### 工具执行门禁（§15.8 / ADR-026）

- 白名单 `tool_registry`：记录版本、输入/输出 Schema、风险分级 T0–T4、所需授权范围、
  是否必须审批、超时与幂等策略；未注册/禁用工具一律拒绝。
- 风险分级：`T0/T1` 可直接执行；`T2/T3` 必须审批（`tool_approvals`，30 分钟有效）；
  `T4` 一律拒绝，即使审批通过也不执行；禁止任意 SQL/Shell/URL 与动态代码。
- 执行记录 `tool_executions` 只保存参数键与截断值、输出摘要、耗时与错误码；
  `practice.recommend` 支持幂等键复用，超时置 `timeout` 不伪造成功。
- 当前仅 `knowledge.search`、`practice.recommend` 有内部 handler；T2/T3 示例工具
  未实现执行器时批准后明确 `failed(handler_missing)`。

## Practice 与效果追踪（Step 11 / 阶段 9）

练习会话全链路：创建（门禁）-> 开始/暂停/继续/完成/跳过/放弃 -> 过程事件 -> 反馈 ->
历史统计 -> 导出（ADR-027）。

- 用户接口（均限本人数据）：`POST /api/v1/practice/sessions`、`GET /sessions`、
  `GET /sessions/{id}`、`POST /sessions/{id}/start|pause|resume|complete|skip|abandon`、
  `POST /sessions/{id}/steps`、`POST /sessions/{id}/feedback`、
  `GET /sessions/stats`、`GET /sessions/export`、`GET /practice/scales`。
- 创建门禁：工具 `published` + 版本 `approved` + `confirmed=true` + 未命中禁忌/缺失授权，
  否则 422（`practice_tool_unavailable` / `practice_confirmation_required` /
  `practice_contraindicated`）；跨用户一律 404（不区分不存在与越权）。
- 状态机：`pending -> in_progress -> paused <-> in_progress -> completed/skipped/abandoned`；
  动作绑定来源状态（如 resume 仅能从 paused），终态后拒绝；重复完成幂等返回既有终态，
  不重复写事件、不累加版本。
- 过程事件 `practice_session_events` 追加写，`(session_id, event_key)` 唯一保证重放幂等；
  步骤事件 `STEP_STARTED/STEP_COMPLETED` 仅在 `in_progress` 可写。
- 反馈量表（1–5，方向见 `GET /practice/scales`）：有用性、难度、练习前后心情、是否愿意再练；
  每会话一份可更新；**自评变化不等同临床疗效或因果证明**。
- 历史统计按工具聚合，返回 `period`、`sample_size` 与固定免责声明；默认最近 30 天，
  **不输出疗效结论**；导出为本人 JSON 记录，附时间范围。
- 说明：文档 §5.2 的 `practice_step_records / practice_progress` 不单独建表，
  分别由过程事件与实时聚合承载（ADR-027）。

## 主动关怀与站内通知（Step 12 / 阶段 10）

关怀计划与触发：偏好 -> 计划（定时/情境）-> 任务排期 -> 投递前复核 -> 站内通知 ->
互动留痕 -> 反馈（ADR-028）。

- 用户接口：`GET /api/v1/care/overview`、`GET|PATCH /api/v1/care/preferences`、
  `GET|POST /api/v1/care/plans`、`GET|PATCH /care/plans/{id}`、
  `POST /care/plans/{id}/pause|resume|cancel`、`POST /api/v1/care/events`、
  `GET /api/v1/care/tasks`、`GET /api/v1/care/tasks/{id}`、
  `POST /api/v1/care/tasks/{id}/feedback`、`GET /api/v1/care/interactions`。
- 通知接口：`GET /api/v1/notifications`（类型/未读过滤 + 分页）、`GET /notifications/unread-count`、
  `GET /notifications/{id}`、`POST /notifications/{id}/read`、`POST /notifications/read-all`、
  `GET|PATCH /api/v1/notification-preferences`。
- 双门禁：`consent_records` 的 `proactive_care` 授权（默认未授予）+ `care_preferences.enabled`
  （默认关闭）同时为真才可能投递；启用、创建/恢复计划前都会重新校验授权，缺失即 422
  （`care_consent_required` / `care_disabled`）。
- 撤销即时阻断：`POST /api/v1/consents` 撤回 `proactive_care`（或反馈 `unsubscribe`）会立刻
  取消排队任务并暂停全部计划；即使任务仍在队列，投递前复核也会拦截（`consent_revoked`）。
- 去重与幂等：定时计划按「计划 + 槽位」、情境事件按「计划 + 事件 + event_key」生成
  `care_tasks.dedupe_key`（唯一）；调度器用条件更新把 `scheduled` 认领为 `running`，
  重复调度/重启不会重复发送；通知侧 `(user_id, dedupe_key)` 唯一兜底。
- 频控与静默：默认每日 2 次、每周 7 次、最小间隔 4 小时（可在偏好中收紧，不是已验证 SLA）；
  静默时段（默认 22:00–08:00，用户时区）内不投递而是顺延到结束时刻，不丢任务。
- Safety 优先：投递前回看 24 小时内安全评估，命中 S3/S4 或限制类决策时普通关怀一律
  `suppressed(safety_priority)`，只发一条按日去重的通用支持提示（`care_safety_support`）。
- 隐私口径：通知标题/正文/锁屏预览均为通用话术，不含用户原文、症状或诊断描述与内部风险等级；
  敏感词命中即拒绝投递（`care/domain/policy.py::assert_privacy_safe`）。
- 调度：`mindcare.care.dispatch_due` 每分钟由 beat 触发，先展开 24 小时内的定时槽位
  （补跑宽限 15 分钟），再对账卡在 `running` 超过 15 分钟的任务，最后认领并投递；
  失败按 `CARE_TASK_MAX_ATTEMPTS` 退避重试，超限置 `failed` 留错误码。
- 外部渠道（邮件/推送）阶段 10 未接入：偏好中开启即 422（`notification_channel_unavailable`），
  避免「假开通」；`care_rules/care_schedules/care_suppressions/notification_deliveries` 等表
  由计划、任务、互动历史与通知本身承载（ADR-028）。

## 管理后台治理（Step 13 / 阶段 11）

后台治理接口集中在 `/api/v1/admin/*`（ADR-029）：用户与后台账号、会话巡检、配置版本、
安全审计、任务状态与运行监控。知识库/工具库管理端仍沿用阶段 7/8 的
`/api/v1/admin/knowledge*`、`/api/v1/admin/tools*`。

- 用户与账号：`GET /api/v1/admin/users`、`GET /users/{id}`、
  `POST /users/{id}/disable|enable`；`GET|POST /api/v1/admin/admins`、
  `PATCH /admins/{id}`、`POST /admins/{id}/disable|enable`。
  停用用户会立刻撤销其全部前台会话与刷新令牌；不能停用/降级自己，也不能让最后一名
  启用中的超级管理员被降级或停用（422 `invalid_admin_operation`）。
- 会话巡检：`GET /api/v1/admin/conversations`、`GET /conversations/{id}` 只返回元数据与
  Safety 风险聚合；`GET /conversations/{id}/messages` 固定拒绝（403
  `conversation_content_restricted`）并写 `conversation.content_denied` 审计——管理员默认
  不能查看完整私密对话。
- RBAC：新增 `admin:system:read`；每个端点由守卫依赖强制校验，拒绝即写
  `permission.denied` 审计。`ops` 可维护模型/Prompt，但 Safety 规则版本还需
  `admin:safety:write`（因此 `ops` 改 Safety 规则会 403）。
- 二次确认：高危操作（停用用户、后台账号创建/改角色/停用、配置激活/回滚）先调
  `POST /api/v1/admin/confirmations` 拿令牌，再带 `X-Confirm-Token` 执行；令牌绑定
  操作人+动作+资源+载荷摘要，一次性、默认 300 秒过期（缺失 422 `confirmation_required`）。
- 配置版本：`GET /api/v1/admin/configs`、`GET /configs/{type}/{key}`、
  `POST /configs/{type}/{key}/versions`、`POST .../versions/{version}/activate`、
  `POST .../rollback`。三类键：模型 Profile（`MODEL_PROFILE`）、Prompt（注册表 code）、
  Safety 规则（`SAFETY_POLICY_CODE`）；版本含 checksum、change_summary、创建人、
  activated_at/archived_at 与 `rollback_of_version`。
- 配置对账口径：运行期仍由 `.env`（模型）、`ai/prompts/`（Prompt）、
  `safety/domain/policy.py`（Safety）决定，接口返回 `runtime` 与 `drift`；
  `drift=true` 表示「版本库记录的配置与当前进程实际生效值不一致」，不伪造已切换。
- 审计查询：`GET /api/v1/admin/audit-logs`（action/resource_type/result/actor/分页）；
  审计为追加式，快照经 `safe_snapshot` 剔除正文与凭据，只在业务事务内写入。
- 任务与监控：`GET /api/v1/admin/tasks?source=outbox|care|knowledge&status=`、
  `GET /api/v1/admin/tasks/summary`、`GET /api/v1/admin/monitoring/overview`
  （24 小时窗口：用户/会话/消息/执行/Safety/模型调用/通知与队列状态）。
- 迁移：`b5c969095ac8` → `184d42da7176`（`admin_audit_logs`、`admin_config_versions`、
  `admin_confirmations`）；验收测试见 `tests/test_admin.py`。

## Agent Runtime：LangGraph 主图（§15 / ADR-030）

对话回复不再由执行器写死节点顺序，而是交给 LangGraph 主图（`backend/mindcare/agent_runtime/`）：

```text
START -> input_safety -（限制）-> safety_response -> END
                      -（允许）-> assemble_context -> plan_intent
       -> {memory_retrieval | rag_retrieval}（并行，按需） -> merge_results
       -> draft_response -> output_safety -> END
```

- 依赖锁定：`langgraph 1.3.5` / `langgraph-checkpoint 4.4.1` /
  `langgraph-checkpoint-redis 0.7.0`（`uv.lock` 固定）。
- Checkpointer：Redis（`CHECKPOINT_REDIS_URL=redis://127.0.0.1:6390/0`，TTL 默认 24 小时）。
  需要 RedisJSON + RediSearch，故单独起 `redis:8-alpine` 实例；开发机若连不上该实例，
  进程内降级为内存实现并打印 `agent.checkpointer.redis_unavailable` 告警，
  生产环境（`APP_ENV=production`）禁止降级，直接失败。
- `thread_id`：服务端 `uuid4` 生成，写入 `agent_executions.thread_id`（唯一），
  与 Checkpoint 线程 1:1；客户端不能传线程标识。迁移 `184d42da7176` → `a9d80a9dfa3b`。
- 职责边界：State 只放服务端注入 ID、路由计划、检索摘要与最终文本；节点各自开短事务、
  不直接写消息/事件；消息、`agent_execution_events`、终态由 Worker 在流式边界写入
  （`persist_and_emit` 由事件表承担），因此断线恢复、取消与幂等语义不变。
- 路由：能力只来自规则式计划并经 `routing.CAPABILITY_NODES` 白名单过滤，
  零能力直接汇合；检索失败降级为告警，Safety 失败一律 fail-closed。
- 已知未落地（§15.14 的 L4 及以后）：HITL `interrupt`/`resume`、
  `authorize_actions`/`execute_actions`、Growth/Practice 与 Care 子图、
  节点级取消检查、Checkpoint 状态加密与清理任务。详见 ADR-030。

测试：`tests/test_agent_graph.py`（路由白名单、State reducer、节点清单、Checkpointer 选择、
执行记录 thread_id 与 Checkpoint 可读）。

## 前端 Web（`apps/web`，阶段 1 骨架 + 登录/对话主线）

`apps/web` 是用户端 React + TypeScript + Vite 工程（对齐总文档第十二、二十部分），当前已接通：

- 登录 / 注册（`POST /api/v1/auth/login|register`，Token 自动续期）；
- 对话列表与新建对话（`/api/v1/conversations`，写操作带 `Idempotency-Key`）；
- 对话详情：历史消息按顺序号游标分页（默认最新 30 条，「加载更早的消息」向上回溯）、
  SSE 流式回复（`content_delta` / `safety_notice` / `error`）、停止生成
  （`POST /conversations/{id}/cancel`）；空会话发送首条消息后由后端自动以内容前 30 字命名。

目录约定：`src/app`（路由与守卫）、`src/layouts`、`src/pages`、`src/features/*`（领域 API 与状态）、
`src/lib/api`（唯一 fetch 封装）、`src/lib/sse.ts`（SSE 解析）。页面不直接调用 `fetch`。

本地启动（后端 8000、前端 5173，开发代理已把 `/api` 反代到后端）：

```powershell
# cd到项目根目录,激活uv环境
cd mindcare-ai
.\.venv\Scripts\Activate.ps1
# 终端 1：后端
uv run uvicorn apps.api.main:app --port 8000
# 终端 2：对话回复需要 Worker（Windows 用 solo 池）
uv run celery -A mindcare.core.celery_app.celery_app worker -Q ai --pool=solo -l info
# 终端 3：前端
cd apps/web
npm install
npm run dev   # http://localhost:5173
```

构建校验：`cd apps/web; npm run build`（`tsc --noEmit` + Vite 产物）。生产构建通过
`VITE_API_BASE_URL` 指向同源反向代理，不把后端地址写死在代码里。

## Worker 异步执行（ADR-015 / ADR-016 / ADR-017）

回复生成不在请求内执行，而是投递到 Celery `ai` 队列，由独立 Worker 消费：

```powershell
# 终端 1：API（必须与 Worker 使用同一套 .env）
uv run uvicorn apps.api.main:app --port 8000

# 终端 2：消费对话生成 + 索引同步 + 主动关怀调度 + 维护清理队列
uv run celery -A apps.worker.main:celery_app worker -Q ai,indexing,notification,maintenance -c 2 -l info
# Windows 开发机如遇 prefork 兼容问题，追加 --pool=solo

# 终端 3（可选）：定时调度，单实例
uv run celery -A apps.worker.main:celery_app beat -l info
```

- 任务只做消费转发，生成逻辑在 `conversation/application/executor.py::execute_turn`；
  执行进入终态（succeeded/failed/cancelled）时再次投递会被直接跳过（幂等）。
- Worker 不直接面向客户端：事件全部先落 `agent_execution_events`，API 按 `sequence` 回放/跟随。
- 生成失败**不自动重试**：执行器已写入终态与 `error` 事件（重试会与序号、幂等冲突）。
- 同步模式（`response_mode=sync`）语义是"等待终态"：超过 `CHAT_SYNC_WAIT_SECONDS`
  （默认 30s）返回 **202** + 当前状态，客户端改用 `GET /api/v1/agent-executions/{id}/events` 继续取。
- 顺序号改为集中发号（ADR-016）：Redis `mindcare:seq:{kind}:{owner_id}` 原子自增，
  以 MySQL 当前最大序号兜底播种；Redis 不可用时退化为 `db_max+1`（调用方持会话行锁）。
- 测试默认 `CELERY_TASK_ALWAYS_EAGER=true`（`tests/conftest.py`），任务在测试进程内同步执行，
  无需启动 Worker；真实队列行为需另起 Worker + API 做端到端冒烟。
- 过期数据清理（ADR-017）走 `maintenance` 队列：`mindcare.maintenance.purge_expired`
  由 beat 每小时触发，把预签名过期后再过 1 小时仍停在 `pending` 的上传意图软删除
  （`lifecycle_status=deleted` + 清理残留对象 + `file_access_logs(action=expire)`），
  并物理删除 `expires_at` 已过的幂等键；清理幂等，单次失败由下一调度周期补齐。

## 运维：探针与指标（Phase 7 / ADR-0016）

| 端点 | 语义 | 说明 |
|---|---|---|
| `GET /health` | 存活探针 | 纯静态返回 `{"status":"ok"}`，**不查依赖**，供容器 liveness 使用 |
| `GET /readyz` | 就绪探针 | 检查 MySQL / Redis / MinIO / Milvus；MySQL 或 Redis 不可用时返回 **503**，MinIO/Milvus 不可用只降级 RAG、不影响就绪 |
| `GET /metrics` | Prometheus 指标 | 请求量 `mindcare_api_requests_total`、耗时直方图 `mindcare_api_request_duration_ms`、依赖状态 `mindcare_dependency_up`、`mindcare_build_info` |

```powershell
curl.exe -s http://127.0.0.1:8000/readyz
curl.exe -s http://127.0.0.1:8000/metrics
```

- 指标为**进程内内存聚合**（零新依赖），进程重启清零；多副本由监控侧聚合。
- 标签优先取路由模板并做 500 条序列上限保护，避免路径参数造成基数爆炸。
- 日志：`APP_LOG_JSON=true` 输出 JSON（含 `request_id`），`core/logging.py` 会脱敏
  `password/secret/token/authorization/cookie/content_text/message_text/prompt`。
- `/readyz` 对 MinIO/Milvus 只做 TCP 探测，不能证明凭证正确；凭证级巡检用
  `uv run python infrastructure/scripts/check_infra.py`。
- 未接入 OpenTelemetry 与告警通道（`OTEL_EXPORTER_OTLP_ENDPOINT` 仅声明未使用）。

## 质量门禁与评测脚本（Phase 7）

```powershell
# 静态检查（禁止 ruff format，仓库不自动改格式）
uv run ruff check backend apps tests
uv run mypy            # 零错误门禁

# 检索评测：离线回归护栏（无外部依赖）
uv run pytest tests/test_retrieval_eval_content.py -q

# 检索评测：真实 BGE-M3 + Milvus 基线（Recall@1/3/5、MRR、nDCG@5）
uv run python infrastructure/scripts/evaluate_retrieval.py --show-misses

# 性能基线：Embedding 吞吐 / RAG 延迟 / 对话 P50-P95 / 并发事件流 / 队列积压
uv run python infrastructure/scripts/bench_perf.py all
uv run python infrastructure/scripts/bench_perf.py conversation --turns 5 --stub

# 数据安全：备份恢复演练（哨兵表闭环校验）
uv run python infrastructure/scripts/backup_restore.py drill
```

- 检索评测标注在 `tests/data/rag_retrieval_eval_v1.json`（30 条查询，语料运行时取自内容包）；
- 性能脚本只记录基线、不设硬性 SLA；`--stub` 提供可复现的编排开销基线；
- 备份脚本通过 `docker exec` 调用容器内 `mysqldump`，默认容器名 `mindcare-mysql`
  （用 `MYSQL_CONTAINER` 覆盖），产物落在 `backups/`（已在 `.gitignore` 忽略）。

## 部署（生产）

见 [docs/deployment.md](docs/deployment.md)：镜像构建、`.env.production` 必填项、
`docker-compose.prod.yml` 启动顺序、探针与指标抓取、备份恢复、滚动升级与回滚、未验证项清单。
CI 流水线见 `.github/workflows/ci.yml`（lint / typecheck / test + migration check）。

## 目录结构

- `backend/mindcare/` — 可导入的业务包（core / modules / ai / infrastructure）
- `apps/api/` — FastAPI 启动入口
- `apps/worker/` — Celery Worker 入口（`apps.worker.main:celery_app`）
- `tests/` — 测试
- `database/` — Alembic migrations / seeds（Step 3 起）
- `infrastructure/` — docker / nginx / milvus（Step 2 起）

## 阶段路线

见总文档第十部分阶段 0–13 与第三部分 DB-01 ~ DB-06。每阶段验收通过后方可进入下一阶段。

## 已知开发期偏差（ADR）

| ADR | 内容 | 状态 |
|---|---|---|
| ADR-001 | 开发环境 MySQL 使用 8.0.39（本地镜像），生产锁定 8.4 并使用 utf8mb4_0900_ai_ci | 待评审 |
| ADR-002 | 开发环境 Redis 单实例多 DB 隔离（cache/broker/backend），生产拆分 | 待评审 |
| ADR-003 | Milvus standalone + etcd + 复用 MinIO 独立 bucket，生产需独立实例/凭证 | 待评审 |
| ADR-004 | Python 3.13.18 + uv 管理 `.venv` | 已接受 |
| ADR-005 | 公共 ID 统一 UUIDv4（`CHAR(36)`） | 已接受（用户裁定） |
| ADR-006 | `auth_sessions` + JWT `sid`，会话撤销/全部下线立即生效 | 已接受 |
| ADR-007 | `file_objects` + 上传意图 + 扫描状态机；v0 扫描器不含病毒扫描 | 已接受 |
| ADR-008 | 统一响应封装 `{data|error, meta}`，SSE 透传 | 已接受 |
| ADR-009 | scrypt/JWT HS256/迁移目录/代码内 RBAC 等 Step 5 偏差补记 | 已接受 |
| ADR-010 | 开发空库重建：改写历史迁移，生产必须走增量迁移 | 已接受（仅开发） |
| ADR-011 | Step 6 不引入 LangGraph/Checkpointer，事件表承担可重放能力 | 已接受（开发期） |
| ADR-012 | 回复生成器为占位实现（stub），未接真实模型，无真实 citation | 已接受（临时） |
| ADR-013 | 消息与事件 `sequence` 采用行锁 + `MAX+1`，单写者前提 | 已被 ADR-016 取代 |
| ADR-014 | 幂等键 scope/摘要/流式固化与失败回滚语义 | 已接受 |
| ADR-015 | 对话生成迁入 Celery `ai` 队列，Worker 只落事件、失败不自动重试 | 已接受（开发期） |
| ADR-016 | 集中发号：Redis 原子自增 + MySQL 最大序号兜底播种（7 天 TTL） | 已接受 |
| ADR-017 | 过期清理走 `maintenance` 队列：pending 上传意图软删除 + 幂等键按 TTL 物理删除，beat 每小时 | 已接受（开发期） |
| ADR-018 | Step 6 收尾：会话详情/改名/软删除（连带取消执行）、取消执行、执行状态查询、上传意图幂等 | 已接受（开发期） |
| ADR-019 | Model Gateway 统一入口：Provider 协议 + 本地 stub + Prompt 版本 + 超时/重试/调用日志 | 已接受（开发期） |
| ADR-020 | Safety 基础链路：规则基线 v0、静态危机回复、输出先审后发、检查失败关闭 | 已接受（待专业评审） |
| ADR-021 | Conversation Memory：本地规则提取 + 敏感性分级 + 确认制 + MySQL 关键词检索；补齐记忆授权范围 | 已接受（开发期） |
| ADR-022 | 记忆删除先阻断检索，索引一致性走 `outbox_events`；Milvus 消费由阶段 7 发布器落地 | 已接受（开发期） |
| ADR-023 | 知识检索：本地确定性 embedding（local-hash-v1，256 维）+ 本地词面 rerank + 门限判定，开发期不调用外部服务 | 已被 ADR-0015 取代（embedding 部分） |
| ADR-024 | 摄取只写 MySQL + Outbox，发布器/对账驱动 Milvus；质量 ok/high 才写引用；死信告警 | 已接受（开发期） |
| ADR-025 | 工具库与推荐口径：分层审核发布、候选=published+approved、Safety/禁忌/拒绝抑制过滤、理由码与策略版本、离线评估集 | 已接受（开发期） |
| ADR-026 | 工具执行门禁：白名单 + T0–T4 风险分级 + T2/T3 审批 + T4 拒绝，禁止未注册工具与任意 SQL/Shell/URL | 已接受（开发期） |
| ADR-027 | 练习会话与效果追踪：动作绑定来源状态机、事件追加写幂等、创建门禁、量表口径与统计免责声明 | 已接受（开发期） |
| ADR-028 | 主动关怀与站内通知：授权/启停双门禁、任务去重键与原子认领、投递前复核、Safety 优先、静默顺延、隐私友好文案 | 已接受（开发期） |
| ADR-029 | 管理后台治理：RBAC 守卫+拒绝审计、追加式审计、二次确认令牌、会话正文默认不可读、配置版本库与 runtime/drift 对账 | 已接受（开发期） |
| ADR-030 | LangGraph 主图 + Redis Checkpointer：依赖锁定、`thread_id` 落库、并行检索、开发期内存降级、HITL 未落地 | 已接受（开发期） |
| ADR-0014（Phase 1） | 默认 Provider 切为 DeepSeek（OpenAI-compatible），凭证缺失显式失败，多轮历史按条数/字数注入 | 已接受 |
| ADR-0015（Phase 2） | 本地 BGE-M3 dense（1024 维）替换 local-hash-v1，Milvus 集合版本化，维度不符显式降级 | 已接受 |
| ADR-0016（Phase 7） | 探针分层（/health 存活、/readyz 就绪）、零依赖进程内指标、30 条检索评测集、mypy 零错误入 CI、备份恢复演练与性能基线脚本 | 已接受（开发期） |

详见 `docs/adr/0001-dev-infra-baseline.md`、`docs/adr/0002-public-id-and-step5-alignment.md`、
`docs/adr/0003-step6-conversation-sse.md`、`docs/adr/0004-worker-async-and-sequences.md`、
`docs/adr/0005-maintenance-cleanup.md`、`docs/adr/0006-model-gateway-and-safety.md`、
`docs/adr/0007-conversation-memory.md`、`docs/adr/0008-knowledge-rag.md`、
`docs/adr/0009-tools-recommendation.md`、`docs/adr/0010-practice-sessions.md`、
`docs/adr/0011-proactive-care-notifications.md`、
`docs/adr/0012-admin-console-governance.md`、
`docs/adr/0013-langgraph-agent-runtime.md` 与
`docs/adr/0014-real-llm-provider.md` 与
`docs/adr/0015-local-bge-m3-embeddings.md` 与
`docs/adr/0016-observability-and-delivery-baseline.md`。

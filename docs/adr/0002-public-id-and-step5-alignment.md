# ADR 记录：公共 ID 与 Step 5 对齐 V2.3 的决策

依据《MindCare_AI_PRD_Technical_Design_V2_3_work.md》第 14 章（DDL）、第 13 章（API 契约）、
第十五部分（文件链路）与用户裁定，记录以下决策与偏差。

## ADR-005 公共 ID 使用 UUIDv4（CHAR(36)）

- 状态：Accepted（用户裁定："id 用 uuid 即可"）
- 日期：2026-12-21
- 背景：V2.3 文档 §2 / 第 14 章 DDL 模板使用 `public_id CHAR(26)`（ULID）；示例 payload
  中出现 UUIDv7 形态（`0194f3b8-9a10-...`）。
- 决策：所有对外公共 ID 统一使用 **UUIDv4**，列类型 `CHAR(36)`，Python 侧 `uuid.uuid4()`。
  内部仍保留 `BIGINT UNSIGNED AUTO_INCREMENT` 主键，不对外暴露。
- 影响分析：
  - ULID 的字典序时间有序性丢失，凡是原先依赖"按 public_id 排序即按时间排序"的查询，
    改为显式按 `created_at` / 自增 `id` 排序（当前代码已全部按 `created_at`/`id` 排序）。
  - `CHAR(36)` 比 `CHAR(26)` 每行多 10 字节，索引体积略增，开发期无影响。
  - UUIDv4 无时间信息，不可用于推断创建时间（隐私上更保守）。
- 迁移影响：开发库为空库（仅 1 条自建 admin 账号），直接改写历史迁移并重建库，
  不产生增量迁移；生产环境不受影响（尚无生产数据）。

## ADR-006 会话表 `auth_sessions` + JWT `sid`

- 状态：Accepted
- 日期：2026-12-21
- 背景：V2.3 §14.2.2 要求"一个已认证设备/浏览器会话"对应 `auth_sessions` 一行，
  Access JWT 的 `sid` 必须与之一致，`refresh_tokens.session_id` 关联该表。
- 决策：
  - 新增 `auth_sessions`（status/device_name/user_agent_hash/ip_prefix/last_seen_at/expires_at/revoked_*）。
  - `refresh_tokens.session_id` 非空外键；Refresh 轮换保持同一 session。
  - Access JWT 增加 `sid` 声明（会话 `public_id`）；鉴权依赖校验 session 为 active 且未过期，
    因此"撤销会话 / 全部下线"立即生效，不必等 Access Token 过期。
  - 新增 `GET /api/v1/auth/sessions`、`DELETE /api/v1/auth/sessions/{public_id}`、
    `POST /api/v1/auth/logout-all`。
- 偏差：
  - 后台 `admin_refresh_tokens` 暂不引入会话表（文档未定义后台会话），仅保留独立 token 族。
  - `ip_prefix` 存 `VARBINARY(16)`，当前只写入 NULL（未采集 IP，待隐私评审 DEC 项）。
  - HttpOnly Cookie / CSRF 双提交策略仍待决（V2.3 13.14 属待评审项），本期只做 Bearer 通道，
    但已把 session 撤销语义落到服务端，后续加 Cookie 时无需改数据模型。
  - `refresh_tokens.token_hash` 存 SHA-256 十六进制（CHAR(64)）而非文档 `BINARY(32)`，
    等价强度，避免二进制列在 ORM/日志中的可读性问题。

## ADR-007 文件链路改为 `file_objects` + 上传意图 + 扫描状态机

- 状态：Accepted
- 日期：2026-12-21
- 背景：V2.3 §13.7.1 / 第十五部分要求 `file_objects` + `POST /files/upload-intents` +
  完成确认 + 扫描后方可信；原实现是 `files` 表 + 服务端直传，缺少 pending→clean 状态机。
- 决策：
  - 表 `files` 重命名为 `file_objects`，字段按文档补齐：`bucket_name`、`object_key`、
    `object_version_id`、`original_filename`、`content_type`、`sha256`、`etag`、`purpose`、
    `visibility`、`scan_status`、`lifecycle_status`、`retention_until`、`deleted_at`。
  - 上传流程：`POST /files/upload-intents`（校验扩展名/MIME/大小/配额，生成短时预签名 PUT）
    → 客户端直传 MinIO → `POST /files/{id}/complete`（服务端 stat 校验大小/类型 + 内容扫描）
    → `scan_status=clean` 后才允许下载与被 Agent 引用。
  - 新增 `file_access_logs` 记录下载/删除/完成等访问行为（含 `request_id`、`result`）。
- 扫描器口径（重要偏差）：**本机无 ClamAV，`scan_status=clean` 不等于病毒扫描通过**。
  v0 扫描器 = 扩展名白名单 + MIME 一致性 + 魔数校验 + 大小上限 + Markdown UTF-8/空字节校验。
  生产启用真实杀毒引擎前，任何文档不得把該字段表述为"病毒扫描通过"。待接入 ClamAV 后，
  仅替换 `scan_content()` 实现，状态机与 API 契约不变。
- 其他偏差：`file_objects.owner_user_id` 外键 `ON DELETE CASCADE`（文档为 RESTRICT），
  以配合开发期"删除用户即清理其文件元数据"的测试清理；生产须改为 RESTRICT + 删除任务编排。

## ADR-008 统一响应封装

- 状态：Accepted
- 日期：2026-12-21
- 背景：V2.3 §13.x 规定成功响应 `{data, meta: {request_id, served_at}}`，
  失败响应 `{error: {code, message, details, retryable}, meta}`。
- 决策：以 ASGI 中间件统一封装，不在每个路由手写：
  - `RequestIdMiddleware`：透传或生成 `request_id`（UUIDv4），写入 `request.state` 与 `X-Request-ID` 响应头。
  - `ResponseEnvelopeMiddleware`：仅对 `/api/` 下的 `application/json` 响应封装；
    `text/event-stream`（SSE）、`204`、静态/文档路径原样透传，避免破坏流式响应。
  - 错误映射：`HTTPException.detail` 为 dict 时取 `code/message/details/retryable`；
    为 list（Pydantic 校验失败）时统一 `code=validation_error`；缺省按状态码派生 code。
- 影响：OpenAPI 声明的响应体与实际封装体存在一层包装，前端 Client 由 OpenAPI
  + 封装层统一解包（后续生成 Client 时处理）；这是文档已明确的契约，不属静默偏离。

## ADR-009 Step 5 其余已接受偏差（补记）

- 密码哈希使用 `scrypt`（标准库 hashlib）而非文档 Argon2id：开发期无可移植 Argon2 依赖，
  scrypt 同为内存硬哈希；切换只需替换 `identity/domain/password.py`，存量哈希带算法前缀可平滑迁移。
- JWT 使用 HS256 对称密钥而非 RS256：单体开发期；生产多服务时改为 RS256 + KID 轮换。
- Alembic 迁移目录为 `database/migrations/`（文档示例为 `apps/api/alembic/`），仅路径差异。
- 后台 RBAC 为代码内角色→权限映射（`identity/domain/rbac.py`），文档阶段 11 才要求
  `roles/permissions/role_permissions` 表；届时再落库。
- Redis 单实例 db0/1/2 隔离见 ADR-002。

## ADR-010 开发库重建（一次性）

- 状态：Accepted
- 日期：2026-12-21
- 决策：因开发库为空库（仅 1 条人工创建的 admin 账号，测试数据全部回滚），
  直接改写 `0b4d718e8d6d` / `b72141c664c1` 两个历史迁移并重建库，而不是叠加增量迁移。
- 影响：`alembic_version` 会回到单一 head；重建后需重新执行 `create_admin.py`。
  该操作仅限开发环境，生产环境必须走增量迁移。

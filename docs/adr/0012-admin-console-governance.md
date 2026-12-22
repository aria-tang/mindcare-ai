# ADR-029：管理后台治理（RBAC 强制、追加式审计、配置版本与回滚、隐私边界）

- 状态：已接受（开发期）
- 日期：2026-12-22
- 对应：总文档 V2.3 阶段 11（§8.1C、§8.3、§17.17–§17.20、§18.1）、任务 1/2/3/4/5/6/7/9

## 背景

阶段 5 落地了后台账号与代码内 RBAC（ADR-009），阶段 7/8 分别提供了知识库与工具库的
管理端接口，阶段 10 增加了主动关怀与通知。到阶段 11，管理后台还缺：

1. 用户与后台账号治理入口（停用/恢复、后台账号创建/角色变更）；
2. 会话巡检的隐私边界（管理员默认不能看完整私密对话）；
3. 模型 Profile、Prompt、Safety 规则的版本记录、激活与回滚；
4. 追加式安全审计（谁在何时改了什么、结果如何）；
5. 高危操作二次确认；
6. 任务状态与运行监控的统一查询。

L2176–L2194 的验收要求是：RBAC 后端强制、高权限操作留审计、管理员默认不能查看完整
私密对话、配置变更可追踪可回滚、管理操作有二次确认防误操作。

## 决策

新增 `backend/mindcare/modules/admin/` 模块，只承载**治理与只读观测**，不复制业务写逻辑：

- 用户/后台账号治理复用 `identity` 的模型、密码策略与会话撤销能力；
- 会话巡检只读 `conversation`/`safety` 的业务表，不提供正文读取；
- 任务与监控直接聚合既有表（`outbox_events`、`care_tasks`、`knowledge_ingestion_jobs`、
  `agent_executions`、`model_call_logs` 等），不新增指标副本。

### 1. 数据模型（迁移 `184d42da7176`）

| 表 | 用途 | 关键约束 |
|---|---|---|
| `admin_audit_logs` | 追加式安全审计 | 只有 `record`/`list_logs`，无更新删除；不对 `admin_users` 建外键，账号清理后审计仍可追溯 |
| `admin_config_versions` | 模型 / Prompt / Safety 规则版本库 | `(config_type, config_key, version)` 唯一；同一键同时最多一个 `active` |
| `admin_confirmations` | 二次确认令牌 | 绑定操作人+动作+资源+载荷摘要，一次性、默认 300 秒过期 |

审计快照经 `admin/domain/policy.py::safe_snapshot` 处理：剔除正文/凭据键并截断长字符串，
保证审查看得到「改了什么版本/状态」，看不到用户原文。

### 2. RBAC 与审计

- 新增权限点 `admin:system:read`（`SYSTEM_CONFIG_READ`），纳入只读角色集合；写仍为
  `admin:system:write`。Safety 规则版本额外要求 `admin:safety:write`，因此 `ops` 可以维护
  模型/Prompt 但不能改 Safety 规则。
- 每个端点都通过守卫依赖（`_audited_guard`）校验，**前端隐藏按钮不构成授权**；
  拒绝时写入 `permission.denied`（`result=denied`，`reason_code=forbidden`）。
- 写操作（用户停用/恢复、后台账号创建/改角色/停用/恢复、配置创建/激活/回滚）在**同一事务**
  内写业务变更与审计，避免「操作成功审计丢失」。

### 3. 高危操作二次确认

- 前端先 `POST /api/v1/admin/confirmations`（动作 + 资源 + 载荷）换取令牌，再以
  `X-Confirm-Token` 调用真实接口；服务端校验操作人、动作、资源、载荷摘要一致且未过期/未使用。
- 需要确认的动作集中在 `CONFIRM_REQUIRED_ACTIONS`：停用用户、创建后台账号、改角色、
  停用后台账号、配置激活、配置回滚。普通动作（恢复用户、创建草稿版本、会话巡检）不要求。
- 令牌不携带权限，只是「再确认一次」的证据；RBAC 仍独立强制。

### 4. 防误操作

- 不能停用/降级自己的账号；
- 不允许把「最后一名启用中的超级管理员」降级或停用（服务层事务内校验）；
- 停用用户会立即撤销其全部前台会话与刷新令牌；停用后台账号会撤销其刷新令牌；
- 重复激活同一版本、回滚到当前版本、回滚但无历史版本等均返回 422 域错误而不是静默成功。

### 5. 隐私边界：管理员默认不能看完整私密对话

- `GET /api/v1/admin/conversations`、`GET /conversations/{id}` 只返回元数据（会话 ID、用户
  ID、状态、消息数、最近消息时间）与安全评估聚合（风险等级计数）；
- `GET /conversations/{id}/messages` **固定拒绝**（403 `conversation_content_restricted`），
  并写入 `conversation.content_denied` 审计；不提供任何「勾选后返回正文」的后门。
- 需要合规审查时，后续阶段应实现独立审批 + 双人复核 + 完整审计的流程（见待办）。

### 6. 配置版本：可追踪、可回滚，但不假装运行时已切换

- `model_profile` / `prompt` / `safety_rules` 三类配置以「运行时键」为粒度登记版本：
  模型键取 `MODEL_PROFILE`，Prompt 键为注册表内 Prompt code，Safety 键为
  `SAFETY_POLICY_CODE`。
- 版本含 `checksum`（内容规范化 JSON 的 SHA-256）、`change_summary`、`created_by_admin_id`、
  `activated_at`、`archived_at`、`rollback_of_version`，配合审计即可还原「谁在何时切了哪个版本」。
- **运行期装配在本阶段不改变**：模型仍由 `.env`（`MODEL_*`）决定、Prompt 仍来自
  `ai/prompts/` 文件模板、Safety 仍来自 `safety/domain/policy.py` 代码规则。
  接口同时返回 `runtime`（当前进程实际生效值）与 `drift`（版本内容与运行时是否一致），
  避免出现「后台显示已切换、实际没生效」的假象；一致性绑定列入后续阶段待办。

### 7. 任务状态与运行监控

- `GET /api/v1/admin/tasks?source=outbox|care|knowledge&status=...` 聚合三类异步任务
  （事件 ID / 任务 public_id、阶段、状态、尝试次数、计划时间、错误码）；
- `GET /api/v1/admin/tasks/summary` 按来源与状态计数；
- `GET /api/v1/admin/monitoring/overview` 返回 24 小时窗口的用户/会话/消息/执行/Safety/
  模型调用/通知与队列状态，指标为运维观察值，不是 SLA 承诺。

## 后果

- 管理端接口契约集中在 `/api/v1/admin/*`，便于前端与审计对账；
- 新增三张治理表与 `admin:system:read` 权限点，需要同步更新权限文档；
- 开发库需执行 `alembic upgrade head`（`b5c969095ac8` → `184d42da7176`）；
- 审计表为追加写，长期增长需要归档策略（运维待办）；
- 配置版本与运行时的一致性校验目前是「对账展示」，真正按版本装配运行时需在后续阶段落地。

## 备选方案

1. **把审计塞进应用日志**：不可查询、易丢、无法与业务事务一致，拒绝。
2. **只在前端隐藏高危按钮**：不满足「RBAC 后端强制」，拒绝。
3. **允许管理员按需查看会话正文并留审计**：与「默认不能看完整私密对话」冲突；
   合规审查应走独立审批流程而非常规后台入口，拒绝。
4. **配置版本直接改写运行时对象**：阶段 11 无真实模型供应商与 Prompt 运行时装配，
   强行切换只会制造假象；采用「版本库 + runtime/drift 对账」，后续再绑定。

## 待办

- 合规审查（查看会话正文）的独立审批 + 双人复核流程；
- 审计日志归档/冷存与保留期策略；
- 配置版本与 `Model Gateway`、Prompt 加载器、Safety 规则引擎的运行时绑定；
- 前端管理后台页面（本阶段只交付 API）。

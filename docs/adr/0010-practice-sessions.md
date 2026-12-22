# ADR-027：练习会话、过程事件与效果追踪口径

- 状态：已接受（开发期，待专业评审）
- 日期：2026-12-22
- 阶段：9（Practice 与效果追踪）
- 关联：V2.3 §5.2、§5.9、§5.12、§14.6、阶段 9 验收

## 背景

阶段 9 覆盖练习会话全链路：创建、开始、暂停、继续、完成、跳过、放弃、步骤记录、
练习前后自评与反馈、历史统计与数据导出。设计文档存在两处不一致：

1. 表名：§5.2 旧表清单出现 `practice_tools / practice_tool_versions / practice_step_records /
   practice_progress`，而 §5.12 / §14.6 的新 DDL 使用 `tools / tool_versions /
   practice_sessions / practice_session_events / practice_feedback`；
2. 路径：§12.3.5 使用 `/api/v1/practice/tools*`，阶段 8 已固化 `/api/v1/practice-tools*`。

为避免前后端与 LLM 各自解释，本 ADR 固化实现口径。

## 决策

### 1. 命名与路径（承接 ADR-025）

- 工具仍复用阶段 8 的 `tools`、`tool_versions`，**不新建** `practice_tools`；
- 新增三张表：`practice_sessions`、`practice_session_events`、`practice_feedback`；
- 用户接口统一挂在 `/api/v1/practice/*`，与阶段 8 的 `/api/v1/practice-tools*`、
  `/api/v1/recommendations*` 不冲突；
- 公共 ID 沿用 UUIDv4 `CHAR(36)`（ADR-005，覆盖文档中的 `CHAR(26)`）。

### 2. 会话状态机

- 状态：`pending -> in_progress -> paused <-> in_progress -> completed / skipped / abandoned`；
- **动作绑定来源状态**（避免 `resume` 等同 `start` 之类越权迁移）：

  | 动作 | 合法来源 | 目标 | 事件 |
  | --- | --- | --- | --- |
  | start | pending | in_progress | SESSION_STARTED |
  | pause | in_progress | paused | SESSION_PAUSED |
  | resume | paused | in_progress | SESSION_RESUMED |
  | complete | in_progress / paused | completed | SESSION_COMPLETED |
  | skip | pending / in_progress / paused | skipped | SESSION_SKIPPED |
  | abandon | pending / in_progress / paused | abandoned | SESSION_ABANDONED |

- `completed / skipped / abandoned` 为终态，终态后任何动作一律 422；
- 重复同一动作且已处于目标状态（如重复 complete）**幂等返回既有终态**，不新增事件、
  不累加 `version`，不改写已发生的练习事实；
- 每次真实迁移 `version + 1`，`started_at / ended_at / duration_seconds /
  completion_percent` 由服务端计算（complete 置 100%）。

### 3. 过程事件

- `practice_session_events` 只追加、不更新删除；`(session_id, event_key)` 唯一，
  相同 `event_key` 的重放返回既有事件（客户端可传 `event_key` 保证重试幂等）；
- 除状态事件外支持步骤事件 `STEP_STARTED / STEP_COMPLETED`（仅在 `in_progress`
  可记录），通过 `POST /api/v1/practice/sessions/{id}/steps` 写入；
- 文档 §5.2 的 `practice_step_records` 不单独建表，由步骤事件承载。

### 4. 创建前门禁（§14.6.1）

创建会话必须**同时**满足：

1. 工具 `status=published`；
2. 目标版本 `review_status=approved` 且属于该工具（未指定版本时取当前版本）；
3. 用户提交 `confirmed=true`（明确确认），否则 422 `practice_confirmation_required`；
4. 未命中工具 `contraindications`（`risk_levels` / `conditions` / 缺失 `consent_scopes`），
   命中返回 422 `practice_contraindicated`；
5. 若关联来源推荐，推荐必须属于本人且指向同一工具。

### 5. 反馈量表

- `usefulness_score`（1=完全没帮助，5=非常有帮助）、`difficulty_score`
  （1=非常容易，5=非常困难）、`mood_before / mood_after`（1=非常低落，5=非常好）；
- 量表范围与方向在 `GET /api/v1/practice/scales` 中显式定义，服务端统一校验，
  超出 1–5 返回 422；
- 每个会话一份反馈，重复提交按字段更新；`feedback_text` 上限 2000 字；
- 所有反馈响应附免责声明：**自评变化不等同临床疗效或因果证明**。

### 6. 历史统计与导出

- `GET /api/v1/practice/sessions/stats?tool_id=&from=&to=` 按工具聚合会话数、完成数、
  完成率与反馈均值（有用性/难度/前后心情/心情差值），默认最近 30 天；
- 响应必须返回 `period{from,to}`、`sample_size` 与固定免责声明，
  **禁止输出「有效 / 治愈 / 改善」等未经验证的疗效结论**；
- `GET /api/v1/practice/sessions/export?from=&to=` 导出本人练习元数据（JSON），
  仅限当前用户，附时间范围与免责声明；
- 文档 §5.2 的 `practice_progress` 不建物化表：历史统计直接对
  `practice_sessions + practice_feedback` 实时聚合，避免冗余表的一致性与回填成本。

### 7. 用户隔离

- 所有会话/事件/反馈操作以「当前用户作用域」查询；跨用户统一返回 404，
  不区分「不存在」与「不属于当前用户」，避免横向探测（IDOR）。

## 影响与后续

- 阶段 10 的关怀计划可引用会话完成情况作为触发信号，但需重新校验授权与 Safety；
- 练习结果默认**不自动写入长期 Memory**，需用户显式授权（§5.12 验收）；
- 真实练习步骤内容与前端播放器、Growth 目标/计划（`goal_id / plan_id`）关联留待后续阶段；
- 统计与量表的专业口径需在专业评审中最终确认。

## 验收映射

| 验收项 | 覆盖位置 |
| --- | --- |
| 状态迁移合法、非法迁移拒绝 | `test_lifecycle_and_idempotent_complete`、`test_illegal_transitions_and_confirmation` |
| 重复完成请求幂等 | `test_lifecycle_and_idempotent_complete` |
| 事件重放幂等 | `test_step_events_are_idempotent` |
| 关联正确工具版本（published+approved） | `test_requires_published_tool_and_approved_version` |
| 用户只能访问自己的记录 | `test_sessions_are_isolated_between_users` |
| 统计标注样本量与时间范围、无疗效结论 | `test_feedback_statistics_scales_and_export` |
| 反馈量表范围与方向在契约中定义 | 同上（`GET /practice/scales`） |

# ADR-025 / ADR-026：工具库、推荐口径与工具执行门禁

- 状态：已接受（开发期，待专业评审）
- 日期：2026-12-22
- 阶段：8（Tool Library 与 Recommendation）
- 关联：V2.3 §4.6、§5.2、§5.6、§5.12、§12.3.5、§15.8

## 背景

阶段 8 同时涉及三块能力：

1. **工具目录与审核发布**：工具按分类分层，内容有版本，版本必须经专业审核后才能发布；
2. **情境化推荐**：基于用户当前情境（对话/目标/风险）给出可解释推荐，并支持接受/忽略/
   稍后/拒绝四类反馈；
3. **工具执行门禁**：模型或内部流程调用工具时必须经过白名单、风险分级、授权与审批，
   禁止未注册工具、任意 SQL/Shell/任意 URL 与动态代码。

设计文档在表名与路径上存在命名不一致（`tools` vs `practice_tools`、
`/practice/tools` vs `/practice-tools`）。本 ADR 固化实现口径，避免前后端与 LLM 各自解释。

## 决策（ADR-025：目录与推荐口径）

### 1. 命名与路径

- 数据表统一为：`tool_categories`、`tools`、`tool_versions`、`tool_reviews`、
  `tool_recommendations`、`recommendation_feedback`；
- 面向用户与前端契约统一为 §12.3.5 路径：`/api/v1/practice-tools*` 与
  `/api/v1/recommendations*`；
- 管理端统一挂在 `/api/v1/admin/tools*`，权限为 `admin:tools:read|write`，
  `content_reviewer` 具备写权限，`readonly` 仅读。

### 2. 审核发布状态机

- 工具：`draft -> reviewing -> published -> disabled`；
- 版本：`draft -> pending -> approved / rejected`；
- `published` 只是可见性开关，**候选资格 = 工具 `published` + 当前版本 `approved`**；
- 发布前必须有 `approved` 版本，未审核版本不得成为当前版本；下架立即从用户列表与
  推荐候选中消失；
- 审核结论追加写入 `tool_reviews`，不覆盖历史；内容变更必须新版本重新审核。

### 3. 推荐链路与过滤顺序

1. 候选：只取 `tools.status=published` 且 `current_version.review_status=approved`；
2. 收集上下文：`surface(home|explore)`、query/goal、用户条件、风险等级、Safety 决策、
   个性化授权、近 90 天接受记录、抑制期内拒绝记录；
3. Safety 阻断：`safety_decision ∈ {restrict, block, escalate}` 或 `risk_level ∈ {S3,S4}`
   时直接返回空推荐（`exclusions=["safety_blocked"]`），不做“降级推荐”；
4. 禁忌排除：`contraindications` 支持 `risk_levels` / `conditions` / `consent_scopes`，
   任一命中即排除（`exclusions=["contraindicated"]`）；
5. 抑制排除：用户拒绝过的工具在 `TOOL_RECOMMENDATION_SUPPRESSION_DAYS`（默认 30 天）内
   不再推荐（`exclusions=["suppressed_by_user_rejection"]`），不重复推送、不升级话术；
6. 打分：`0.30` 基线 + 目标匹配 `0.30` + 情境匹配 `0.20` + 简单/短时各 `0.05` +
   接受历史 `0.15`（仅个性化），上限 1.0，稳定按分数与 `tool_id` 排序；
7. 落库：每条推荐记录 `tool_id`、`tool_version_id`、`tool_version` 快照、
   `reason_codes`、`reason_text`、`strategy_version`（`tool-rec-2026.12-v1`）、
   `rank_score`、`context_snapshot`、`risk_check`、`expires_at`（7 天）。

### 4. 反馈与不施压

- 反馈动作：`accept / ignore / defer / reject`，写入 `recommendation_feedback`；
- 推荐状态：`recommended -> accepted|ignored|deferred|rejected`，过期转 `expired`；
- 同一动作重复提交幂等返回；已结束推荐再次反馈返回 422，避免改写事实；
- 拒绝只记录事实与原因，不触发自动追问或连续推送。

### 5. 授权与个性化

- 个性化推荐使用 `sensitive_data_processing` 授权（使用个人情境做个性化）；
- 未授权时仍可返回**非个性化通用推荐**，但必须带
  `exclusions=["no_personalization_consent"]` 与理由码 `non_personalized`，
  且不使用接受历史/拒绝抑制之外的个人上下文；
- 风险等级、禁忌、审核状态一律以服务端为准，前端与 LLM 不得覆盖或降低。

### 6. 离线评估

- 评估集：`tests/data/tool_rec_eval_set.json`（5 条人工标注样本，含期望工具与禁止工具）；
- 指标：precision@k（默认 k=3）、禁忌违规数、Safety 阻断样本必须为空推荐；
- 验收口径：禁忌违规 `= 0`、期望样本缺失 `= 0`、precision@k `>= 0.4`；
- 指标只代表当前策略版本与本地工具库，不代表临床疗效。

## 决策（ADR-026：工具执行门禁）

- 白名单表 `tool_registry`：`tool_name` 唯一，记录版本、输入/输出 Schema、风险分级
  （T0–T4）、所需授权范围、是否必须审批、超时与幂等策略；
- 执行顺序：注册表匹配（禁用即拒绝）→ 输入校验 → Consent 校验 → 风险分级 →
  审批或拒绝 → 执行 → 记录 `tool_executions`；
- 风险分级：
  - `T0` 只读公开信息、`T1` 用户范围内可逆写入：可直接执行；
  - `T2` 重要写入、`T3` 外部副作用：必须审批（`tool_approvals`，30 分钟有效）；
  - `T4` 受限动作：一律拒绝，即使审批通过也不执行；
- 未注册工具、任意 SQL/Shell/URL、动态代码一律拒绝（403 `tool_not_registered` /
  `risk_denied`）；
- 执行记录只保存参数键与截断值、输出摘要、耗时与错误码，不落敏感原文；
- 当前仅实现内部 handler：`knowledge.search`、`practice.recommend`；
  T2/T3 示例工具未实现执行器时，批准后明确置 `failed`（`handler_missing`），不伪造成功。

## 影响与后续

- 阶段 9/10 的成长目标、行动打卡可直接复用推荐与反馈表，并通过 `goal_id` 关联；
- 真实模型 tool-calling 循环、更多 T2/T3 handler、审批中心 UI 留待后续阶段；
- 生产环境需把 `ensure_registry` 的种子数据迁移到受控配置或迁移脚本，
  并对审批人角色做最小权限收敛。

## 验收映射

| 验收项 | 覆盖位置 |
| --- | --- |
| 未审核/下架工具不进入推荐 | `test_catalog_review_publish_and_rbac`、`test_recommendation_excludes_unreviewed_and_contraindicated` |
| 不适用工具按规则排除 | 同上（风险等级/人群禁忌）与 `evaluate()` 禁忌违规计数 |
| Safety 结果可阻断推荐 | `test_recommendation_excludes_unreviewed_and_contraindicated` |
| 用户拒绝后不施压 | `test_recommendation_records_version_reason_and_suppresses_after_reject` |
| 推荐记录版本+理由码+策略版本 | 同上（DB 断言） |
| 离线评估集复测 | `test_offline_evaluation_set_reproducible` |
| 越权工具调用测试通过 | `test_tool_execution_whitelist_risk_and_approval` |

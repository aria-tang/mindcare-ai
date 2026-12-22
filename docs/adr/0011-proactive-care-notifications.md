# ADR-028：主动关怀、任务调度与站内通知口径

- 状态：已接受（开发期，待产品与临床评审）
- 日期：2026-12-22
- 阶段：10（Proactive Care 与 Notification）
- 关联：V2.3 §4.8、§4.9、§4.10、§5.5、§5.8、§12.3.8、§12.3.9、§14.7、阶段 10 验收

## 背景

阶段 10 要求「主动关怀 + 站内通知」在用户授权前提下可控触发，并满足：未授权不打扰、
撤销即时阻断、暂停不触发、同一事件不重复、限频有效、Safety 优先、通知不暴露敏感信息、
调度器重启不丢任务也不重复发送。设计文档存在三处需要固化的差异：

1. 表命名：§5.8 同时列 `care_rules / care_triggers / care_schedules / care_plans /
   care_interactions / care_feedback / care_suppressions / care_preferences`，§14.7 只给
   `care_rules / care_tasks` 的 DDL，且 `care_rules.consent_id` 指向不存在的授权表；
2. 路径：§12.3.8 使用 `/care/rules`，而验收口径是「暂停计划不触发」；
3. 授权：`consent_type` 枚举缺少 `proactive_care`，而 §4.8 / §21.5 明确其为独立授权范围。

## 决策

### 1. 表与命名

- 新增：`care_preferences`、`care_plans`、`care_tasks`、`care_interactions`、`care_feedback`、
  `notifications`、`notification_preferences`；
- **不建** `care_rules / care_triggers / care_schedules`：定时口径由 `care_plans.schedule_config`
  （本地时刻 + 星期）承载，情境口径由 `context_config`（事件 + 冷却小时）承载，两者共用同一个
  状态机，避免「规则/计划」双写；
- **不建** `care_suppressions`：抑制是任务终态 + 原因码（`care_tasks.suppression_reason`），
  同时追加一条 `care_interactions(CARE_SUPPRESSED, reason_code)`，可查可统计且不会与任务状态不一致；
- **不建** `notification_deliveries`：阶段 10 只落地站内投递，外部渠道与投递回执在阶段 12
  接入渠道授权后再补；
- 授权关系不复制到关怀表：`care_rules.consent_id` 这类冗余会与 `consent_records` 的追加式
  历史冲突，授权权威统一由 `consent_records` 承担（延续 ADR-021）；
- 公共 ID 仍为 UUIDv4 `CHAR(36)`（ADR-005）。

### 2. 路径

- 计划统一叫「计划」，路由为 `/api/v1/care/plans*`（含 `pause / resume / cancel`），
  与验收口径「暂停计划不触发」对齐；文档的 `/care/rules` 视为同一对象的旧称；
- 其余：`/api/v1/care/overview`、`/care/preferences`、`/care/events`、`/care/tasks*`、
  `/care/interactions`；通知：`/api/v1/notifications*`、`/api/v1/notification-preferences`。

### 3. 状态机

- 计划：`active <-> paused`，`active|paused -> cancelled`（终态）；`resume` 前重新校验授权；
- 任务：`scheduled -> running -> sent`；`running` 可退避回到 `scheduled`（未超上限）或 `failed`；
  暂停/撤销/限频/安全抑制 -> `suppressed`；计划取消/授权撤销 -> `cancelled`；
- 认领为原子条件更新（`WHERE status='scheduled'`），并发 Worker 不会重复处理同一任务。

### 4. 双门禁与撤销

- 投递需同时满足：`consent_records` 有 `proactive_care` 授权 + `care_preferences.enabled`；
  两者默认都是关闭/未授予；
- 启用关怀、创建/恢复计划时前置校验授权，缺失返回 422 `care_consent_required`；
- 撤回授权（`POST /consents` 或反馈 `unsubscribe`）立即取消排队任务并暂停全部计划；
  即使任务因异常仍留在队列，投递前复核也会拦截为 `consent_revoked`。

### 5. 去重、限频与静默

- 去重键：定时「计划 + 槽位时间」、情境「计划 + 事件 + event_key」，落
  `care_tasks.dedupe_key`（唯一）；通知侧 `(user_id, dedupe_key)` 唯一兜底，
  使「投递成功但状态未回写」的崩溃恢复也不会产生第二条通知；
- 频控：默认每日 2 次、每周 7 次、最小间隔 4 小时，窗口按用户时区的自然日/周计算，
  用户可在偏好中收紧；**默认值不是已验证 SLA**，需产品与临床共同评审；
- 静默时段（默认 22:00–08:00）：不投递而是顺延到结束时刻（不丢任务），
  顺延最多 24 小时，避免异常配置把任务推到很久以后；
- DST：不存在的本地时刻跳过，重复时刻取第一次出现，口径固定可复现。

### 6. Safety 优先与隐私

- 投递前回看 24 小时内的安全评估，命中 `S3/S4` 或限制类决策（restrict/block/escalate）时，
  普通关怀一律 `suppressed(safety_priority)`，只生成一条按日去重的通用支持提示；
- 通知文案为通用话术，标题/正文/锁屏预览不含用户原文、症状或诊断描述、内部风险等级；
  `policy.assert_privacy_safe` 命中敏感词即拒绝投递（视为实现错误）。

### 7. 失败与对账

- 单任务失败只回滚该任务的保存点，按 `CARE_TASK_MAX_ATTEMPTS` 线性退避重排，超限置 `failed`；
- 调度器每轮先对账：`running` 超过 15 分钟的任务回到 `scheduled`（或超限置 `failed`），
  配合去重键实现「重启不丢、不重复」。

## 影响

- 新增迁移 `b5c969095ac8`，并给 `consent_records.consent_type` 追加 `proactive_care` 枚举值；
- `celery_app` 启用 `notification` 队列与 `mindcare.care.dispatch_due` 每分钟调度；
- `consent` API 撤回授权时调用关怀模块钩子（模块方向：care -> notification，consent -> care）；
- 删除了「规则表」与「抑制表」，若后续运营需要独立配置中心或抑制策略版本，
  再以新建表 + 迁移的方式引入，届时需重评本 ADR。

## 未决与后续

- 频控默认值、文案与静默时段需产品/临床评审；
- 外部渠道（邮件/推送）与投递回执、渠道授权属阶段 12；
- 关怀效果评估（互动率、退订率、负向反馈）需要埋点与看板，当前只留互动历史数据。

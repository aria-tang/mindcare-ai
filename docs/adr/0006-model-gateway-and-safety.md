# ADR 记录：Model Gateway 与 Safety 基础链路（阶段 5 / Step 7）

依据 V2.3 §7（AI Model Gateway）、§8.2/§8.3（Prompt 与 Provider）、
§4.9 与 §21.3/§21.4（Safety 输入/输出检查）、DB-05（Safety 表）与阶段 5 验收项。

本阶段补齐两件基础设施：业务模块统一通过 Model Gateway 访问模型；
Safety 输入/输出检查进入对话主链路，且检查失败不放行。

## ADR-019 模型访问统一走 Gateway，开发期仅启用本地 stub 适配器

- 状态：Accepted（开发期）
- 日期：2026-12-21
- 背景：
  - 上一阶段 `conversation/application/responder.py` 用占位函数直接拼回复，
    没有统一的超时、错误分类、Token/延迟记录，也没有可切换的 Provider 抽象；
    模型一换就要改业务代码，违反 §7.1「业务模块不得直接依赖供应商 SDK」。
  - 本地化红线（ADR-012）：开发阶段不调用外部 LLM。真实供应商由用户后续指定，
    但接口与调用链必须现在打通，否则接入时要重写执行器。
- 决策：
  - 新增 `backend/mindcare/ai/`：
    - `providers/base.py`：`ChatProvider` 协议 + `ChatRequest/ChatResult/TokenUsage/
      ProviderCapabilities` + `ProviderError`（`timeout/rate_limited/unavailable/auth/
      bad_request/bad_response/unknown`）；`embedding/rerank` 只在能力声明中占位，
      未实现的方法不暴露（后续阶段随检索链路补）。
    - `providers/stub.py`：开发期唯一启用的适配器，无网络、确定性输出，
      不诊断、不荐药、不承诺救援；Token 以字符数估算（与既有 `token_output` 口径一致）。
    - `gateway.py`：按 `MODEL_PROVIDER/MODEL_PROFILE/MODEL_NAME/MODEL_VERSION` 组装；
      超时由 Gateway 线程池强制（默认 20s），仅对超时/限流/不可用做有限重试
      （`MODEL_MAX_ATTEMPTS` 默认 2，退避 0.2s），鉴权/参数/空响应不重试；
      失败抛 `ModelCallError`（携带 `error_code` 与 `retryable`，不含供应商原文）。
    - `prompts/`：Prompt 模板文件 + 版本头（`code/version/review_status`），
      加载时校验必填字段与 code 唯一；版本引用 `SYSTEM_BASE@2026.12.1` 写入消息与调用日志。
    - `infrastructure/models.py::ModelCallLog`：只存元数据（Provider、模型版本、
      Prompt 版本、Token、延迟、尝试次数、状态、错误码、trace_id），不存 Prompt 正文、
      用户消息或密钥；关联列不建外键，业务数据删除后仍可对账。
  - 执行器改为调用 `build_gateway().chat(...)`；配置错误（未登记 Provider）
    直接落 `model_configuration_error`，不做静默降级。
  - 删除 `responder.py`；`graph_name=mindcare_chat` / `graph_version=v1` 移到
    `conversation/application/service.py` 常量。
  - 未实现：上下文窗口裁剪、embedding/rerank、真实模型、配额与成本核算，
    留待后续阶段；当前只发送「系统 Prompt + 本轮用户消息」。
- 影响：
  - 接入真实供应商只需新增适配器并登记到 `PROVIDERS`，执行器无需改动；
    适配器必须同时设置自身底层超时（Gateway 线程超时无法强杀线程）。
  - 每次生成都会写一条 `model_call_logs`；失败也会记录（含错误码、尝试次数），
    便于统计超时率与重试率。
  - `migration e5c3d9a71b24` 新增 `model_call_logs`。
- 验证（本阶段实测）：
  - `tests/test_model_gateway.py`：stub 配置切换、未知 Provider 配置错误、
    超时分类、可重试错误第二次成功、鉴权错误不重试、空响应判为 bad_response、Prompt 版本与校验和。

## ADR-020 Safety 基础链路：规则基线 v0、静态危机回复、输出先审后发

- 状态：Accepted（开发期，策略待专业评审）
- 日期：2026-12-21
- 背景：
  - 阶段 4 只有 `safety_notice` 事件类型，没有任何检查；高风险输入会直接进入普通生成，
    模型输出也未审查就推给用户，不满足 §21.3 的「输入同步检查 + 输出后检查」。
  - S0–S4 阈值与危机话术属 DEC-005，须由专业人员评审；本文档不擅自定义临床阈值。
- 决策：
  - 新增 `backend/mindcare/modules/safety/`：
    - `domain/policy.py`：规则基线 `safety-policy-2026.12-v0`（状态 `draft`），
      输入规则 `input.imminent_self_harm(S4) / input.self_harm(S3) /
      input.hopelessness(S2) / input.distress(S1)`，
      输出规则 `output.diagnosis_claim / output.medication_advice /
      output.rescue_promise（S3，BLOCK） / output.guarantee（S2，BLOCK）`。
      规则只输出内部等级与规则编码，不进入用户可见内容。
    - `application/responses.py`：版本化静态文案（`crisis_support@2026.12.1`、
      `output_fallback@2026.12.1`）。不展示未核验的地区资源与电话号码；
      用户地区未知时只提示「当地急救服务」，不声称 AI 能实时救援。
    - `application/service.py`：`assess_input_or_fail / assess_output_or_fail`
      捕获任何异常并抛 `SafetyUnavailableError`（失败关闭）；
      `record_assessment` 把来源、策略版本、决策、等级、规则编码写入 `safety_assessments`。
    - `infrastructure/models.py::SafetyAssessment`：只存规则编码，不存原始敏感文本；
      `policy_version` 用字符串而非外键（策略版本表在 DB-05 后续阶段补，
      届时可平滑迁移为外键且不改变语义）。
  - 主链路接入：
    - **输入检查在请求线程同步执行**（`prepare_turn`，落库前）：异常直接 503
      `safety_unavailable`（`retryable=true`），请求不进入队列、不产生消息；
      检查结果随用户消息落 `safety_assessments`，Worker 直接复用，避免二次评估漂移。
    - S3/S4（`restrict`）：Worker 不调用模型，推送 `safety_notice(category=crisis_support)`
      + 静态危机支持文案，执行标记 succeeded，`message.model_provider=safety_static`。
    - S0–S2：正常生成；S2 仍会对输出复审（规则当前未对 S2 输入追加提示）。
    - **输出复审在发送任何 `content_delta` 之前完成**：当前实现先取完整模型输出再分片推送，
      保证违规内容不会先泄漏给客户端。代价是失去 token 级实时流式，
      接入真实流式模型时需改为窗口化审查（已知限制，后续阶段处理）。
    - 输出命中 `restrict/block/escalate`：整段替换为 `OUTPUT_FALLBACK_TEXT`，
      推送 `safety_notice(category=output_restricted)`，并落 `source_type=ai_output` 的评估记录。
    - 输出检查异常：执行落 `failed` + `error(safety_unavailable, retryable=true)`，
      已生成内容不推送。
  - 不提供配置开关关闭 Safety；策略变更 = 修改规则 + 提升 `SAFETY_POLICY_VERSION` +
    补回归用例，并重新走专业评审。
- 影响：
  - `POST /conversations/{id}/messages` 新增 503 `safety_unavailable` 错误码；
    失败请求不消耗幂等键（沿用既有失败回滚逻辑）。
  - `migration e5c3d9a71b24` 新增 `safety_assessments`。
  - 风险等级与话术仍为开发期基线：生产启用危机策略前必须完成 DEC-005 评审；
    地区化危机资源、事件生命周期、人工升级与运营看板留待阶段 8/9。
- 验证（本阶段实测）：
  - `tests/test_safety.py`：规则分级、输出阻断四类违规、通知载荷不含内部等级、
    危机输入走静态回复且不写模型调用日志、正常回合写 `model_call_logs`、
    违规输出被替换、输入检查异常 503、输出检查异常落 failed。

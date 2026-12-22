# ADR 记录：接入真实模型 Provider（Phase 1）

依据实施文档 `MindCare_AI_PRD_Tech_Implementation_V1.0.md` §4.1 与 Phase 1 验收项。
本阶段把运行默认模型从本地 stub 切换为 `.env` 已配置的真实服务，并补上多轮上下文。

## ADR-0014 默认运行 Provider 为 DeepSeek（OpenAI-compatible），Stub 仅用于测试

- 状态：Accepted
- 日期：2026-12-22
- 背景：
  - ADR-019 规定开发期只启用本地 stub。产品进入真实对话验收后，stub 的确定性话术
    无法验证多轮理解、澄清与共情质量，也无法验证超时/限流/鉴权等真实故障路径。
  - 本地 `.env` 已存在 `DEEPSEEK_API_KEY / DEEPSEEK_BASE_URL / DEEPSEEK_MODEL`
    三项配置，服务为 OpenAI-compatible 协议；要求「变量名沿用现有配置，不让用户重复配置」。
- 决策：
  - `core/config.py` 映射 `DEEPSEEK_API_KEY / DEEPSEEK_BASE_URL / DEEPSEEK_MODEL`；
    密钥字段默认空串，只从环境/Secret 注入，日志与接口永不返回其值。
  - `MODEL_PROVIDER` 默认值改为 `deepseek`；`MODEL_NAME` 允许留空，
    由 `Settings.effective_model_name` 回落到 `DEEPSEEK_MODEL`。
    `stub` 保留在注册表中，仅供单元测试与离线回退。
  - 新增 `ai/providers/deepseek.py`：标准库 `urllib` 直连 `/chat/completions`，
    不引入供应商 SDK；请求固定 `stream=false`，支持 `max_tokens/temperature`。
    - 错误分类：401/403 → `auth`；429 → `rate_limited`；400/404/422 → `bad_request`；
      5xx → `unavailable`；socket/连接超时 → `timeout`；JSON 或结构不合法 → `bad_response`。
    - 异常文本只保留 `http_status=<code>` 与协议字段名，不含 Prompt、用户原文与响应正文。
    - 响应缺少 `usage` 时按字符估算 Token（中文 1.5 字符/token、ASCII 4 字符/token），
      并在代码注释中声明「不据此计费」。
  - `build_gateway` 改为 `provider_cls.from_settings(settings)`：
    `deepseek` 在凭证缺失时抛 `ModelConfigurationError`（部署配置错误），
    不允许静默回退 stub；`StubChatProvider` 同样实现 `from_settings`。
  - 多轮上下文：`draft_response` 在节点内短事务读取本会话最近
    `CONVERSATION_HISTORY_MAX_MESSAGES`（默认 10）条消息，按
    `CONVERSATION_HISTORY_MAX_CHARS`（默认 4000）截断字符总量，
    排除当前回合的输入消息与输出占位消息后按时间正序拼接。
    历史只在调用瞬间存在于内存，**不写入 AgentState / Checkpoint**，
    避免用户正文进入 Redis 快照。
  - Admin `runtime` 视图新增 `credential_configured` 布尔位（只表示是否已配置），
    并暴露 `effective_model_name`，避免"后台显示已切换、实际没生效"。
  - 测试侧：`tests/conftest.py` 强制 `MODEL_PROVIDER=stub`（环境变量优先级高于 `.env`），
    保证测试永不外呼真实模型；真实 Provider 的协议与错误分类用注入 transport 的单元测试覆盖。
- 影响：
  - 生产/开发默认调用真实模型；模型不可用时按 Gateway 错误码落终态，
    对话 SSE 以 `generation_failed` / `model_*` 结束，Safety 链路不受影响。
  - 超时默认从 20s 调整为 60s（真实模型长回答需要），仍可在 `.env` 覆盖。
  - 多轮历史按条数与字数双重截断，长会话只保留最近上下文；
    摘要式压缩留待后续阶段（与 `memory_summary_min_messages` 一并设计）。
  - 未实现：流式增量输出（当前为整段生成后分片推送）、成本配额与多模型路由。

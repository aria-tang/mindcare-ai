# ADR 记录：可观测性、质量门禁与交付基线（Phase 7）

依据实施文档 `MindCare_AI_PRD_Tech_Implementation_V1.0.md` Phase 7。

## ADR-0016 探针分层、零依赖指标、评测/备份/性能脚本与 CI 门禁

- 状态：Accepted
- 日期：2026-12-23
- 背景：
  - Phase 7 要求「Dockerfile、生产 Compose/部署说明、健康检查、日志和监控补齐」，
    但 `/health` 只返回静态 ok，无法区分「进程活着」与「依赖可用」；
    仓库没有任何指标端点、没有 CI、没有 Dockerfile。
  - 生产 Compose 的健康检查需要一个能反映依赖状态的探针，否则 MySQL 挂了
    容器仍被判定为健康，负载均衡会继续打流量。
  - `mypy` 基线为 31 个错误（AgentState 与 LangGraph 的 dict 状态签名不匹配等），
    直接纳入 CI 会红；靠放宽 `[tool.mypy]` 或批量 `type: ignore` 通过等于放弃门禁。
  - 检索评测集只有 3 篇玩具语料 / 5 条查询，无法评估 Phase 6 的 30 篇真实内容；
    Phase 2 遗留项（30 条评测集与 Recall@K/MRR）仍未闭环。
  - 数据安全项要求「备份恢复」可验证，但本机 MySQL 跑在容器里，宿主机无客户端。

- 决策：
  1. **探针分层**：`/health` 保持纯静态（存活探针，永不查依赖）；
     新增 `/readyz`（就绪探针）检查 MySQL/Redis/MinIO/Milvus，
     其中 MySQL、Redis 为关键依赖（任一失败返回 503），
     MinIO、Milvus 为非关键（RAG 可降级，不阻断情绪对话），只上报状态。
  2. **零依赖指标**：`core/metrics.py` 用进程内字典聚合请求量、状态码、
     耗时直方图与依赖状态，`/metrics` 输出 Prometheus 文本格式，
     **不引入 prometheus_client 等新依赖**（避免改变技术栈与安装体积）。
     标签优先取路由模板（`scope["route"].path`）并做 500 条序列基数保护。
     多副本部署时由各副本分别抓取、在监控侧聚合，不追求跨进程一致。
  3. **30 条检索评测集**：`tests/data/rag_retrieval_eval_v1.json` 只存查询与
     人工标注的相关标题，语料运行时从 Phase 6 内容包加载（避免正文副本漂移）。
     离线用 `local-hash-v1` 做回归护栏（阈值取实测值下浮），
     真实效果由 `infrastructure/scripts/evaluate_retrieval.py`
     走 BGE-M3 + Milvus 输出 Recall@1/3/5、MRR、nDCG@5 基线。
  4. **类型检查双层落地**：修完 mypy 错误并把 `mypy` 零错误纳入 CI；
     不允许批量 `type: ignore`，不修改 `[tool.mypy]` 配置放宽严格度。
  5. **备份恢复可演练**：`infrastructure/scripts/backup_restore.py` 通过
     `docker exec` 调用容器内 `mysqldump`/`mysql`，`drill` 子命令用哨兵表
     完成「备份 → 删表 → 恢复 → 校验」的闭环，避免只写文档不做验证。
  6. **性能只记录基线不设 SLA**：`infrastructure/scripts/bench_perf.py`
     覆盖 Embedding 批处理、RAG 延迟、对话 P50/P95、并发事件流、队列积压；
     `--stub` 用于可复现的编排开销基线，真实 Provider 数值单独记录。
  7. **单镜像多角色交付**：API 与 Worker 共用同一镜像（仅 command 不同），
     BGE-M3 权重不入镜像（体积 2.27GB），通过卷挂载；
     nginx 反代对 SSE 路径关闭缓冲，避免事件流被攒包。

- 影响：
  - `/health` 与 `/readyz` 语义分离后，Compose/K8s 探针必须分别配置；
    `/metrics` 需加入响应封装豁免名单（`_EXEMPT_PATHS`），否则会被包成 JSON。
  - 指标为单进程内存态，重启清零；需要历史趋势时依赖 Prometheus 侧存储。
  - `/readyz` 对 MinIO/Milvus 只做 TCP 探测，**不能证明凭证与权限正确**；
    生产巡检仍以 `infrastructure/scripts/check_infra.py`（含凭证校验）为准。
  - 备份脚本依赖本机 docker 与容器名（默认 `mindcare-mysql`），
    跨环境需用 `MYSQL_CONTAINER` 覆盖；未实现 PITR 与异地存储。
  - 未做：OpenTelemetry 接线（`OTEL_EXPORTER_OTLP_ENDPOINT` 目前只声明未使用）、
    真实告警通道、K8s 清单、压测工具（locust/k6）级并发建模。

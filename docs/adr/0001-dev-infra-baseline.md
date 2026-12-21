# ADR 记录：开发环境基础设施版本基线

依据《MindCare_AI_PRD_Technical_Design_V1.0.md》第十一部分 DEC-012（Docker 镜像 tag/digest、Python/Node 版本和依赖锁定）与本机已有镜像清单，记录以下偏离与决策。

## ADR-001 开发环境 MySQL 使用 8.0.39

- 状态：Accepted（仅限开发环境）
- 日期：2026-12-21
- 决策人：项目开发（用户授权"docker 镜像优先复用已有镜像"）
- 背景：总文档要求 MySQL 8.4 基线；本机仅有 `mysql:8.0.39`。
- 决策：开发环境使用 `mysql:8.0.39`。
- 影响分析：8.0 起已支持 `utf8mb4_0900_ai_ci`（实测服务端字符集/排序规则一致），本文档 DDL 模板兼容。
- 生产要求：仍须锁定 MySQL 8.4 镜像 tag + digest，并在 8.4 空库执行 Alembic 全量升级验证后方可标记部署可用。

## ADR-002 开发环境 Redis 单实例多 DB 隔离

- 状态：Accepted（仅限开发环境）
- 日期：2026-12-21
- 决策人：项目开发
- 背景：总文档建议生产环境 Broker 与 Cache 拆分；本机仅有 `redis:6-alpine` 单镜像。
- 决策：开发期单实例，按 DB 隔离：0=cache、1=broker、2=result backend。
- 影响分析：Broker 与 Cache 共享内存与 `maxmemory` 策略，开发期可接受，生产必须拆分并单独配置 `noeviction`。

## ADR-003 Milvus 与对象存储拓扑

- 状态：Accepted（仅限开发环境）
- 日期：2026-12-21
- 决策人：项目开发
- 决策：`milvusdb/milvus:v2.5.0` standalone + `quay.io/coreos/etcd:v3.5.5` + 复用 MinIO（独立 bucket `milvus-data`），GUI 使用 `zilliz/attu:v2.6.5`（profile=tools，默认不启动）。
- 影响分析：业务 Bucket（`mindcare-*`）与 Milvus Bucket 物理隔离但同实例，生产需评估独立实例或独立凭证。
- 注：`v2.5.0` 镜像本地无 digest 信息（`<none>`），生产必须重新锁定 digest。

## ADR-004 Python 运行时

- 状态：Accepted
- 日期：2026-12-21
- 决策：统一使用 Python 3.13.18（本机 Anaconda 环境 `F:\Anaconda\install\envs\py313` 作为 uv 基础解释器，`.venv` 由 uv 管理）。
- 影响分析：满足总文档"Python 3.13/uv 环境通过"验收要求。

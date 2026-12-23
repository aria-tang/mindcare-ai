# MindCare AI 生产部署说明（单机 Docker Compose）

本文档对应仓库内新增的生产交付物：

| 文件 | 作用 |
|---|---|
| `Dockerfile` | 多阶段构建，uv 安装依赖，API 与 Worker 共用同一镜像，非 root 运行 |
| `.dockerignore` | 构建上下文排除清单（本地环境、模型权重、密钥、测试与前端依赖） |
| `docker-compose.prod.yml` | 生产编排：mysql / redis / redis-checkpoint / minio / etcd / milvus / api / worker / worker-beat / web |
| `infrastructure/nginx/mindcare.conf` | 静态站点 + 反代，SSE 关闭缓冲 |
| `.github/workflows/ci.yml` | CI：ruff check / mypy / alembic + pytest |

> 适用范围：单机（单 VM）部署。多副本、K8s、托管数据库/对象存储不在本文件范围内。
> 本文档中的命令以 Linux 部署机为例（PowerShell 下需把行末 `\` 换成反引号 `` ` `` 或写成一行）。

---

## 1. 前提条件

1. **Docker 与 Compose v2**
   - Docker Engine ≥ 23（构建依赖 BuildKit，`Dockerfile` 使用了 cache mount）；
   - `docker compose version` ≥ v2.24。
2. **仓库与前端产物**
   - 代码已 checkout 到部署机（例如 `/srv/mindcare-ai`）；
   - 前端已构建：`cd apps/web && npm ci && npm run build`，产出 `apps/web/dist`（`web` 服务直接挂载该目录，镜像内不含前端）。
3. **模型文件就位（不进镜像）**
   - 宿主目录 `./models/embedding/bge-m3` 必须存在且包含 `config.json`、`pytorch_model.bin`、
     `tokenizer.json`、`sentencepiece.bpe.model` 等文件（体积 GB 级，严禁入库、严禁 COPY 进镜像）；
   - compose 会把该目录**只读**挂载到容器内 `/app/models/embedding/bge-m3`，
     与配置项 `BGE_M3_MODEL_PATH=models/embedding/bge-m3`（相对容器 WORKDIR `/app`）对应；
   - 目录缺失时进程不会崩（RAG 降级为 `embedding_unavailable`），但知识检索与引用不可用。
4. **Secret 管理**
   - 生产密钥（数据库口令、JWT 密钥、MinIO 凭证、`DEEPSEEK_API_KEY`）必须由 Secret 管理系统
     （Vault / 云厂商 Secret Manager / 部署流水线变量）在部署时写入 `.env.production`；
   - `.env.production` **已加入 `.gitignore`**，禁止提交到仓库，禁止写进镜像或 compose 文件。

---

## 2. 生产配置 `.env.production`

```bash
# 从模板起步（模板内全是开发占位值，必须逐个替换）
cp .env.example .env.production
chmod 600 .env.production
```

compose 的变量插值（`${MINIO_ROOT_USER}` 等）与服务的 `env_file` 都读这个文件，
所以**所有命令都要带 `--env-file .env.production`**（否则插值取不到值，compose 会直接报错提示）。

### 2.1 必填变量清单

| 变量 | 生产取值 / 说明 |
|---|---|
| `APP_ENV` | `production`（**必须**：非 production 下 Redis Checkpointer 不可用会降级为内存实现，生产要求 fail-closed） |
| `APP_PUBLIC_URL` | 对外站点地址，例如 `https://mindcare.example.com` |
| `APP_LOG_LEVEL` / `APP_LOG_JSON` | `INFO` / `true`（JSON 结构化日志，见第 6 节） |
| `JWT_SECRET` | 随机高位强度密钥，**每次环境独立**，禁止沿用占位值 `CHANGE_ME` |
| `DATABASE_URL` | `mysql+pymysql://<MYSQL_USER>:<MYSQL_PASSWORD>@mysql:3306/mindcare?charset=utf8mb4`（服务名 `mysql`，不是 127.0.0.1） |
| `MYSQL_ROOT_PASSWORD` | MySQL root 口令（同时被 `mysql` 服务与 compose 插值使用） |
| `MYSQL_DATABASE` / `MYSQL_USER` / `MYSQL_PASSWORD` | 库名 `mindcare`、应用账号与口令（应用账号只需该库权限） |
| `REDIS_CACHE_URL` | `redis://redis:6379/0` |
| `CELERY_BROKER_URL` / `CELERY_RESULT_BACKEND` | `redis://redis:6379/1` / `redis://redis:6379/2` |
| `CHECKPOINT_REDIS_URL` | `redis://redis-checkpoint:6379/0`（Redis 8 + RedisJSON/RediSearch，禁止淘汰） |
| `MINIO_ENDPOINT` | `minio:9000`（服务间内网地址） |
| `MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD` | MinIO root 凭证；也是 compose 给 Milvus 传的访问凭证 |
| `MINIO_ACCESS_KEY_REFERENCE` / `MINIO_SECRET_KEY_REFERENCE` | 应用使用的 MinIO 凭证，**必须与上两项一致**（代码直接用作 access/secret key） |
| `MINIO_BUCKET_UPLOADS` / `MINIO_BUCKET_PROCESSED` | 例如 `mindcare-uploads` / `mindcare-processed` |
| `MILVUS_URI` | `http://milvus:19530` |
| `MILVUS_COLLECTION_KNOWLEDGE` / `MILVUS_COLLECTION_MEMORY` | 保持版本化集合名（换模型/维度必须换集合名） |
| `DEEPSEEK_API_KEY` | 真实模型凭证，**只在 Secret 中**；缺失会让对话直接落 `model_configuration_error`（不静默降级为 stub） |
| `DEEPSEEK_BASE_URL` / `DEEPSEEK_MODEL` | `https://api.deepseek.com` / `deepseek-chat` |
| `MODEL_PROVIDER` / `MODEL_PROFILE` / `MODEL_NAME` | `deepseek` / `conversation_default` / 留空表示用 Provider 默认模型 |
| `BGE_M3_MODEL_PATH` | `models/embedding/bge-m3`（与 volume 挂载路径一致） |
| `UPLOAD_MAX_BYTES` | `20971520`（20MB，与 nginx `client_max_body_size 21m` 对齐） |
| `CELERY_TASK_ALWAYS_EAGER` | `false`（生产必须走真实队列；`true` 会让生成任务在 API 进程内同步执行） |
| `CHAT_SYNC_WAIT_SECONDS` / `CHAT_TASK_*_TIME_LIMIT_SECONDS` | 保持默认或按容量调整（硬超时必须小于 nginx SSE `proxy_read_timeout`） |
| `MILVUS_MINIO_BUCKET` | Milvus 使用的 MinIO bucket，默认 `milvus-data`（可选） |
| `IMAGE_TAG` | 期望部署的镜像 tag（默认 `0.1.0`，见第 3 节） |

其余变量（`CARE_*`、`TOOL_*`、`KNOWLEDGE_*`、`OUTBOX_*`、`UPLOAD_ALLOWED_EXTENSIONS` 等）保留
`.env.example` 中的默认值即可，改动前请先确认对应 ADR。

### 2.2 配置自检

```bash
# 只做语法与插值校验，不启动容器
docker compose -f docker-compose.prod.yml --env-file .env.production config --quiet

# 检查关键项没有残留占位值（应无输出）
grep -nE "CHANGE_ME|localhost|127\.0\.0\.1:(3316|6389|6390|9010|19540)" .env.production
```

---

## 3. 构建镜像

```bash
# IMAGE_TAG 同时用于 compose 的 image 字段，发版时递增
export IMAGE_TAG=0.1.0
docker compose -f docker-compose.prod.yml --env-file .env.production build api
```

要点：

- builder 阶段用 `uv sync --frozen --no-dev --no-install-project`，严格按 `uv.lock` 安装
  运行期依赖到 `/app/.venv`；项目包本身不安装，运行期靠 `PYTHONPATH=/app/backend` 导入；
- runtime 阶段只保留 `.venv` + `backend/` + `apps/` + `alembic.ini` + `database/` + `pyproject.toml`；
- 以 UID/GID `10001`（`mindcare` 用户）运行，容器内不落 root；
- `PYTHONDONTWRITEBYTECODE=1`、`PYTHONUNBUFFERED=1`，日志不因缓冲丢失；
- `worker`、`worker-beat` 复用同一个镜像，只是 `command` 不同，因此 `web` 之外**无需构建第二个镜像**。

---

## 4. 启动顺序

```bash
# ① 基础设施（互不映射宿主端口，只在内网互通）
docker compose -f docker-compose.prod.yml --env-file .env.production up -d mysql redis redis-checkpoint minio etcd milvus
docker compose -f docker-compose.prod.yml --env-file .env.production ps   # 期望全部 healthy

# ② 数据库迁移（用一次性容器执行；--no-deps 避免顺带拉起 api）
docker compose -f docker-compose.prod.yml --env-file .env.production run --rm --no-deps api alembic upgrade head
docker compose -f docker-compose.prod.yml --env-file .env.production run --rm --no-deps api alembic current

# ③ 应用进程（worker 消费队列，beat 触发定时任务，web 才是对外入口）
docker compose -f docker-compose.prod.yml --env-file .env.production up -d api worker worker-beat web
```

- 迁移必须在 api/worker 启动**之前**完成，否则接口会因缺表报错；
- `beat` 单实例（outbox 发布、索引对账、关怀调度、过期清理都依赖它），**不要**与 `worker` 合并或扩容多个副本；
- 首次部署还需创建管理员账号。`infrastructure/scripts` 未打进镜像（见 `.dockerignore`），
  两种做法等选其一（优先第二种，避免把运维脚本复制进运行容器）：

  ```bash
  # 方式 A：宿主机装好 uv 后用同一套连接串执行（DATABASE_URL 需指向可达的 MySQL）
  DATABASE_URL='mysql+pymysql://<MYSQL_USER>:<MYSQL_PASSWORD>@127.0.0.1:3306/mindcare?charset=utf8mb4' \
    uv run python infrastructure/scripts/create_admin.py admin '<强口令>' super_admin

  # 方式 B：临时拷脚本进运行容器（api 的 3306 端口未对外时，需在容器网络内执行）
  docker compose -f docker-compose.prod.yml --env-file .env.production \
    cp infrastructure/scripts/create_admin.py api:/tmp/create_admin.py
  docker compose -f docker-compose.prod.yml --env-file .env.production \
    exec api python /tmp/create_admin.py admin '<强口令>' super_admin
  ```

  注：方式 A 需要 MySQL 端口可达；当前编排中 MySQL 不映射宿主端口，需临时打开或使用 SSH 隧道。

---

## 5. 健康检查与探针语义

| 端点 | 语义 | 使用方 |
|---|---|---|
| `GET /health` | **存活**：进程能处理请求即 200，不检查依赖 | 容器/进程重启判定（liveness） |
| `GET /readyz` | **就绪**：检查 MySQL（`SELECT 1`）与 Redis（`PING`）；任一不可用返回 **503 + `degraded`**。MinIO / Milvus 只上报状态，不影响就绪（RAG 可降级） | `api` 服务健康检查、LB 摘流（readiness） |
| `GET /metrics` | Prometheus 文本指标（`text/plain; version=0.0.4`） | Prometheus 抓取（**不对外暴露**） |

```bash
# 容器内健康检查即用它（compose 中配置为 healthcheck）
docker compose -f docker-compose.prod.yml --env-file .env.production exec api curl -fsS http://127.0.0.1:8000/readyz

# 从宿主核对
curl -fsS http://127.0.0.1:8000/health
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/readyz
```

其他服务的健康检查（均与开发 compose 一致）：MySQL `mysqladmin ping`、Redis `redis-cli ping`、
MinIO `mc ready local`、etcd `etcdctl endpoint health`、Milvus `curl -f http://localhost:9091/healthz`，
web 使用 `wget --spider /nginx-health`（不依赖后端，避免后端故障把 web 一起判死），
worker 使用 `celery -A apps.worker.main:celery_app inspect ping`（收到 `pong` 才算健康）。

> `/readyz` 的 TCP 探测只证明端口可达，不校验凭证与权限；生产巡检请另跑
> `python infrastructure/scripts/check_infra.py`（含凭证校验）。

---

## 6. 日志与指标

### 6.1 日志

- 生产必须 `APP_LOG_JSON=true`，应用输出单行 JSON（`structlog`），便于采集；
- 容器日志走 `json-file` 驱动，compose 内已限制 `max-size: 20m` / `max-file: 5`（避免撑满磁盘）；
- 查看与过滤：

  ```bash
  docker compose -f docker-compose.prod.yml --env-file .env.production logs -f --tail=200 api
  docker compose -f docker-compose.prod.yml --env-file .env.production logs --since 30m worker | grep '"level":"error"'
  ```

- 日志中不含 Prompt 正文、用户原文与任何密钥；`request_id` 贯穿 API 响应头 `X-Request-ID` 与日志。

### 6.2 Prometheus 抓取示例

`/metrics` 只在 api 容器内网与宿主回环可达（`127.0.0.1:8000`），nginx 已显式 `deny all`。
若 Prometheus 与 api 同机：

```yaml
# prometheus.yml
scrape_configs:
  - job_name: mindcare-api
    metrics_path: /metrics
    scrape_interval: 30s
    static_configs:
      - targets: ["127.0.0.1:8000"]
```

若 Prometheus 在另一台机器/容器，建议把 api 端口通过内网监听或 SSH 隧道暴露，**不要把 8000 直接暴露公网**。

常用告警起点：

- `up{job="mindcare-api"} == 0`（抓取失败）；
- `GET /readyz` 连续 3 次 503（MySQL / Redis 不可用）；
- 指标中的依赖状态（`/readyz` 每次探测都会刷新 `set_dependency_up`）持续为 0；
- `outbox.dead_letter`、`agent.checkpointer.redis_unavailable` 等告警类日志出现（见各阶段 ADR）。

---

## 7. 备份与恢复

### 7.1 MySQL（业务事实来源）

```bash
# 备份（gzip 压缩，带时间戳）
docker compose -f docker-compose.prod.yml --env-file .env.production exec -T mysql \
  sh -c 'exec mysqldump -uroot -p"$MYSQL_ROOT_PASSWORD" --single-transaction --quick \
  --routines --triggers --events --default-character-set=utf8mb4 mindcare' \
  | gzip > "mindcare-$(date +%Y%m%dT%H%M%S).sql.gz"

# 恢复（先停 api/worker，避免写入干扰）
docker compose -f docker-compose.prod.yml --env-file .env.production stop api worker worker-beat
gunzip -c mindcare-YYYYmmddTHHMMSS.sql.gz | \
  docker compose -f docker-compose.prod.yml --env-file .env.production exec -T mysql \
  sh -c 'exec mysql -uroot -p"$MYSQL_ROOT_PASSWORD" --default-character-set=utf8mb4 mindcare'
docker compose -f docker-compose.prod.yml --env-file .env.production start api worker worker-beat
```

注意事项：

- `--single-transaction` 仅对 InnoDB 有效（本项目全部表为 InnoDB）；
- 备份文件含全部业务数据，按机密数据保管，禁止进仓库与工单附件；
- 恢复后执行 `alembic current` 确认版本与备份时刻一致。

### 7.2 MinIO（原始文件 / 附件）

```bash
# 备份：直接打包数据卷（停机最稳；不停机时对象可能写入一半）
docker run --rm -v mindcare-ai-prod_minio_data:/data -v "$PWD/backups:/backup" alpine:3.20 \
  tar czf /backup/minio-$(date +%Y%m%d).tar.gz -C /data .

# 或使用 mc 做镜像同步（不停机，需网络与目标桶）
docker compose -f docker-compose.prod.yml --env-file .env.production exec minio \
  sh -c 'mc alias set src http://127.0.0.1:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" && mc mirror --overwrite src /data-backup'
```

恢复：停止 `api`/`worker` 后把归档解压回同名数据卷（`docker run --rm -v <卷>:/data -v <归档目录>:/backup alpine tar xzf ...`），
再启动应用。Milvus 的向量可由 MySQL + MinIO 原始文件重建（`POST /api/v1/admin/knowledge/index/rebuild`），
**Milvus 与 etcd 数据卷不是事实来源**，可不做精细备份，丢失后重建索引即可。

### 7.3 恢复演练要求

- 每季度至少一次「从备份恢复到临时库 + 跑 `alembic current` + 抽样查询」的演练；
- 演练结论（耗时、数据缺口、失败点）需要记录；**本文档未包含已完成演练的证据**。

---

## 8. 滚动升级与回滚

```bash
# ① 备份（见第 7 节）与前端产物更新
cd apps/web && npm ci && npm run build && cd ../..

# ② 构建新镜像（新 tag）
export IMAGE_TAG=0.1.1
docker compose -f docker-compose.prod.yml --env-file .env.production build api

# ③ 迁移（迁移要求向前兼容：旧版本进程仍能工作）
docker compose -f docker-compose.prod.yml --env-file .env.production run --rm --no-deps api alembic upgrade head

# ④ 先换 worker（避免新任务被旧 Worker 消费），再换 api，最后 reload nginx
docker compose -f docker-compose.prod.yml --env-file .env.production up -d --no-deps worker worker-beat
docker compose -f docker-compose.prod.yml --env-file .env.production up -d --no-deps api
docker compose -f docker-compose.prod.yml --env-file .env.production exec web nginx -s reload

# ⑤ 验证
curl -fsS http://127.0.0.1:8000/readyz
```

回滚：

```bash
# 应用回滚：把 IMAGE_TAG 指回上一个已知良好版本
export IMAGE_TAG=0.1.0
docker compose -f docker-compose.prod.yml --env-file .env.production up -d --no-deps api worker worker-beat

# 数据库回滚：alembic downgrade 只用于确认过的可逆迁移；
# 不可逆变更用第 7.1 节的备份恢复，并对齐到与镜像匹配的版本
docker compose -f docker-compose.prod.yml --env-file .env.production run --rm --no-deps api alembic downgrade -1
```

单机 compose 的「滚动」本质是短暂中断（`up -d` 会先停后起）。若要求零中断，
需要多副本 + 外部 LB + 共享数据库，当前编排未覆盖（见第 9 节）。

---

## 9. 已知未验证项（务必在真实上线前补齐）

1. **未在真实云环境 / K8s 演练**：本编排只在单机 Docker Compose 假设下编写，
   未在多节点、K8s、托管 MySQL/Redis/MinIO/Milvus 下验证。
2. **未接入真实告警通道**：Prometheus / Alertmanager / 日志采集（Loki、ELK）均未接入，
   现有只有 `/metrics` 与 JSON 日志；告警规则、值班与升级路径未落地。
3. **未做压测与容量评估**：`worker -c 2`、MySQL `max-connections`、nginx 连接数、SSE 并发上限
   均为经验值，没有压测数据支撑；`CHAT_TASK_*_TIME_LIMIT_SECONDS` 与 nginx `proxy_read_timeout` 的
   组合关系未在长生成场景下验证。
4. **本机 MinIO 预签名 URL 的内网可达性问题**：`MINIO_ENDPOINT=minio:9000` 服务间可用，
   但它签发的预签名上传/下载 URL 主机名指向内网服务名，浏览器无法直接访问。
   生产需为 MinIO 配置对外可达域名（或经 nginx 增加 `/minio/` 反代并同步调整 endpoint 与签名主机），
   **当前编排未提供该入口**，文件上传链路在生产形态下尚未端到端验证。
5. **TLS 未在编排内终止**：`web` 只监听 80，证书与 HTTPS 需由上层 LB / 网关提供，
   该组合未实测；同时 `SPA` 与 SSE 在 HTTP/2 下的行为未验证。
6. **单点风险**：MySQL / Redis / Milvus / etcd 均为单实例，无主从与故障切换；
   `redis-checkpoint` 丢失会导致会话不可续跑（可恢复性下降，不影响已落库数据）。
7. **备份恢复未演练**：第 7 节是操作步骤，尚未在真实数据量上执行过完整恢复。
8. **CI 未覆盖端到端**：CI 中 MinIO / Milvus 未启动，相关知识/文件/RAG 用例会自动 skip；
   `alembic check` 在 MySQL 不可达时降级为告警（YAML 中已注明原因），因此 CI 绿灯不等于全链路验证通过。
9. **镜像未做安全扫描**：未接入 Trivy/Grype 等 CVE 扫描与 SBOM 生成；
   `python:3.13-slim` 与 `nginx:alpine` 的补丁节奏需运维跟进。
10. **`infrastructure/scripts/*` 未打进镜像**：容器内无法直接执行运维脚本
    （`check_infra.py`、`create_admin.py`、`evaluate_retrieval.py`），需临时 `docker cp` 或宿主 `uv run`。

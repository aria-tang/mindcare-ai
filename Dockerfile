# MindCare AI 生产镜像。
#
# 设计要点：
#   1. 同一镜像同时服务 API 与 Worker（compose 里用 command 覆盖启动方式）：
#        API    : uvicorn apps.api.main:app --host 0.0.0.0 --port 8000
#        Worker : celery -A apps.worker.main:celery_app worker -Q ai,indexing,notification,maintenance
#        Beat   : celery -A apps.worker.main:celery_app beat       （单实例，定时任务）
#   2. 多阶段构建：builder 用 uv 按 uv.lock 冻结安装运行期依赖到 /app/.venv，
#      runtime 只保留 venv + backend/ + apps/ + alembic.ini + database/ + pyproject.toml。
#   3. 项目包本身不安装进 venv（--no-install-project），运行期靠 PYTHONPATH=/app/backend
#      导入 mindcare，避免 site-packages 与源码两份副本不一致。
#   4. BGE-M3 权重体积大，绝不 COPY 进镜像；由 compose 把宿主 models/embedding/bge-m3
#      挂载到容器内同路径，配置项 BGE_M3_MODEL_PATH=models/embedding/bge-m3（相对 WORKDIR）。
#
# uv 版本与本地开发一致（uv --version = 0.13.17），保证 uv.lock 解析行为相同。

FROM python:3.13-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.13.17 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0 \
    UV_PROJECT_ENVIRONMENT=/app/.venv

WORKDIR /app

# 先只拷依赖清单，最大化层缓存命中（依赖不变时不重复解析下载）
COPY pyproject.toml uv.lock README.md ./

# --frozen         : 严格按 uv.lock 安装，禁止隐式更新锁文件
# --no-dev         : 不装 dev 依赖组（pytest / ruff / mypy 不进生产镜像）
# --no-install-project: 只装第三方依赖，项目包由 PYTHONPATH 提供
# --extra embedding: 装上本地 BGE-M3 运行时（FlagEmbedding + torch），
#                    否则知识入库/检索会降级为 embedding_unavailable
# 注：cache mount 需要 BuildKit（Docker 23+ 默认开启）
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --extra embedding --no-install-project

FROM python:3.13-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/backend \
    VIRTUAL_ENV=/app/.venv \
    PATH=/app/.venv/bin:$PATH

# curl 仅用于容器健康检查（/health、/readyz）与线上排障
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 mindcare \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin mindcare

WORKDIR /app

COPY --from=builder --chown=10001:10001 /app/.venv /app/.venv

# 运行期必需内容；tests/、models/ 与前端依赖（node_modules/dist）不进镜像（见 .dockerignore）
COPY --chown=10001:10001 backend ./backend
COPY --chown=10001:10001 apps ./apps
COPY --chown=10001:10001 alembic.ini ./
COPY --chown=10001:10001 database ./database
COPY --chown=10001:10001 pyproject.toml ./

# 非 root 运行（UID/GID 10001）
USER mindcare

EXPOSE 8000

# 默认启动 API；Worker 在 compose 中覆盖 command
CMD ["uvicorn", "apps.api.main:app", "--host", "0.0.0.0", "--port", "8000"]

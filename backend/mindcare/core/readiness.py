"""依赖就绪检查（`/readyz`）。

与 `/health`（进程存活，纯静态）区分：
  - `/health`   ：进程能处理请求即可返回 200，供容器存活探针使用；
  - `/readyz`   ：检查关键依赖（MySQL / Redis）是否可用，供负载均衡就绪探针使用。

判定规则：
  - 关键依赖（`CRITICAL_DEPENDENCIES`）任一不可用 → 整体 `degraded`，返回 503；
  - 非关键依赖（MinIO / Milvus）不可用只记录状态，不影响就绪（RAG 可降级，不阻断对话）。

探测方式：MySQL 执行 `SELECT 1`，Redis `PING`，MinIO/Milvus 做 TCP 连通性探测。
TCP 探测只能证明端口可达，不能证明凭证与权限正确；生产巡检需另跑
`infrastructure/scripts/check_infra.py`（含凭证校验）。
"""

from __future__ import annotations

import socket
from dataclasses import dataclass
from urllib.parse import urlparse

from redis import Redis
from sqlalchemy import text

from mindcare.core.config import get_settings
from mindcare.infrastructure.db.session import engine

CRITICAL_DEPENDENCIES = ("mysql", "redis")
_PROBE_TIMEOUT_SECONDS = 1.5


@dataclass(frozen=True)
class DependencyCheck:
    name: str
    ok: bool
    detail: str


def check_mysql() -> DependencyCheck:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return DependencyCheck("mysql", True, "select_ok")
    except Exception as exc:  # noqa: BLE001 - 就绪检查需吞掉所有驱动异常
        return DependencyCheck("mysql", False, type(exc).__name__)


def check_redis() -> DependencyCheck:
    try:
        client = Redis.from_url(
            get_settings().redis_cache_url,
            socket_connect_timeout=_PROBE_TIMEOUT_SECONDS,
            socket_timeout=_PROBE_TIMEOUT_SECONDS,
        )
        try:
            client.ping()
        finally:
            client.close()
        return DependencyCheck("redis", True, "ping_ok")
    except Exception as exc:  # noqa: BLE001
        return DependencyCheck("redis", False, type(exc).__name__)


def _tcp_probe(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=_PROBE_TIMEOUT_SECONDS):
            return True
    except OSError:
        return False


def check_minio() -> DependencyCheck:
    endpoint = get_settings().minio_endpoint
    parsed = urlparse(endpoint if "://" in endpoint else f"//{endpoint}")
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 9000
    ok = _tcp_probe(host, port)
    return DependencyCheck("minio", ok, "tcp_ok" if ok else "tcp_unreachable")


def check_milvus() -> DependencyCheck:
    parsed = urlparse(get_settings().milvus_uri)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 19530
    ok = _tcp_probe(host, port)
    return DependencyCheck("milvus", ok, "tcp_ok" if ok else "tcp_unreachable")


def run_checks() -> tuple[bool, list[DependencyCheck]]:
    """返回 (是否就绪, 各依赖检查结果)。"""
    checks = [check_mysql(), check_redis(), check_minio(), check_milvus()]
    ready = all(item.ok for item in checks if item.name in CRITICAL_DEPENDENCIES)
    return ready, checks

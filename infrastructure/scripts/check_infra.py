"""Step 2 基础设施连通性校验脚本。

校验项：
  1. MySQL 8.x 可连接、字符集 utf8mb4、目标库存在
  2. Redis 可连接（TCP + PING）
  3. MinIO S3 API 存活（/minio/health/live）
  4. Milvus 健康端点（/healthz）可达

用法： uv run python infrastructure/scripts/check_infra.py
"""

from __future__ import annotations

import socket
import sys
import urllib.request

import pymysql

MYSQL = dict(
    host="127.0.0.1",
    port=3316,
    user="mindcare_admin",
    password="admin123456",
    database="mindcare",
    charset="utf8mb4",
    connect_timeout=5,
)
REDIS_ADDR = ("127.0.0.1", 6389)
MINIO_URL = "http://127.0.0.1:9010/minio/health/live"
MILVUS_URL = "http://127.0.0.1:9101/healthz"

failures: list[str] = []


def check_mysql() -> None:
    try:
        conn = pymysql.connect(**MYSQL)
        with conn.cursor() as cur:
            cur.execute("SELECT VERSION(), @@character_set_server, @@collation_server")
            version, charset, collation = cur.fetchone()
            cur.execute("SELECT DATABASE()")
            db = cur.fetchone()[0]
        conn.close()
        ok = charset == "utf8mb4" and db == "mindcare"
        print(f"[{'OK' if ok else 'FAIL'}] MySQL {version} charset={charset} collation={collation} db={db}")
        if not ok:
            failures.append("mysql charset/db mismatch")
    except Exception as exc:  # noqa: BLE001
        failures.append(f"mysql: {exc}")
        print(f"[FAIL] MySQL 连接失败: {exc}")


def check_redis() -> None:
    try:
        with socket.create_connection(REDIS_ADDR, timeout=5) as sock:
            sock.sendall(b"PING\r\n")
            reply = sock.recv(64).decode().strip()
        ok = reply.startswith("+PONG")
        print(f"[{'OK' if ok else 'FAIL'}] Redis {REDIS_ADDR[0]}:{REDIS_ADDR[1]} {reply}")
        if not ok:
            failures.append("redis ping failed")
    except Exception as exc:  # noqa: BLE001
        failures.append(f"redis: {exc}")
        print(f"[FAIL] Redis 连接失败: {exc}")


def check_http(name: str, url: str) -> None:
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:  # noqa: S310
            code = resp.status
        ok = code == 200
        print(f"[{'OK' if ok else 'FAIL'}] {name} {url} -> HTTP {code}")
        if not ok:
            failures.append(f"{name} http {code}")
    except Exception as exc:  # noqa: BLE001
        failures.append(f"{name}: {exc}")
        print(f"[FAIL] {name} 不可达: {exc}")


def main() -> int:
    check_mysql()
    check_redis()
    check_http("MinIO", MINIO_URL)
    check_http("Milvus", MILVUS_URL)
    if failures:
        print(f"\n结果: FAIL ({len(failures)} 项) -> {failures}")
        return 1
    print("\n结果: PASS — 基础设施全部可用")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""阶段 7 数据库备份 / 恢复演练脚本。

为什么用 `docker exec`：本项目开发与演示环境的 MySQL 跑在 Compose 容器
（`mindcare-mysql`）里，宿主机不一定装 mysql 客户端；通过容器内自带的
`mysqldump` / `mysql` 客户端导出与导入，避免额外安装。

子命令：
  backup   导出一份 gzip 压缩的 SQL 全量备份，并写同目录 manifest（各表行数）
  restore  用备份文件覆盖恢复（会重建被覆盖的表，慎用）
  drill    备份恢复演练：建哨兵表 → 备份 → 删表 → 恢复 → 校验哨兵行是否回来
  list     列出已有备份

用法（仓库根目录）：
    uv run python infrastructure/scripts/backup_restore.py drill
    uv run python infrastructure/scripts/backup_restore.py backup
    uv run python infrastructure/scripts/backup_restore.py restore --file backups/mindcare-20261223-101500.sql.gz

凭证来源：优先读 `.env` 的 `DATABASE_URL`，缺失时回退到环境变量
（MYSQL_USER / MYSQL_PASSWORD / MYSQL_DATABASE）。脚本不会打印密码。
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote, urlparse

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKUP_DIR = REPO_ROOT / "backups"
CONTAINER = os.environ.get("MYSQL_CONTAINER", "mindcare-mysql")


def _load_env_file() -> dict[str, str]:
    values: dict[str, str] = {}
    env_path = REPO_ROOT / ".env"
    if not env_path.exists():
        return values
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def _db_settings() -> tuple[str, str, str, str]:
    """返回 (host_port, user, password, database)。"""
    env = _load_env_file()
    url = env.get("DATABASE_URL") or os.environ.get("DATABASE_URL", "")
    user = env.get("MYSQL_USER") or os.environ.get("MYSQL_USER", "mindcare_admin")
    password = env.get("MYSQL_PASSWORD") or os.environ.get("MYSQL_PASSWORD", "")
    database = env.get("MYSQL_DATABASE") or os.environ.get("MYSQL_DATABASE", "mindcare")
    host_port = ""
    if url:
        parsed = urlparse(url)
        user = unquote(parsed.username or user)
        password = unquote(parsed.password or password)
        database = (parsed.path or f"/{database}").lstrip("/") or database
        if parsed.hostname:
            host_port = f"{parsed.hostname}:{parsed.port or 3306}"
    return host_port, user, password, database


def _require_docker() -> None:
    if shutil.which("docker") is None:
        raise SystemExit("未找到 docker 命令，无法执行备份（或用 MYSQL_CONTAINER 指向可达容器）")


def _docker_mysql(args: list[str], *, stdin_bytes: bytes | None = None) -> bytes:
    _, user, password, database = _db_settings()
    command = [
        "docker",
        "exec",
        "-i",
        "-e",
        f"MYSQL_PWD={password}",
        CONTAINER,
        *args,
        f"-u{user}",
        database,
    ]
    result = subprocess.run(
        command, input=stdin_bytes, capture_output=True, check=False
    )
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", "replace").strip()
        raise SystemExit(f"docker exec 失败（{args[0]}）：{stderr[:400]}")
    return result.stdout


def _manifest() -> dict:
    """记录各表行数，便于恢复后核对数据量级。"""
    sys.path.insert(0, str(REPO_ROOT / "backend"))
    from sqlalchemy import inspect, text

    from mindcare.infrastructure.db.session import engine

    payload: dict[str, int] = {}
    with engine.connect() as conn:
        for table in inspect(conn).get_table_names():
            count = conn.execute(text(f"SELECT COUNT(*) FROM `{table}`")).scalar_one()
            payload[table] = int(count)
    return {"generated_at": datetime.now(UTC).isoformat(timespec="seconds"), "tables": payload}


def cmd_backup(_: argparse.Namespace) -> int:
    _require_docker()
    _, _, _, database = _db_settings()
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    sql_path = BACKUP_DIR / f"{database}-{stamp}.sql.gz"
    manifest_path = BACKUP_DIR / f"{database}-{stamp}.manifest.json"

    dump = _docker_mysql(["mysqldump", "--single-transaction", "--routines", "--events", "--default-character-set=utf8mb4"])
    with gzip.open(sql_path, "wb") as handle:
        handle.write(dump)

    manifest = _manifest()
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    size_mb = sql_path.stat().st_size / 1024 / 1024
    print(f"[backup] ok file={sql_path.relative_to(REPO_ROOT)} size={size_mb:.2f}MB tables={len(manifest['tables'])}")
    return 0


def _restore_file(path: Path) -> None:
    with gzip.open(path, "rb") as handle:
        payload = handle.read()
    _docker_mysql(["mysql", "--default-character-set=utf8mb4"], stdin_bytes=payload)


def cmd_restore(args: argparse.Namespace) -> int:
    _require_docker()
    path = Path(args.file)
    if not path.is_absolute():
        path = REPO_ROOT / path
    if not path.exists():
        raise SystemExit(f"备份文件不存在：{path}")
    _restore_file(path)
    print(f"[restore] ok file={path.relative_to(REPO_ROOT)}")
    return 0


def cmd_drill(_: argparse.Namespace) -> int:
    """备份恢复演练：用哨兵表证明「备份文件能真正恢复出数据」。"""
    _require_docker()
    sys.path.insert(0, str(REPO_ROOT / "backend"))
    from sqlalchemy import text

    from mindcare.infrastructure.db.session import engine

    _, _, _, database = _db_settings()
    sentinel = f"drill-{datetime.now().strftime('%Y%m%d%H%M%S')}"

    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE IF NOT EXISTS backup_drill (id INT PRIMARY KEY, note VARCHAR(64))"))
        conn.execute(text("DELETE FROM backup_drill"))
        conn.execute(text("INSERT INTO backup_drill (id, note) VALUES (1, :note)"), {"note": sentinel})

    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    path = BACKUP_DIR / f"{database}-drill.sql.gz"
    dump = _docker_mysql(
        ["mysqldump", "--single-transaction", "--default-character-set=utf8mb4"]
    )
    with gzip.open(path, "wb") as handle:
        handle.write(dump)
    print(f"[drill] 1/4 备份完成（{len(dump) / 1024:.1f}KB）")

    with engine.begin() as conn:
        conn.execute(text("DROP TABLE backup_drill"))
    print("[drill] 2/4 已删除哨兵表（模拟数据丢失）")

    _restore_file(path)
    print("[drill] 3/4 已从备份恢复")

    with engine.connect() as conn:
        row = conn.execute(text("SELECT note FROM backup_drill WHERE id = 1")).first()
    recovered = row[0] if row else None
    ok = recovered == sentinel

    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS backup_drill"))
    print(f"[drill] 4/4 校验哨兵行：{'PASS' if ok else 'FAIL'}（期望 {sentinel}，实得 {recovered}）")
    return 0 if ok else 1


def cmd_list(_: argparse.Namespace) -> int:
    if not BACKUP_DIR.exists():
        print("[list] 暂无备份目录")
        return 0
    files = sorted(BACKUP_DIR.glob("*.sql.gz"))
    if not files:
        print("[list] 暂无备份文件")
        return 0
    for path in files:
        size_mb = path.stat().st_size / 1024 / 1024
        print(f"{path.relative_to(REPO_ROOT)}  {size_mb:.2f}MB")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="MindCare 数据库备份 / 恢复 / 演练")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("backup", help="导出一份全量备份").set_defaults(func=cmd_backup)
    restore = sub.add_parser("restore", help="从备份文件恢复")
    restore.add_argument("--file", required=True, help="备份文件路径（相对仓库根或绝对路径）")
    restore.set_defaults(func=cmd_restore)
    sub.add_parser("drill", help="备份恢复演练（哨兵表校验）").set_defaults(func=cmd_drill)
    sub.add_parser("list", help="列出已有备份").set_defaults(func=cmd_list)

    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())

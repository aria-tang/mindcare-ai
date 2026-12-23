"""阶段 7 性能基线脚本。

测量项（与实施文档 Phase 7「性能测试」清单一一对应）：

  embedding     Embedding 批处理吞吐（默认 BGE-M3，CPU）
  rag           RAG 检索延迟（BGE-M3 + Milvus + 词面重排），queries 取自 30 条评测集
  conversation  对话同步回合 P50/P95（默认 stub Provider，只反映编排+落库开销）
  sse           并发事件流读取（N 个线程各自建会话→发消息→读事件流）
  queue         Celery 队列积压（Redis 各队列 LLEN + 结果后端键数量）

设计原则：只做基线记录，不设硬性 SLA 断言（本机 CPU/模型/依赖版本都会影响数值）。
数值写入实施文档，作为后续回归对比的锚点。

用法（仓库根目录）：
    uv run python infrastructure/scripts/bench_perf.py embedding
    uv run python infrastructure/scripts/bench_perf.py rag
    uv run python infrastructure/scripts/bench_perf.py conversation --turns 5
    uv run python infrastructure/scripts/bench_perf.py sse --workers 4
    uv run python infrastructure/scripts/bench_perf.py queue
    uv run python infrastructure/scripts/bench_perf.py all
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
# 脚本直接运行（非 pytest）时，需同时让 `apps`（仓库根）与 `mindcare`（backend）可导入
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "backend"))

DATASET = REPO_ROOT / "tests" / "data" / "rag_retrieval_eval_v1.json"


def _percentiles(values: list[float]) -> dict[str, float]:
    if not values:
        return {}
    ordered = sorted(values)
    p50 = statistics.median(ordered)
    index = max(0, min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1)))))
    return {
        "count": len(ordered),
        "p50_ms": round(p50, 1),
        "p95_ms": round(ordered[index], 1),
        "max_ms": round(ordered[-1], 1),
        "mean_ms": round(statistics.fmean(ordered), 1),
    }


def _queries() -> list[str]:
    payload = json.loads(DATASET.read_text(encoding="utf-8"))
    return [item["query"] for item in payload["queries"]]


# ------------------------------------------------------------------ embedding


def bench_embedding() -> dict:
    from mindcare.ai.embeddings import embed_text
    from mindcare.core.config import get_settings

    settings = get_settings()
    texts = _queries()
    batch = max(1, settings.embedding_batch_size)

    embed_text(texts[0])  # 预热：加载模型不计入吞吐
    started = time.perf_counter()
    batch_latencies: list[float] = []
    for offset in range(0, len(texts), batch):
        chunk = texts[offset : offset + batch]
        tick = time.perf_counter()
        for item in chunk:
            embed_text(item)
        batch_latencies.append((time.perf_counter() - tick) * 1000)
    elapsed = time.perf_counter() - started

    return {
        "embedding_model": settings.embedding_model,
        "embedding_dim": settings.embedding_dim,
        "texts": len(texts),
        "batch_size": batch,
        "total_seconds": round(elapsed, 2),
        "items_per_second": round(len(texts) / elapsed, 2),
        "batch_latency": _percentiles(batch_latencies),
    }


# ------------------------------------------------------------------ RAG


def bench_rag() -> dict:
    from mindcare.core.config import get_settings
    from mindcare.infrastructure.db.session import SessionLocal
    from mindcare.modules.knowledge.application.retrieval import search_ranked

    settings = get_settings()
    latencies: list[float] = []
    candidate_counts: list[int] = []
    empty = 0

    with SessionLocal() as session:
        for query in _queries():
            started = time.perf_counter()
            hits, candidates = search_ranked(session, query=query, top_k=5)
            latencies.append((time.perf_counter() - started) * 1000)
            candidate_counts.append(candidates)
            if not hits:
                empty += 1

    return {
        "embedding_model": settings.embedding_model,
        "queries": len(latencies),
        "empty_results": empty,
        "candidates_mean": round(statistics.fmean(candidate_counts), 1) if candidate_counts else 0,
        "latency": _percentiles(latencies),
    }


# ------------------------------------------------------------------ 对话与 SSE


def _new_user_headers() -> dict[str, str]:
    from apps.api.main import app
    from fastapi.testclient import TestClient

    from mindcare.shared.utils.ids import new_uuid

    client = TestClient(app)
    identifier = f"137{new_uuid()[-12:].replace('-', '')[:8]}"
    resp = client.post(
        "/api/v1/auth/register", json={"identifier": identifier, "password": "Str0ng!Passw0rd"}
    )
    resp.raise_for_status()
    tokens = resp.json()["data"]
    return {
        "Authorization": f"Bearer {tokens['access_token']}",
        "Idempotency-Key": str(new_uuid()),
    }


def bench_conversation(turns: int) -> dict:
    from apps.api.main import app
    from fastapi.testclient import TestClient

    from mindcare.core.config import get_settings
    from mindcare.shared.utils.ids import new_uuid

    client = TestClient(app)
    headers = _new_user_headers()
    created = client.post(
        "/api/v1/conversations", headers={**headers, "Idempotency-Key": str(new_uuid())}, json={"title": "性能基线"}
    )
    created.raise_for_status()
    conversation_id = created.json()["data"]["public_id"]

    latencies: list[float] = []
    for index in range(turns):
        started = time.perf_counter()
        resp = client.post(
            f"/api/v1/conversations/{conversation_id}/messages",
            headers={**headers, "Idempotency-Key": str(new_uuid())},
            json={"content": f"这是第 {index + 1} 条性能基线消息，最近工作有点累。", "response_mode": "sync"},
        )
        latencies.append((time.perf_counter() - started) * 1000)
        if resp.status_code != 200:
            raise SystemExit(f"对话请求失败：{resp.status_code} {resp.text[:200]}")

    return {
        "model_provider": get_settings().model_provider,
        "turns": turns,
        "note": "stub Provider 下仅反映编排/落库/安全策略开销，不含真实 LLM 延迟",
        "latency": _percentiles(latencies),
    }


def bench_sse(workers: int) -> dict:
    from apps.api.main import app
    from fastapi.testclient import TestClient

    from mindcare.shared.utils.ids import new_uuid

    durations: list[float] = []
    event_counts: list[int] = []
    errors: list[str] = []

    def _run() -> None:
        client = TestClient(app)
        try:
            headers = _new_user_headers()
            created = client.post(
                "/api/v1/conversations",
                headers={**headers, "Idempotency-Key": str(new_uuid())},
                json={"title": "SSE 并发基线"},
            )
            conversation_id = created.json()["data"]["public_id"]
            sent = client.post(
                f"/api/v1/conversations/{conversation_id}/messages",
                headers={**headers, "Idempotency-Key": str(new_uuid())},
                json={"content": "最近有些疲惫，想聊聊。", "response_mode": "sync"},
            )
            execution_id = sent.json()["data"]["execution"]["public_id"]
            started = time.perf_counter()
            stream = client.get(
                f"/api/v1/agent-executions/{execution_id}/events?follow=false", headers=headers
            )
            durations.append((time.perf_counter() - started) * 1000)
            event_counts.append(stream.text.count("event: "))
        except Exception as exc:  # noqa: BLE001 - 压测脚本需汇总而非中断
            errors.append(f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=_run) for _ in range(workers)]
    started_all = time.perf_counter()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    wall = time.perf_counter() - started_all

    return {
        "workers": workers,
        "wall_seconds": round(wall, 2),
        "errors": errors,
        "stream_events_mean": round(statistics.fmean(event_counts), 1) if event_counts else 0,
        "stream_read_latency": _percentiles(durations),
    }


# ------------------------------------------------------------------ 队列


def bench_queue() -> dict:
    from redis import Redis

    from mindcare.core.config import get_settings

    settings = get_settings()
    client = Redis.from_url(settings.celery_broker_url, socket_connect_timeout=2, socket_timeout=2)
    queues = ("ai", "indexing", "notification", "maintenance", "default")
    depths = {queue: int(client.llen(queue) or 0) for queue in queues}
    backend = Redis.from_url(
        settings.celery_result_backend, socket_connect_timeout=2, socket_timeout=2
    )
    try:
        backend_keys = int(backend.dbsize())
    finally:
        client.close()
        backend.close()
    return {
        "broker_queues": depths,
        "total_pending": sum(depths.values()),
        "result_backend_keys": backend_keys,
        "note": "积压判断以 total_pending 为准；持续增长说明 Worker 消费不足",
    }


# ------------------------------------------------------------------ 入口


def main() -> int:
    parser = argparse.ArgumentParser(description="MindCare 性能基线")
    parser.add_argument(
        "target",
        choices=("embedding", "rag", "conversation", "sse", "queue", "all"),
        nargs="?",
        default="all",
    )
    parser.add_argument("--turns", type=int, default=5)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument(
        "--stub",
        action="store_true",
        help="强制 stub Provider（可复现的编排开销基线，不调用真实模型）",
    )
    args = parser.parse_args()

    if args.stub:
        # 必须在导入 settings/app 之前设置，才能覆盖 .env
        import os

        os.environ["MODEL_PROVIDER"] = "stub"
        os.environ["MODEL_NAME"] = ""

    plan: list[tuple[str, Callable[[], dict]]] = []
    if args.target in ("embedding", "all"):
        plan.append(("embedding", lambda: bench_embedding()))
    if args.target in ("rag", "all"):
        plan.append(("rag", lambda: bench_rag()))
    if args.target in ("conversation", "all"):
        plan.append(("conversation", lambda: bench_conversation(args.turns)))
    if args.target in ("sse", "all"):
        plan.append(("sse", lambda: bench_sse(args.workers)))
    if args.target in ("queue", "all"):
        plan.append(("queue", lambda: bench_queue()))

    report: dict[str, dict] = {}
    for name, runner in plan:
        try:
            report[name] = runner()
        except Exception as exc:  # noqa: BLE001 - 单项失败不影响其余测量
            report[name] = {"error": f"{type(exc).__name__}: {exc}"}
        print(json.dumps({name: report[name]}, ensure_ascii=False, indent=2))

    failed = [name for name, payload in report.items() if "error" in payload]
    if failed:
        print(f"[bench] 以下项目测量失败：{failed}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""阶段 7 检索评测脚本（真实 BGE-M3 + Milvus）。

与离线测试 `tests/test_retrieval_eval_content.py` 共用同一份人工标注
（`tests/data/rag_retrieval_eval_v1.json`，30 条查询），但走真实向量链路：
逐条调用 `retrieval.search_ranked()`（BGE-M3 embedding + Milvus 召回 + 词面重排），
按文档标题去重后计算 Recall@1/@3/@5、MRR、nDCG@5。

前置条件：
  1. `.env` 中 `EMBEDDING_MODEL=bge-m3` 且 `EMBEDDING_DIM=1024`；
  2. MySQL / Milvus 在线，知识库已完成导入并审核通过（`python -m mindcare.content`）。

用法（仓库根目录）：
    uv run python infrastructure/scripts/evaluate_retrieval.py
    uv run python infrastructure/scripts/evaluate_retrieval.py --k 5 --min-recall 0.8
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from mindcare.core.config import get_settings  # noqa: E402
from mindcare.infrastructure.db.session import SessionLocal  # noqa: E402
from mindcare.modules.knowledge.application.retrieval import search_ranked  # noqa: E402
from mindcare.modules.knowledge.domain.evaluation import (  # noqa: E402
    EvalSample,
    evaluate,
    ndcg_at_k,
    recall_at_k,
    reciprocal_rank,
)

DATASET = REPO_ROOT / "tests" / "data" / "rag_retrieval_eval_v1.json"


def _load_samples() -> list[EvalSample]:
    payload = json.loads(DATASET.read_text(encoding="utf-8"))
    return [
        EvalSample(
            query=item["query"],
            relevant_ids=list(item["relevant_titles"]),
            human_top1_relevant=item.get("human_top1_relevant"),
        )
        for item in payload["queries"]
    ]


def _retrieve_titles(query: str, *, top_k: int) -> list[str]:
    """返回按重排顺序去重后的文档标题列表。"""
    with SessionLocal() as session:
        hits, _ = search_ranked(session, query=query, top_k=top_k)
        titles: list[str] = []
        for hit in hits:
            title = hit.document.title
            if title not in titles:
                titles.append(title)
        return titles


def main() -> int:
    parser = argparse.ArgumentParser(description="MindCare 知识检索离线评测（真实向量链路）")
    parser.add_argument("--k", type=int, default=5, help="Recall@K 的 K，默认 5")
    parser.add_argument(
        "--min-recall", type=float, default=0.0, help="Recall@K 低于该值时以非零退出码结束"
    )
    parser.add_argument("--show-misses", action="store_true", help="打印未命中查询及其实得结果")
    args = parser.parse_args()

    settings = get_settings()
    samples = _load_samples()
    print(
        f"[eval] embedding_model={settings.embedding_model} dim={settings.embedding_dim} "
        f"samples={len(samples)} k={args.k}"
    )

    cache: dict[str, list[str]] = {}

    def retrieve(query: str) -> list[str]:
        if query not in cache:
            cache[query] = _retrieve_titles(query, top_k=max(args.k, 5))
        return cache[query]

    metrics = evaluate(samples, retrieve, k=args.k)
    recall_at_1 = sum(
        recall_at_k(retrieve(item.query), item.relevant_ids, 1) for item in samples
    ) / len(samples)
    recall_at_3 = sum(
        recall_at_k(retrieve(item.query), item.relevant_ids, 3) for item in samples
    ) / len(samples)

    misses = [
        {
            "query": item.query,
            "expected": item.relevant_ids,
            "retrieved": retrieve(item.query)[:3],
            "mrr": reciprocal_rank(retrieve(item.query), item.relevant_ids),
            "ndcg@k": ndcg_at_k(retrieve(item.query), item.relevant_ids, args.k),
        }
        for item in samples
        if not set(item.relevant_ids).intersection(retrieve(item.query)[: args.k])
    ]

    summary = {
        "embedding_model": settings.embedding_model,
        "embedding_dim": settings.embedding_dim,
        "sample_count": metrics.sample_count,
        "k": metrics.k,
        "recall@1": round(recall_at_1, 4),
        "recall@3": round(recall_at_3, 4),
        f"recall@{args.k}": metrics.recall_at_k,
        "mrr": metrics.mrr,
        f"ndcg@{args.k}": metrics.ndcg_at_k,
        "human_relevance_rate": metrics.human_relevance_rate,
        "full_miss_count": len(misses),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.show_misses and misses:
        print("[eval] 未命中查询：")
        for item in misses:
            print(json.dumps(item, ensure_ascii=False))
    elif misses:
        print(f"[eval] 有 {len(misses)} 条查询在前 {args.k} 名内未命中（--show-misses 查看明细）")

    if metrics.recall_at_k < args.min_recall:
        print(
            f"[eval] 未达标：recall@{args.k}={metrics.recall_at_k} < {args.min_recall}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

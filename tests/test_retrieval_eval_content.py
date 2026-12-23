"""阶段 7：真实内容语料上的检索评测（30 条人工标注查询）。

语料来自 Phase 6 知识内容包（6 主题 / 30 篇），查询与相关文章标注见
`tests/data/rag_retrieval_eval_v1.json`。

本文件只跑离线链路（local-hash embedding + 词面重排），用于在无外部依赖时
守住质量底线；真实 BGE-M3 + Milvus 的复测由
`infrastructure/scripts/evaluate_retrieval.py` 执行，两者使用同一份标注。
"""

from __future__ import annotations

import json
from pathlib import Path

from mindcare.ai.embeddings import cosine, embed_text
from mindcare.content.pack import load_knowledge_pack
from mindcare.modules.knowledge.domain.chunking import ParsedPage, chunk_pages
from mindcare.modules.knowledge.domain.evaluation import (
    EvalSample,
    evaluate,
    ndcg_at_k,
    recall_at_k,
    reciprocal_rank,
)
from mindcare.modules.knowledge.domain.ranking import rank_candidates

DATASET = Path(__file__).parent / "data" / "rag_retrieval_eval_v1.json"
EXPECTED_TOPICS = {
    "情绪认知",
    "压力管理",
    "焦虑与担忧",
    "自我认知",
    "人际关系",
    "睡眠与生活习惯",
}


def _load_dataset() -> dict:
    return json.loads(DATASET.read_text(encoding="utf-8"))


def _corpus() -> list[tuple[str, str]]:
    """从内容包还原 30 篇语料（标题 + 正文），避免评测集自带正文副本。"""
    pack = load_knowledge_pack()
    documents: list[tuple[str, str]] = []
    for topic in pack["topics"]:
        for article in topic["articles"]:
            documents.append((article["title"], f"# {article['title']}\n\n{article['body']}"))
    return documents


def _samples(dataset: dict) -> list[EvalSample]:
    return [
        EvalSample(
            query=item["query"],
            relevant_ids=list(item["relevant_titles"]),
            human_top1_relevant=item.get("human_top1_relevant"),
        )
        for item in dataset["queries"]
    ]


def _offline_retriever(documents: list[tuple[str, str]]):
    entries: list[tuple[str, str, str, list[float]]] = []
    for title, content in documents:
        for draft in chunk_pages([ParsedPage(number=1, text=content)], chunk_size=120, overlap=20):
            entries.append((draft.content, title, draft.content, embed_text(draft.content)))

    def retrieve(query: str) -> list[str]:
        query_vector = embed_text(query)
        ranked = rank_candidates(
            query,
            [
                (f"{title}#{index}", cosine(query_vector, vector), content)
                for index, (_, title, content, vector) in enumerate(entries)
            ],
        )
        titles: list[str] = []
        for item in ranked:
            title = item.chunk_public_id.rsplit("#", 1)[0]
            if title not in titles:
                titles.append(title)
        return titles

    return retrieve


# ------------------------------------------------------------------ 评测集质量


def test_dataset_covers_all_six_topics_and_thirty_documents() -> None:
    dataset = _load_dataset()
    queries = dataset["queries"]
    assert len(queries) == 30, f"评测集应为 30 条，实际 {len(queries)}"
    assert len({item["id"] for item in queries}) == 30, "查询 id 必须唯一"
    assert {item["topic"] for item in queries} == EXPECTED_TOPICS
    assert dataset["k"] >= 3
    assert all(item["query"].strip() for item in queries)
    assert all(item["relevant_titles"] for item in queries)


def test_annotations_point_to_real_pack_titles() -> None:
    titles = {title for title, _ in _corpus()}
    assert len(titles) == 30, f"内容包应为 30 篇，实际 {len(titles)}"
    unknown = {
        relevant
        for item in _load_dataset()["queries"]
        for relevant in item["relevant_titles"]
        if relevant not in titles
    }
    assert not unknown, f"标注了内容包中不存在的文章：{sorted(unknown)}"


def test_every_document_is_reachable_by_some_query() -> None:
    covered = {
        relevant
        for item in _load_dataset()["queries"]
        for relevant in item["relevant_titles"]
    }
    missing = {title for title, _ in _corpus()} - covered
    assert not missing, f"以下文章没有任何查询覆盖：{sorted(missing)}"


# ------------------------------------------------------------------ 离线基线


def test_offline_baseline_on_content_pack() -> None:
    dataset = _load_dataset()
    samples = _samples(dataset)
    retrieve = _offline_retriever(_corpus())

    metrics_k5 = evaluate(samples, retrieve, k=5)
    print(f"\n[离线 local-hash] k=5 {metrics_k5}")

    # 逐条指标便于失败时定位（不参与断言）
    per_query = [
        (
            sample.query,
            recall_at_k(retrieve(sample.query), sample.relevant_ids, 5),
            reciprocal_rank(retrieve(sample.query), sample.relevant_ids),
            ndcg_at_k(retrieve(sample.query), sample.relevant_ids, 5),
        )
        for sample in samples
    ]
    misses = [item for item in per_query if item[1] == 0.0]
    print(f"[离线 local-hash] full-miss queries={len(misses)}: {[m[0] for m in misses]}")

    # 离线哈希向量只作回归护栏（实测 Recall@5=0.53 / MRR=0.44 / nDCG@5=0.42），
    # 真实效果以 BGE-M3 + Milvus 的在线评测为准；阈值取实测值下浮，防止明显倒退
    assert metrics_k5.sample_count == 30
    assert metrics_k5.recall_at_k >= 0.50, metrics_k5
    assert metrics_k5.mrr >= 0.40, metrics_k5
    assert metrics_k5.ndcg_at_k >= 0.38, metrics_k5
    assert metrics_k5.human_relevance_rate is not None

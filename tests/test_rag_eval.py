"""阶段 7 单元测试：分块、确定性 embedding、重排/质量门限、评估指标与评估集。

不依赖 MySQL/MinIO/Milvus，可在离线环境运行；在线链路见 test_knowledge.py。
"""

from __future__ import annotations

from pathlib import Path

from mindcare.ai.embeddings import cosine, embed_text
from mindcare.modules.knowledge.application.evaluation import load_dataset
from mindcare.modules.knowledge.domain.chunking import ParsedPage, chunk_pages
from mindcare.modules.knowledge.domain.enums import RetrievalQuality, allows_citation
from mindcare.modules.knowledge.domain.evaluation import (
    EvalSample,
    evaluate,
    ndcg_at_k,
    recall_at_k,
    reciprocal_rank,
)
from mindcare.modules.knowledge.domain.ranking import decide_quality, rank_candidates

EVAL_SET = Path(__file__).parent / "data" / "rag_eval_set.json"


# ------------------------------------------------------------------ 分块


def test_chunk_pages_preserves_pages_and_sections() -> None:
    pages = [
        ParsedPage(number=1, text="# 睡眠指南\n\n" + "睡前减少屏幕光照。" * 12),
        ParsedPage(number=2, text="## 咖啡因\n\n" + "下午避免咖啡因。" * 20),
    ]
    drafts = chunk_pages(pages, chunk_size=60, overlap=10)
    assert len(drafts) >= 3
    assert [draft.chunk_index for draft in drafts] == list(range(len(drafts)))
    assert all(draft.content.strip() for draft in drafts)
    assert {draft.page_from for draft in drafts} == {1, 2}
    assert {draft.page_to for draft in drafts} == {1, 2}
    assert any(draft.section_path == "咖啡因" for draft in drafts)
    assert all(len(draft.content) <= 120 for draft in drafts)


def test_chunk_pages_rejects_invalid_size() -> None:
    try:
        chunk_pages([ParsedPage(number=1, text="内容")], chunk_size=0)
    except ValueError as exc:
        assert "chunk_size" in str(exc)
    else:  # pragma: no cover - 明确失败路径
        raise AssertionError("chunk_size=0 必须报错")


# ------------------------------------------------------------------ Embedding


def test_embedding_is_deterministic_and_normalized() -> None:
    first = embed_text("睡前喝咖啡会影响入睡")
    second = embed_text("睡前喝咖啡会影响入睡")
    assert first == second
    assert abs(sum(value * value for value in first) - 1.0) < 1e-9
    assert embed_text("") == [0.0] * len(first)


def test_embedding_prefers_related_text() -> None:
    query = embed_text("焦虑时如何做呼吸练习")
    related = embed_text("紧张时用腹式呼吸放松，吸气四秒呼气六秒")
    unrelated = embed_text("今天股市行情上涨，投资者情绪乐观")
    assert cosine(query, related) > cosine(query, unrelated)


# ------------------------------------------------------------------ 重排与门限


def test_rank_candidates_prefers_lexical_match() -> None:
    ranked = rank_candidates(
        "睡前咖啡因影响入睡",
        [
            ("unrelated", 0.80, "股票市场行情与投资组合"),
            ("matched", 0.70, "睡前避免咖啡因，有助于稳定入睡时间"),
        ],
    )
    assert ranked[0].chunk_public_id == "matched"
    decision = decide_quality(ranked, min_relevance=0.25, high_relevance=0.65)
    assert decision.quality in (RetrievalQuality.OK, RetrievalQuality.HIGH)
    assert allows_citation(decision.quality)


def test_low_quality_never_allows_citation() -> None:
    ranked = rank_candidates("睡眠", [("weak", 0.05, "完全无关的园艺技巧")])
    decision = decide_quality(ranked, min_relevance=0.25, high_relevance=0.65)
    assert decision.quality == RetrievalQuality.LOW
    assert decision.reason == "weak_lexical_match"
    assert not allows_citation(decision.quality)

    empty = decide_quality([], min_relevance=0.25, high_relevance=0.65)
    assert empty.quality == RetrievalQuality.NONE
    assert not allows_citation(empty.quality)


# ------------------------------------------------------------------ 指标


def test_metrics_formulas() -> None:
    retrieved = ["a", "b", "c"]
    relevant = ["a", "c"]
    assert recall_at_k(retrieved, relevant, 1) == 0.5
    assert recall_at_k(retrieved, relevant, 2) == 0.5
    assert reciprocal_rank(retrieved, relevant) == 1.0
    assert reciprocal_rank(["b", "a"], relevant) == 0.5
    assert ndcg_at_k(["a", "c", "b"], relevant, 2) == 1.0
    assert ndcg_at_k(["a", "b", "c"], relevant, 2) < 1.0


def test_evaluate_aggregates_samples() -> None:
    samples = [
        EvalSample(query="q1", relevant_ids=["a"], human_top1_relevant=True),
        EvalSample(query="q2", relevant_ids=["b"], human_top1_relevant=False),
    ]
    ranking = {"q1": ["a", "b"], "q2": ["a", "b"]}
    metrics = evaluate(samples, lambda query: ranking[query], k=1)
    assert metrics.sample_count == 2
    assert metrics.recall_at_k == 0.5
    assert metrics.mrr == 0.75
    assert metrics.human_relevance_rate == 0.5


# ------------------------------------------------------------------ 评估集


def test_eval_set_meets_baseline() -> None:
    dataset = load_dataset(EVAL_SET)
    entries: list[tuple[str, str, str, list[float]]] = []
    for document in dataset.documents:
        drafts = chunk_pages(
            [ParsedPage(number=1, text=document.content)], chunk_size=120, overlap=20
        )
        for draft in drafts:
            entries.append(
                (
                    f"{document.title}#{draft.chunk_index}",
                    document.title,
                    draft.content,
                    embed_text(draft.content),
                )
            )
    title_by_id = {entry[0]: entry[1] for entry in entries}

    def retrieve(query: str) -> list[str]:
        query_vector = embed_text(query)
        ranked = rank_candidates(
            query,
            [(chunk_id, cosine(query_vector, vector), content) for chunk_id, _, content, vector in entries],
        )
        titles: list[str] = []
        for item in ranked:
            title = title_by_id[item.chunk_public_id]
            if title not in titles:
                titles.append(title)
        return titles

    metrics = evaluate(dataset.samples(), retrieve, k=3)
    assert metrics.recall_at_k >= 0.9, metrics
    assert metrics.mrr >= 0.9, metrics
    assert metrics.ndcg_at_k >= 0.9, metrics
    assert metrics.human_relevance_rate is not None

"""阶段 6：Memory 提取质量评估集（精确率 / 召回率 / 误记率 / 漏记率）。

评估口径（对齐总文档 §8.5 / 阶段 6 验收"提取质量、误记率和漏记率有测试报告"）：
  - precision = 正确提取 / 全部提取（1 - 误记率）
  - recall    = 正确提取 / 应提取   （1 - 漏记率）
评估集为脱敏合成样本，不含真实用户数据；规则或阈值变更必须重跑本测试。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from mindcare.modules.memory.application import reranker
from mindcare.modules.memory.application.candidate_merger import MemoryCandidate
from mindcare.modules.memory.domain import policy
from mindcare.modules.memory.domain.enums import MemoryType

PRECISION_FLOOR = 0.85
RECALL_FLOOR = 0.85
RETRIEVAL_ACCURACY_FLOOR = 0.9


@dataclass(frozen=True)
class EvalSample:
    text: str
    expected: tuple[str, ...]


SAMPLES: tuple[EvalSample, ...] = (
    EvalSample("我更喜欢用清单安排一天", ("用户喜欢用清单安排一天",)),
    EvalSample("我习惯睡前听播客", ("用户习惯睡前听播客",)),
    EvalSample("我不喜欢太吵的环境", ("用户不喜欢太吵的环境",)),
    EvalSample("我计划每周跑步三次", ("用户目标：每周跑步三次",)),
    EvalSample("我打算明年学习吉他", ("用户目标：明年学习吉他",)),
    EvalSample("我住在杭州", ("用户居住情况：杭州",)),
    EvalSample("我的妈妈最近搬到上海", ("用户提到：妈妈最近搬到上海",)),
    EvalSample("我今天上班有点累", ()),
    EvalSample("最近睡不好，想找人聊聊", ()),
    EvalSample("帮我把这段话翻译成英文", ()),
    EvalSample("我想去旅行", ()),
)


def _evaluate(samples: tuple[EvalSample, ...]) -> tuple[int, int, int]:
    true_positive = false_positive = false_negative = 0
    for sample in samples:
        predicted = [item.content for item in policy.extract_candidates(sample.text)]
        expected = list(sample.expected)
        matched = [item for item in predicted if item in expected]
        true_positive += len(matched)
        false_positive += len(predicted) - len(matched)
        false_negative += len(expected) - len(matched)
    return true_positive, false_positive, false_negative


def test_memory_extraction_quality_report() -> None:
    true_positive, false_positive, false_negative = _evaluate(SAMPLES)
    predicted_total = true_positive + false_positive
    expected_total = true_positive + false_negative

    precision = true_positive / predicted_total if predicted_total else 0.0
    recall = true_positive / expected_total if expected_total else 0.0

    print(
        "memory-eval "
        f"samples={len(SAMPLES)} tp={true_positive} fp={false_positive} fn={false_negative} "
        f"precision={precision:.2f} recall={recall:.2f} "
        f"false_memory_rate={1 - precision:.2f} miss_rate={1 - recall:.2f}"
    )

    assert precision >= PRECISION_FLOOR
    assert recall >= RECALL_FLOOR


def test_policy_version_is_recorded() -> None:
    assert policy.MEMORY_POLICY_VERSION == "memory-policy-2026.12-v0"


# ---------------------------------------------------------------- 相关性评分评估集
#
# 固定向量分模拟 Milvus 余弦结果，评估「注入/不注入」判定是否符合预期：
# 既覆盖关键词单路（Milvus 降级）与语义单路，也覆盖弱相关不得强行召回。


@dataclass(frozen=True)
class RetrievalSample:
    query: str
    content: str
    vector_score: float
    memory_type: MemoryType
    expected_injected: bool


RETRIEVAL_SAMPLES: tuple[RetrievalSample, ...] = (
    RetrievalSample("每天早上跑步", "用户习惯每天早上七点跑步", 0.0, MemoryType.PREFERENCE, True),
    RetrievalSample("睡前听播客", "用户习惯睡前听播客", 0.0, MemoryType.PREFERENCE, True),
    RetrievalSample("每周跑步三次", "用户目标：每周跑步三次", 0.0, MemoryType.GOAL, True),
    RetrievalSample("最近紧绷，想找放松方法", "用户喜欢晚上散步", 0.95, MemoryType.PREFERENCE, True),
    RetrievalSample("最近紧绷，想找放松方法", "用户目标：明年学习吉他", 0.6, MemoryType.GOAL, False),
    RetrievalSample("想找放松方法", "用户不喜欢太吵的环境", 0.3, MemoryType.PREFERENCE, False),
    RetrievalSample("上班很累", "用户居住情况：杭州", 0.2, MemoryType.CONTEXT, False),
    RetrievalSample("周末和朋友吃饭", "用户提到：妈妈最近搬到上海", 0.55, MemoryType.RELATIONSHIP, False),
    RetrievalSample("今天下雨了", "用户喜欢用清单安排一天", 0.4, MemoryType.PREFERENCE, False),
    RetrievalSample("最近总失眠", "用户不喜欢太吵的环境", 0.65, MemoryType.PREFERENCE, False),
)


def _sample_memory(sample: RetrievalSample) -> SimpleNamespace:
    now = datetime.now(UTC).replace(tzinfo=None)
    return SimpleNamespace(
        content=sample.content,
        memory_type=sample.memory_type,
        created_at=now - timedelta(days=1),
        last_confirmed_at=now - timedelta(days=1),
        updated_at=now - timedelta(days=1),
    )


def _injected(sample: RetrievalSample) -> bool:
    candidate = MemoryCandidate(
        memory=_sample_memory(sample),  # type: ignore[arg-type]
        keyword_score=reranker.lexical_score(sample.query, sample.content),
        vector_score=sample.vector_score,
        matched_by="both",
    )
    return reranker.rank([candidate])[0].injected


def test_memory_retrieval_scoring_report() -> None:
    true_positive = false_positive = false_negative = true_negative = 0
    for sample in RETRIEVAL_SAMPLES:
        injected = _injected(sample)
        if injected and sample.expected_injected:
            true_positive += 1
        elif injected:
            false_positive += 1
        elif sample.expected_injected:
            false_negative += 1
        else:
            true_negative += 1

    injected_total = true_positive + false_positive
    expected_total = true_positive + false_negative
    precision = true_positive / injected_total if injected_total else 0.0
    recall = true_positive / expected_total if expected_total else 0.0
    accuracy = (true_positive + true_negative) / len(RETRIEVAL_SAMPLES)

    print(
        "memory-retrieval-eval "
        f"samples={len(RETRIEVAL_SAMPLES)} tp={true_positive} fp={false_positive} "
        f"fn={false_negative} tn={true_negative} "
        f"precision={precision:.2f} recall={recall:.2f} accuracy={accuracy:.2f}"
    )

    assert precision >= RETRIEVAL_ACCURACY_FLOOR
    assert recall >= RETRIEVAL_ACCURACY_FLOOR
    assert accuracy >= RETRIEVAL_ACCURACY_FLOOR

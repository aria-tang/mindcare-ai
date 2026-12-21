"""阶段 6：Memory 提取质量评估集（精确率 / 召回率 / 误记率 / 漏记率）。

评估口径（对齐总文档 §8.5 / 阶段 6 验收"提取质量、误记率和漏记率有测试报告"）：
  - precision = 正确提取 / 全部提取（1 - 误记率）
  - recall    = 正确提取 / 应提取   （1 - 漏记率）
评估集为脱敏合成样本，不含真实用户数据；规则或阈值变更必须重跑本测试。
"""

from __future__ import annotations

from dataclasses import dataclass

from mindcare.modules.memory.domain import policy

PRECISION_FLOOR = 0.85
RECALL_FLOOR = 0.85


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

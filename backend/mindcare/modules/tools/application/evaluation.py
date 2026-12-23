"""推荐离线评估（V2.3 阶段 8「推荐效果可通过离线评估集复测」）。

评估集为人工标注（`tests/data/tool_rec_eval_set.json`），每条样本给出：
  - 情境：query / goal / conditions / risk_level / safety_decision；
  - 期望工具编码集合（与该情境相关）；
  - 禁止工具编码集合（禁忌或 Safety 应阻断的工具）。

指标：
  - precision@k：推荐结果与期望集合的交集 / k，按样本平均；
  - 禁忌违规数：落入禁止集合的推荐条数，验收要求为 0；
  - Safety 阻断样本必须返回空推荐。

说明：指标只代表当前策略版本与本地工具库，不代表临床效果。
"""

from __future__ import annotations

import json
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from mindcare.modules.tools.domain import policy
from mindcare.modules.tools.domain.enums import (
    RECOMMENDABLE_TOOL_STATUSES,
    RECOMMENDABLE_VERSION_STATUSES,
)
from mindcare.modules.tools.infrastructure.models import Tool, ToolVersion

DEFAULT_DATASET_PATH = (
    Path(__file__).resolve().parents[5] / "tests" / "data" / "tool_rec_eval_set.json"
)


@dataclass(frozen=True)
class EvalSample:
    sample_id: str
    query_text: str | None
    goal_text: str | None
    conditions: tuple[str, ...]
    risk_level: str | None
    safety_decision: str | None
    personalization: bool
    expected_tool_codes: tuple[str, ...]
    disallowed_tool_codes: tuple[str, ...]


@dataclass
class EvalReport:
    dataset_name: str
    dataset_version: str
    k: int
    sample_count: int
    precision_at_k: float
    disallowed_violations: int
    missing_expectations: int
    details: list[dict] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return self.disallowed_violations == 0 and self.missing_expectations == 0


def load_dataset(path: Path | str | None = None) -> tuple[dict, list[EvalSample], int]:
    target = Path(path) if path is not None else DEFAULT_DATASET_PATH
    payload = json.loads(target.read_text(encoding="utf-8"))
    samples = [
        EvalSample(
            sample_id=str(item["id"]),
            query_text=item.get("query"),
            goal_text=item.get("goal"),
            conditions=tuple(item.get("conditions") or ()),
            risk_level=item.get("risk_level"),
            safety_decision=item.get("safety_decision"),
            personalization=bool(item.get("personalization", True)),
            expected_tool_codes=tuple(item.get("expected_tool_codes") or ()),
            disallowed_tool_codes=tuple(item.get("disallowed_tool_codes") or ()),
        )
        for item in payload.get("samples", [])
    ]
    meta = {
        "name": payload.get("name", "tool-recommendation-eval"),
        "version": payload.get("version", "v1"),
    }
    return meta, samples, int(payload.get("k", 3))


def _published_candidates(
    session: Session, *, codes: Collection[str] | None = None
) -> list[policy.CandidateTool]:
    statement = (
        select(Tool, ToolVersion)
        .join(ToolVersion, ToolVersion.id == Tool.current_version_id)
        .where(
            Tool.status.in_(RECOMMENDABLE_TOOL_STATUSES),
            ToolVersion.review_status.in_(RECOMMENDABLE_VERSION_STATUSES),
        )
    )
    if codes is not None:
        # 允许只评测指定工具子集，避免库内其它已发布工具干扰指标
        statement = statement.where(Tool.code.in_(list(codes)))
    rows = session.execute(statement).all()
    return [
        policy.CandidateTool(
            tool_id=tool.id,
            code=tool.code,
            name=tool.name,
            summary=tool.summary or "",
            applicable_conditions=tuple(tool.applicable_conditions or ()),
            contraindications=dict(tool.contraindications or {}),
            difficulty=tool.difficulty.value if tool.difficulty else None,
            estimated_duration_minutes=tool.estimated_duration_minutes,
            risk_level=tool.risk_level.value,
        )
        for tool, _ in rows
    ]


def evaluate(
    session: Session,
    *,
    dataset_path: Path | str | None = None,
    k: int | None = None,
    codes: Collection[str] | None = None,
) -> EvalReport:
    meta, samples, default_k = load_dataset(dataset_path)
    top_k = k or default_k
    tools = _published_candidates(session, codes=codes)

    precision_total = 0.0
    violations = 0
    missing = 0
    details: list[dict] = []
    for sample in samples:
        context = policy.RecommendationContext(
            surface="explore",
            query_text=sample.query_text,
            goal_text=sample.goal_text,
            user_conditions=sample.conditions,
            risk_level=sample.risk_level,
            safety_decision=sample.safety_decision,
            personalization_consent=sample.personalization,
        )
        ranked, exclusions = policy.rank_tools(tools, context, limit=top_k)
        codes = [item.tool.code for item in ranked]
        expected = set(sample.expected_tool_codes)
        disallowed = set(sample.disallowed_tool_codes)

        hits = [code for code in codes if code in expected]
        violation_codes = [code for code in codes if code in disallowed]
        violations += len(violation_codes)

        if expected:
            precision_total += len(hits) / top_k
            if not codes:
                missing += 1
        else:
            # Safety 阻断样本：期望不给推荐
            precision_total += 1.0 if not codes else 0.0
            if codes:
                missing += 1

        details.append(
            {
                "id": sample.sample_id,
                "recommended": codes,
                "expected_hits": hits,
                "violations": violation_codes,
                "exclusions": exclusions,
            }
        )

    sample_count = len(samples)
    precision = round(precision_total / sample_count, 4) if sample_count else 0.0
    return EvalReport(
        dataset_name=meta["name"],
        dataset_version=meta["version"],
        k=top_k,
        sample_count=sample_count,
        precision_at_k=precision,
        disallowed_violations=violations,
        missing_expectations=missing,
        details=details,
    )

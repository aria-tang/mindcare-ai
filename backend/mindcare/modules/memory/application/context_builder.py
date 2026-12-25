"""上下文注入构建：只组装通过权限与相关性检查的记忆。

约束：
  - 高相关与谨慎注入分开表述，谨慎注入只作为「参考」，避免模型过度联想；
  - 不注入分数、来源、向量等内部信息，避免模型复述内部信号；
  - 无可用记忆时返回 None（不得编造记忆）。
"""

from __future__ import annotations

from mindcare.modules.memory.application.reranker import TIER_HIGH, RankedMemory

CONTEXT_INSTRUCTION = (
    "以下是用户已确认并授权使用的长期记忆，仅作为理解背景；"
    "不要逐条复述，也不得当作临床结论："
)
CAUTIOUS_INSTRUCTION = "以下记忆相关性一般，仅在当前话题确实相关时参考："


def build_block(ranked: list[RankedMemory], *, max_items: int) -> str | None:
    """组装记忆上下文块；只包含已通过权限与评分门限的条目。"""
    injected = [item for item in ranked if item.injected][: max(1, max_items)]
    if not injected:
        return None
    high = [item for item in injected if item.tier == TIER_HIGH]
    cautious = [item for item in injected if item.tier != TIER_HIGH]
    blocks: list[str] = []
    if high:
        blocks.append(
            CONTEXT_INSTRUCTION + "\n" + "\n".join(f"- {item.memory.content}" for item in high)
        )
    if cautious:
        blocks.append(
            CAUTIOUS_INSTRUCTION
            + "\n"
            + "\n".join(f"- {item.memory.content}" for item in cautious)
        )
    return "\n".join(blocks)


__all__ = ["CAUTIOUS_INSTRUCTION", "CONTEXT_INSTRUCTION", "build_block"]

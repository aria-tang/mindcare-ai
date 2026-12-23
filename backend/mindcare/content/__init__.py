"""MindCare 内容运营包（阶段 6）：知识文章与自助工具的权威数据源。

数据文件位于 `packs/`，由导入器写入真实的 MinIO / MySQL / Milvus 链路。
本包只负责「读取 + 结构校验」，不做业务写库，便于测试离线校验内容质量。
"""

from mindcare.content.pack import (
    ContentPackError,
    load_knowledge_pack,
    load_tool_pack,
    validate_knowledge_pack,
    validate_tool_pack,
)

__all__ = [
    "ContentPackError",
    "load_knowledge_pack",
    "load_tool_pack",
    "validate_knowledge_pack",
    "validate_tool_pack",
]

"""内容包导入 CLI（阶段 6）。

用法（在仓库根目录执行）：
    python -m mindcare.content                      # 导入知识 + 工具并同步向量索引
    python -m mindcare.content --only knowledge     # 只导入知识
    python -m mindcare.content --dry-run            # 只做内容包结构校验
"""

from __future__ import annotations

import argparse
import json

from mindcare.content.importer import (
    import_knowledge_pack,
    import_tool_pack,
    resolve_admin,
)
from mindcare.content.pack import load_knowledge_pack, load_tool_pack
from mindcare.infrastructure.db.session import SessionLocal


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="导入 MindCare 内容包")
    parser.add_argument("--only", choices=("knowledge", "tools", "all"), default="all")
    parser.add_argument("--admin", default=None, help="执行导入/审核的管理员用户名")
    parser.add_argument("--dry-run", action="store_true", help="仅校验内容包结构")
    parser.add_argument("--no-approve", action="store_true", help="只导入草稿，不自动审核通过")
    parser.add_argument("--no-index", action="store_true", help="跳过向量索引同步")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    knowledge_pack = load_knowledge_pack() if args.only in ("knowledge", "all") else None
    tool_pack = load_tool_pack() if args.only in ("tools", "all") else None
    summary: dict = {}
    if knowledge_pack is not None:
        summary["knowledge_articles"] = sum(len(t["articles"]) for t in knowledge_pack["topics"])
        summary["knowledge_topics"] = len(knowledge_pack["topics"])
    if tool_pack is not None:
        summary["tools"] = len(tool_pack["tools"])
    if args.dry_run:
        print(json.dumps({"validated": summary}, ensure_ascii=False, indent=2))
        return 0

    with SessionLocal() as session:
        admin = resolve_admin(session, args.admin)
        if knowledge_pack is not None:
            summary["knowledge"] = import_knowledge_pack(
                session,
                admin,
                pack=knowledge_pack,
                approve=not args.no_approve,
                sync_index=not args.no_index,
            ).as_dict()
        if tool_pack is not None:
            summary["tools"] = import_tool_pack(
                session, admin, pack=tool_pack, approve=not args.no_approve
            ).as_dict()
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

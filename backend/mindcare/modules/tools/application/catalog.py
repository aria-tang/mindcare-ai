"""工具目录与审核发布应用服务（V2.3 §4.6 / §5.12 / 阶段 8）。

流程：
  分类 -> 工具元数据 -> 版本内容 -> 提交审核 -> 专业审核（通过/驳回）
  -> 发布（切换 current_version）-> 下架（disabled）。

关键约束：
  - 发布前必须有 `review_status=approved` 的版本，未审核版本不得成为发布版本；
  - 发布/下架是唯一影响推荐可见性的开关（推荐只读取 published 且版本已审核）；
  - 审核记录追加写入 `tool_reviews`，不覆盖历史。
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from mindcare.core.logging import get_logger
from mindcare.modules.identity.infrastructure.models import AdminUser
from mindcare.modules.identity.infrastructure.repository import NotFoundError
from mindcare.modules.tools.domain.enums import (
    ToolCategoryStatus,
    ToolDifficulty,
    ToolReviewStatus,
    ToolRiskLevel,
    ToolStatus,
)
from mindcare.modules.tools.infrastructure.models import (
    Tool,
    ToolCategory,
    ToolReview,
    ToolVersion,
)

log = get_logger("tools.catalog")


class ToolInvalidState(ValueError):
    """当前状态不允许该操作（如发布未审核版本）。"""


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# ------------------------------------------------------------------ 分类


def create_category(
    session: Session,
    admin: AdminUser,
    *,
    code: str,
    name: str,
    description: str | None = None,
    sort_order: int = 0,
) -> ToolCategory:
    cleaned_code = code.strip().lower()
    if not cleaned_code:
        raise ToolInvalidState("分类编码不能为空")
    if session.scalar(select(ToolCategory.id).where(ToolCategory.code == cleaned_code)):
        raise ToolInvalidState(f"分类编码已存在：{cleaned_code}")
    cleaned_name = name.strip()
    if not cleaned_name:
        raise ToolInvalidState("分类名称不能为空")
    category = ToolCategory(
        code=cleaned_code[:40],
        name=cleaned_name[:80],
        description=description.strip()[:500] if description else None,
        sort_order=sort_order,
        status=ToolCategoryStatus.ACTIVE,
    )
    session.add(category)
    session.flush()
    log.info("tools.category.created", category=category.code, admin_id=admin.id)
    return category


def list_categories(session: Session, *, published_only: bool = False) -> list[ToolCategory]:
    stmt = select(ToolCategory)
    if published_only:
        stmt = stmt.where(ToolCategory.status == ToolCategoryStatus.ACTIVE)
    stmt = stmt.order_by(ToolCategory.sort_order.asc(), ToolCategory.id.asc())
    return list(session.scalars(stmt).all())


def get_category(session: Session, public_id: str) -> ToolCategory:
    category = session.scalar(
        select(ToolCategory).where(ToolCategory.public_id == public_id)
    )
    if category is None:
        raise NotFoundError("工具分类不存在")
    return category


# ------------------------------------------------------------------ 工具


def _require_tool(session: Session, public_id: str) -> Tool:
    tool = session.scalar(select(Tool).where(Tool.public_id == public_id))
    if tool is None:
        raise NotFoundError("工具不存在")
    return tool


def _require_version(session: Session, tool: Tool, version_public_id: str) -> ToolVersion:
    version = session.scalar(
        select(ToolVersion).where(
            ToolVersion.public_id == version_public_id, ToolVersion.tool_id == tool.id
        )
    )
    if version is None:
        raise NotFoundError("工具版本不存在")
    return version


def create_tool(
    session: Session,
    admin: AdminUser,
    *,
    category_public_id: str,
    code: str,
    name: str,
    summary: str | None = None,
    description: str | None = None,
    goal: str | None = None,
    risk_level: str = "low",
    evidence_level: str | None = None,
    difficulty: str | None = None,
    applicable_conditions: list[str] | None = None,
    contraindications: dict | None = None,
    estimated_duration_minutes: int | None = None,
    tags: list[str] | None = None,
) -> Tool:
    category = get_category(session, category_public_id)
    cleaned_code = code.strip().lower()
    if not cleaned_code:
        raise ToolInvalidState("工具编码不能为空")
    if session.scalar(select(Tool.id).where(Tool.code == cleaned_code)):
        raise ToolInvalidState(f"工具编码已存在：{cleaned_code}")
    cleaned_name = name.strip()
    if not cleaned_name:
        raise ToolInvalidState("工具名称不能为空")
    tool = Tool(
        category_id=category.id,
        code=cleaned_code[:80],
        name=cleaned_name[:160],
        summary=summary.strip()[:500] if summary else None,
        description=description,
        goal=goal.strip()[:300] if goal else None,
        risk_level=ToolRiskLevel(risk_level),
        evidence_level=evidence_level[:30] if evidence_level else None,
        difficulty=ToolDifficulty(difficulty) if difficulty else None,
        applicable_conditions=applicable_conditions,
        contraindications=contraindications,
        estimated_duration_minutes=estimated_duration_minutes,
        tags=tags,
        status=ToolStatus.DRAFT,
        created_by_admin_id=admin.id,
    )
    session.add(tool)
    session.flush()
    log.info("tools.tool.created", tool=tool.code, admin_id=admin.id)
    return tool


def update_tool(
    session: Session,
    admin: AdminUser,
    *,
    tool_public_id: str,
    **fields,
) -> Tool:
    """仅允许更新元数据；内容变更必须新版本并重新审核。"""
    tool = _require_tool(session, tool_public_id)
    editable = {
        "name",
        "summary",
        "description",
        "goal",
        "risk_level",
        "evidence_level",
        "difficulty",
        "applicable_conditions",
        "contraindications",
        "estimated_duration_minutes",
        "tags",
    }
    unknown = set(fields) - editable
    if unknown:
        raise ToolInvalidState(f"不可直接修改字段：{sorted(unknown)}")
    if fields.get("risk_level") is not None:
        fields["risk_level"] = ToolRiskLevel(fields["risk_level"])
    if fields.get("difficulty") is not None:
        fields["difficulty"] = ToolDifficulty(fields["difficulty"])
    for key, value in fields.items():
        if value is not None:
            setattr(tool, key, value)
    session.flush()
    log.info("tools.tool.updated", tool=tool.code, admin_id=admin.id)
    return tool


def create_version(
    session: Session,
    admin: AdminUser,
    *,
    tool_public_id: str,
    version: str,
    content: dict | None = None,
    prompt_template: str | None = None,
    safety_notes: list[str] | None = None,
    evidence_sources: list[str] | None = None,
) -> ToolVersion:
    tool = _require_tool(session, tool_public_id)
    cleaned = version.strip()
    if not cleaned:
        raise ToolInvalidState("版本号不能为空")
    exists = session.scalar(
        select(ToolVersion.id).where(
            ToolVersion.tool_id == tool.id, ToolVersion.version == cleaned
        )
    )
    if exists:
        raise ToolInvalidState(f"版本已存在：{cleaned}")
    row = ToolVersion(
        tool_id=tool.id,
        version=cleaned[:32],
        content=content,
        prompt_template=prompt_template,
        safety_notes=safety_notes,
        evidence_sources=evidence_sources,
        review_status=ToolReviewStatus.DRAFT,
    )
    session.add(row)
    session.flush()
    log.info("tools.version.created", tool=tool.code, version=row.version, admin_id=admin.id)
    return row


def submit_version(session: Session, *, tool_public_id: str, version_public_id: str) -> ToolVersion:
    tool = _require_tool(session, tool_public_id)
    version = _require_version(session, tool, version_public_id)
    if version.review_status not in (ToolReviewStatus.DRAFT, ToolReviewStatus.REJECTED):
        raise ToolInvalidState("只有草稿或已驳回版本可以提交审核")
    version.review_status = ToolReviewStatus.PENDING
    if tool.status == ToolStatus.DRAFT:
        tool.status = ToolStatus.REVIEWING
    session.flush()
    log.info("tools.version.submitted", tool=tool.code, version=version.version)
    return version


def review_version(
    session: Session,
    admin: AdminUser,
    *,
    tool_public_id: str,
    version_public_id: str,
    approved: bool,
    comment: str | None = None,
) -> ToolVersion:
    tool = _require_tool(session, tool_public_id)
    version = _require_version(session, tool, version_public_id)
    if version.review_status != ToolReviewStatus.PENDING:
        raise ToolInvalidState("只有待审核版本可以审核")
    decision = ToolReviewStatus.APPROVED if approved else ToolReviewStatus.REJECTED
    version.review_status = decision
    version.reviewer_id = admin.id
    session.add(
        ToolReview(
            tool_version_id=version.id,
            reviewer_id=admin.id,
            decision=decision,
            comment=comment.strip()[:500] if comment else None,
            reviewed_at=utcnow(),
        )
    )
    session.flush()
    log.info(
        "tools.version.reviewed",
        tool=tool.code,
        version=version.version,
        decision=decision.value,
        reviewer_id=admin.id,
    )
    return version


def publish_tool(session: Session, admin: AdminUser, *, tool_public_id: str) -> Tool:
    """发布工具：当前版本必须已通过审核。"""
    tool = _require_tool(session, tool_public_id)
    if tool.current_version_id is None:
        raise ToolInvalidState("请先选择并发布一个已审核版本")
    version = session.get(ToolVersion, tool.current_version_id)
    if version is None or version.review_status != ToolReviewStatus.APPROVED:
        raise ToolInvalidState("当前版本未通过审核，不能发布")
    tool.status = ToolStatus.PUBLISHED
    if version.published_at is None:
        version.published_at = utcnow()
    session.flush()
    log.info("tools.tool.published", tool=tool.code, version=version.version, admin_id=admin.id)
    return tool


def set_current_version(
    session: Session,
    admin: AdminUser,
    *,
    tool_public_id: str,
    version_public_id: str,
) -> Tool:
    """指定发布版本；版本必须已审核通过。"""
    tool = _require_tool(session, tool_public_id)
    version = _require_version(session, tool, version_public_id)
    if version.review_status != ToolReviewStatus.APPROVED:
        raise ToolInvalidState("只有已通过审核的版本可以设为发布版本")
    tool.current_version_id = version.id
    session.flush()
    log.info("tools.tool.current_version", tool=tool.code, version=version.version, admin_id=admin.id)
    return tool


def disable_tool(session: Session, admin: AdminUser, *, tool_public_id: str) -> Tool:
    """下架工具：立即从用户侧列表与推荐候选中消失。"""
    tool = _require_tool(session, tool_public_id)
    tool.status = ToolStatus.DISABLED
    session.flush()
    log.info("tools.tool.disabled", tool=tool.code, admin_id=admin.id)
    return tool


def list_tools(
    session: Session,
    *,
    status: ToolStatus | None = None,
    category_public_id: str | None = None,
    published_only: bool = False,
    risk_level: str | None = None,
    query: str | None = None,
    limit: int = 50,
) -> list[Tool]:
    stmt = select(Tool)
    if published_only:
        stmt = stmt.where(Tool.status == ToolStatus.PUBLISHED)
    if status is not None:
        stmt = stmt.where(Tool.status == status)
    if category_public_id:
        category = session.scalar(
            select(ToolCategory).where(ToolCategory.public_id == category_public_id)
        )
        if category is None:
            return []
        stmt = stmt.where(Tool.category_id == category.id)
    if risk_level:
        stmt = stmt.where(Tool.risk_level == risk_level)
    if query:
        like = f"%{query.strip()[:80]}%"
        stmt = stmt.where(Tool.name.like(like) | Tool.summary.like(like))
    stmt = stmt.order_by(Tool.id.asc()).limit(max(1, min(limit, 200)))
    return list(session.scalars(stmt).all())


def get_tool_detail(
    session: Session, public_id: str, *, published_only: bool = False
) -> tuple[Tool, ToolCategory, list[ToolVersion]]:
    tool = _require_tool(session, public_id)
    if published_only and tool.status != ToolStatus.PUBLISHED:
        raise NotFoundError("工具不存在或未发布")
    category = session.get(ToolCategory, tool.category_id)
    versions = list(
        session.scalars(
            select(ToolVersion)
            .where(ToolVersion.tool_id == tool.id)
            .order_by(ToolVersion.id.desc())
        ).all()
    )
    if category is None:
        raise NotFoundError("工具分类不存在")
    return tool, category, versions


def current_version(session: Session, tool: Tool) -> ToolVersion | None:
    if tool.current_version_id is None:
        return None
    return session.get(ToolVersion, tool.current_version_id)

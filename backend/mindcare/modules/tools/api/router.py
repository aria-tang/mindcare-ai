"""工具库、推荐与执行记录接口（V2.3 §12.3.5 / §4.6 / 阶段 8）。

边界：
  - 风险等级、禁忌与审核状态以服务端为准，接口不接受前端或 LLM 覆盖；
  - 用户侧只返回已发布工具与已审核发布版本，未发布内容仅管理端可见；
  - 推荐记录返回工具版本、理由码与策略版本，便于解释与复测。
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from mindcare.modules.identity.api.deps import (
    current_user,
    db_session,
    require_permission,
)
from mindcare.modules.identity.domain.rbac import Permission
from mindcare.modules.identity.infrastructure.models import AdminUser, User
from mindcare.modules.identity.infrastructure.repository import (
    ForbiddenError,
    NotFoundError,
)
from mindcare.modules.tools.application import catalog, recommendation, runtime
from mindcare.modules.tools.domain.enums import (
    RecommendationAction,
    RecommendationStatus,
    RecommendationSurface,
    ToolDifficulty,
    ToolExecutionStatus,
    ToolReviewStatus,
    ToolRiskLevel,
    ToolStatus,
)
from mindcare.modules.tools.infrastructure.models import (
    Tool,
    ToolApproval,
    ToolCategory,
    ToolExecution,
    ToolRecommendation,
    ToolVersion,
)

admin_router = APIRouter(prefix="/api/v1/admin/tools", tags=["admin-tools"])
user_router = APIRouter(prefix="/api/v1", tags=["tools"])

admin_read = require_permission(Permission.TOOLS_READ)
admin_write = require_permission(Permission.TOOLS_WRITE)


# ------------------------------------------------------------------ Schemas


class CategoryIn(BaseModel):
    code: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=500)
    sort_order: int = 0


class CategoryOut(BaseModel):
    id: str
    code: str
    name: str
    description: str | None
    sort_order: int
    status: str


class CategoryListOut(BaseModel):
    items: list[CategoryOut]


class ToolIn(BaseModel):
    category_id: str
    code: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=160)
    summary: str | None = Field(default=None, max_length=500)
    description: str | None = None
    goal: str | None = Field(default=None, max_length=300)
    risk_level: ToolRiskLevel = ToolRiskLevel.LOW
    evidence_level: str | None = Field(default=None, max_length=30)
    difficulty: ToolDifficulty | None = None
    applicable_conditions: list[str] | None = None
    contraindications: dict | None = None
    estimated_duration_minutes: int | None = Field(default=None, ge=1, le=180)
    tags: list[str] | None = None


class ToolPatchIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    summary: str | None = Field(default=None, max_length=500)
    description: str | None = None
    goal: str | None = Field(default=None, max_length=300)
    risk_level: ToolRiskLevel | None = None
    evidence_level: str | None = Field(default=None, max_length=30)
    difficulty: ToolDifficulty | None = None
    applicable_conditions: list[str] | None = None
    contraindications: dict | None = None
    estimated_duration_minutes: int | None = Field(default=None, ge=1, le=180)
    tags: list[str] | None = None


class VersionIn(BaseModel):
    version: str = Field(min_length=1, max_length=32)
    content: dict | None = None
    prompt_template: str | None = None
    safety_notes: list[str] | None = None
    evidence_sources: list[str] | None = None


class ReviewIn(BaseModel):
    approved: bool
    comment: str | None = Field(default=None, max_length=500)


class VersionOut(BaseModel):
    id: str
    version: str
    review_status: str
    published_at: str | None
    content: dict | None
    safety_notes: list[str] | None
    evidence_sources: list[str] | None


class ToolOut(BaseModel):
    id: str
    category_id: str
    category_code: str
    code: str
    name: str
    summary: str | None
    description: str | None
    goal: str | None
    risk_level: str
    evidence_level: str | None
    difficulty: str | None
    applicable_conditions: list[str] | None
    contraindications: dict | None
    estimated_duration_minutes: int | None
    tags: list[str] | None
    status: str
    current_version: str | None
    current_version_review_status: str | None


class ToolListOut(BaseModel):
    items: list[ToolOut]


class ToolDetailOut(BaseModel):
    tool: ToolOut
    versions: list[VersionOut]


class RecommendationOut(BaseModel):
    id: str
    tool_id: str
    tool_code: str
    tool_name: str
    tool_version: str
    risk_level: str
    reason_codes: list[str]
    reason_text: str | None
    strategy_version: str
    rank_score: float | None
    status: str
    expires_at: str | None
    created_at: str | None


class RecommendationListOut(BaseModel):
    items: list[RecommendationOut]
    exclusions: list[str]


class FeedbackIn(BaseModel):
    action: RecommendationAction
    reason_code: str | None = Field(default=None, max_length=40)
    free_text: str | None = Field(default=None, max_length=500)


class ExecutionOut(BaseModel):
    id: str
    tool_name: str
    tool_version: str
    risk_level: str
    status: str
    approval_required: bool
    error_code: str | None
    latency_ms: int | None
    created_at: str | None


class ExecutionListOut(BaseModel):
    items: list[ExecutionOut]


class ApprovalOut(BaseModel):
    id: str
    execution_id: str
    status: str
    requested_at: str | None
    expires_at: str | None


class ApprovalListOut(BaseModel):
    items: list[ApprovalOut]


class ApprovalDecisionIn(BaseModel):
    approved: bool
    note: str | None = Field(default=None, max_length=300)


class FeedbackSummaryOut(BaseModel):
    total_feedback: int
    actions: dict[str, int]
    top_rejection_reasons: list[tuple[str, int]]
    acceptance_rate_by_tool: dict[str, float]
    note: str


# ------------------------------------------------------------------ Helpers


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat(timespec="seconds") + "Z"


def _error(exc: Exception) -> HTTPException:
    if isinstance(exc, NotFoundError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "not_found", "message": str(exc)},
        )
    if isinstance(exc, ForbiddenError):
        return HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "forbidden", "message": str(exc)},
        )
    if isinstance(exc, runtime.ToolNotRegistered):
        return HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": exc.code, "message": str(exc)},
        )
    if isinstance(exc, runtime.ToolRiskDenied):
        return HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": exc.code, "message": str(exc)},
        )
    if isinstance(
        exc,
        (
            runtime.ToolInputInvalid,
            runtime.ToolConsentRequired,
            runtime.ToolExecutionError,
        ),
    ):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": getattr(exc, "code", "tool_error"), "message": str(exc)},
        )
    if isinstance(exc, ValueError):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "invalid_tool_state", "message": str(exc)},
        )
    raise exc


def _category_out(category: ToolCategory) -> CategoryOut:
    return CategoryOut(
        id=category.public_id,
        code=category.code,
        name=category.name,
        description=category.description,
        sort_order=category.sort_order,
        status=category.status.value,
    )


def _version_out(version: ToolVersion) -> VersionOut:
    return VersionOut(
        id=version.public_id,
        version=version.version,
        review_status=version.review_status.value,
        published_at=_iso(version.published_at),
        content=version.content,
        safety_notes=version.safety_notes,
        evidence_sources=version.evidence_sources,
    )


def _tool_out(session: Session, tool: Tool) -> ToolOut:
    category = session.get(ToolCategory, tool.category_id)
    version = (
        session.get(ToolVersion, tool.current_version_id)
        if tool.current_version_id is not None
        else None
    )
    return ToolOut(
        id=tool.public_id,
        category_id=category.public_id if category else "",
        category_code=category.code if category else "",
        code=tool.code,
        name=tool.name,
        summary=tool.summary,
        description=tool.description,
        goal=tool.goal,
        risk_level=tool.risk_level.value,
        evidence_level=tool.evidence_level,
        difficulty=tool.difficulty.value if tool.difficulty else None,
        applicable_conditions=tool.applicable_conditions,
        contraindications=tool.contraindications,
        estimated_duration_minutes=tool.estimated_duration_minutes,
        tags=tool.tags,
        status=tool.status.value,
        current_version=version.version if version else None,
        current_version_review_status=version.review_status.value if version else None,
    )


def _recommendation_out(session: Session, row: ToolRecommendation) -> RecommendationOut:
    tool = session.get(Tool, row.tool_id)
    return RecommendationOut(
        id=row.public_id,
        tool_id=tool.public_id if tool else "",
        tool_code=tool.code if tool else "",
        tool_name=tool.name if tool else "",
        tool_version=row.tool_version,
        risk_level=tool.risk_level.value if tool else "low",
        reason_codes=list(row.reason_codes or []),
        reason_text=row.reason_text,
        strategy_version=row.strategy_version,
        rank_score=float(row.rank_score) if row.rank_score is not None else None,
        status=row.status.value,
        expires_at=_iso(row.expires_at),
        created_at=_iso(row.created_at),
    )


def _execution_out(row: ToolExecution) -> ExecutionOut:
    return ExecutionOut(
        id=row.public_id,
        tool_name=row.tool_name,
        tool_version=row.tool_version,
        risk_level=row.risk_level.value,
        status=row.status.value,
        approval_required=row.approval_required,
        error_code=row.error_code,
        latency_ms=row.latency_ms,
        created_at=_iso(row.created_at),
    )


def _approval_out(session: Session, row: ToolApproval) -> ApprovalOut:
    execution = session.get(ToolExecution, row.tool_execution_id)
    return ApprovalOut(
        id=row.public_id,
        execution_id=execution.public_id if execution else "",
        status=row.status.value,
        requested_at=_iso(row.requested_at),
        expires_at=_iso(row.expires_at),
    )


# ------------------------------------------------------------------ 管理端


@admin_router.post(
    "/categories", response_model=CategoryOut, status_code=status.HTTP_201_CREATED
)
def create_category(
    payload: CategoryIn,
    admin: AdminUser = Depends(admin_write),
    session: Session = Depends(db_session),
) -> CategoryOut:
    try:
        category = catalog.create_category(
            session,
            admin,
            code=payload.code,
            name=payload.name,
            description=payload.description,
            sort_order=payload.sort_order,
        )
        session.commit()
        return _category_out(category)
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@admin_router.get("/categories", response_model=CategoryListOut)
def list_categories(
    _: AdminUser = Depends(admin_read), session: Session = Depends(db_session)
) -> CategoryListOut:
    return CategoryListOut(
        items=[_category_out(item) for item in catalog.list_categories(session)]
    )


@admin_router.post("", response_model=ToolOut, status_code=status.HTTP_201_CREATED)
def create_tool(
    payload: ToolIn,
    admin: AdminUser = Depends(admin_write),
    session: Session = Depends(db_session),
) -> ToolOut:
    try:
        tool = catalog.create_tool(
            session,
            admin,
            category_public_id=payload.category_id,
            code=payload.code,
            name=payload.name,
            summary=payload.summary,
            description=payload.description,
            goal=payload.goal,
            risk_level=payload.risk_level.value,
            evidence_level=payload.evidence_level,
            difficulty=payload.difficulty.value if payload.difficulty else None,
            applicable_conditions=payload.applicable_conditions,
            contraindications=payload.contraindications,
            estimated_duration_minutes=payload.estimated_duration_minutes,
            tags=payload.tags,
        )
        session.commit()
        return _tool_out(session, tool)
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@admin_router.get("", response_model=ToolListOut)
def list_tools(
    tool_status: ToolStatus | None = Query(default=None, alias="status"),
    category_id: str | None = Query(default=None),
    risk_level: ToolRiskLevel | None = Query(default=None),
    q: str | None = Query(default=None, max_length=80),
    limit: int = Query(default=50, ge=1, le=200),
    _: AdminUser = Depends(admin_read),
    session: Session = Depends(db_session),
) -> ToolListOut:
    tools = catalog.list_tools(
        session,
        status=tool_status,
        category_public_id=category_id,
        risk_level=risk_level.value if risk_level else None,
        query=q,
        limit=limit,
    )
    return ToolListOut(items=[_tool_out(session, tool) for tool in tools])


@admin_router.get("/analysis/feedback", response_model=FeedbackSummaryOut)
def feedback_analysis(
    _: AdminUser = Depends(admin_read), session: Session = Depends(db_session)
) -> FeedbackSummaryOut:
    return FeedbackSummaryOut(**recommendation.feedback_summary(session))


@admin_router.get("/executions", response_model=ExecutionListOut)
def list_executions(
    execution_status: ToolExecutionStatus | None = Query(default=None, alias="status"),
    tool_name: str | None = Query(default=None, max_length=80),
    limit: int = Query(default=50, ge=1, le=200),
    _: AdminUser = Depends(admin_read),
    session: Session = Depends(db_session),
) -> ExecutionListOut:
    rows = runtime.list_executions(
        session, status=execution_status, tool_name=tool_name, limit=limit
    )
    return ExecutionListOut(items=[_execution_out(row) for row in rows])


@admin_router.get("/approvals", response_model=ApprovalListOut)
def list_approvals(
    _: AdminUser = Depends(admin_read), session: Session = Depends(db_session)
) -> ApprovalListOut:
    rows = runtime.list_pending_approvals(session)
    return ApprovalListOut(items=[_approval_out(session, row) for row in rows])


@admin_router.post("/approvals/{approval_id}/decision", response_model=ApprovalOut)
def decide_approval(
    approval_id: str,
    payload: ApprovalDecisionIn,
    _: AdminUser = Depends(admin_write),
    session: Session = Depends(db_session),
) -> ApprovalOut:
    try:
        approval, _execution = runtime.decide_approval(
            session,
            approval_public_id=approval_id,
            approved=payload.approved,
            decided_by="admin",
            note=payload.note,
        )
        session.commit()
        return _approval_out(session, approval)
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@admin_router.get("/{tool_id}", response_model=ToolDetailOut)
def get_tool(
    tool_id: str,
    _: AdminUser = Depends(admin_read),
    session: Session = Depends(db_session),
) -> ToolDetailOut:
    try:
        tool, _category, versions = catalog.get_tool_detail(session, tool_id)
        return ToolDetailOut(
            tool=_tool_out(session, tool),
            versions=[_version_out(version) for version in versions],
        )
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@admin_router.patch("/{tool_id}", response_model=ToolOut)
def patch_tool(
    tool_id: str,
    payload: ToolPatchIn,
    admin: AdminUser = Depends(admin_write),
    session: Session = Depends(db_session),
) -> ToolOut:
    try:
        fields = payload.model_dump(exclude_unset=True)
        if "risk_level" in fields and fields["risk_level"] is not None:
            fields["risk_level"] = ToolRiskLevel(fields["risk_level"]).value
        if "difficulty" in fields and fields["difficulty"] is not None:
            fields["difficulty"] = ToolDifficulty(fields["difficulty"]).value
        tool = catalog.update_tool(
            session, admin, tool_public_id=tool_id, **fields
        )
        session.commit()
        return _tool_out(session, tool)
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@admin_router.post(
    "/{tool_id}/versions",
    response_model=VersionOut,
    status_code=status.HTTP_201_CREATED,
)
def create_version(
    tool_id: str,
    payload: VersionIn,
    admin: AdminUser = Depends(admin_write),
    session: Session = Depends(db_session),
) -> VersionOut:
    try:
        version = catalog.create_version(
            session,
            admin,
            tool_public_id=tool_id,
            version=payload.version,
            content=payload.content,
            prompt_template=payload.prompt_template,
            safety_notes=payload.safety_notes,
            evidence_sources=payload.evidence_sources,
        )
        session.commit()
        return _version_out(version)
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@admin_router.post("/{tool_id}/versions/{version_id}/submit", response_model=VersionOut)
def submit_version(
    tool_id: str,
    version_id: str,
    _: AdminUser = Depends(admin_write),
    session: Session = Depends(db_session),
) -> VersionOut:
    try:
        version = catalog.submit_version(
            session, tool_public_id=tool_id, version_public_id=version_id
        )
        session.commit()
        return _version_out(version)
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@admin_router.post("/{tool_id}/versions/{version_id}/review", response_model=VersionOut)
def review_version(
    tool_id: str,
    version_id: str,
    payload: ReviewIn,
    admin: AdminUser = Depends(admin_write),
    session: Session = Depends(db_session),
) -> VersionOut:
    try:
        version = catalog.review_version(
            session,
            admin,
            tool_public_id=tool_id,
            version_public_id=version_id,
            approved=payload.approved,
            comment=payload.comment,
        )
        session.commit()
        return _version_out(version)
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@admin_router.post("/{tool_id}/versions/{version_id}/current", response_model=ToolOut)
def set_current_version(
    tool_id: str,
    version_id: str,
    admin: AdminUser = Depends(admin_write),
    session: Session = Depends(db_session),
) -> ToolOut:
    try:
        tool = catalog.set_current_version(
            session, admin, tool_public_id=tool_id, version_public_id=version_id
        )
        session.commit()
        return _tool_out(session, tool)
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@admin_router.post("/{tool_id}/publish", response_model=ToolOut)
def publish_tool(
    tool_id: str,
    admin: AdminUser = Depends(admin_write),
    session: Session = Depends(db_session),
) -> ToolOut:
    try:
        tool = catalog.publish_tool(session, admin, tool_public_id=tool_id)
        session.commit()
        return _tool_out(session, tool)
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@admin_router.post("/{tool_id}/disable", response_model=ToolOut)
def disable_tool(
    tool_id: str,
    admin: AdminUser = Depends(admin_write),
    session: Session = Depends(db_session),
) -> ToolOut:
    try:
        tool = catalog.disable_tool(session, admin, tool_public_id=tool_id)
        session.commit()
        return _tool_out(session, tool)
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


# ------------------------------------------------------------------ 用户端


@user_router.get("/practice-tools/categories", response_model=CategoryListOut)
def list_published_categories(
    _: User = Depends(current_user), session: Session = Depends(db_session)
) -> CategoryListOut:
    return CategoryListOut(
        items=[
            _category_out(item)
            for item in catalog.list_categories(session, published_only=True)
        ]
    )


@user_router.get("/practice-tools", response_model=ToolListOut)
def list_published_tools(
    category: str | None = Query(default=None, max_length=40),
    risk_level: ToolRiskLevel | None = Query(default=None),
    q: str | None = Query(default=None, max_length=80),
    limit: int = Query(default=50, ge=1, le=100),
    _: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> ToolListOut:
    tools = catalog.list_tools(
        session,
        category_public_id=category,
        published_only=True,
        risk_level=risk_level.value if risk_level else None,
        query=q,
        limit=limit,
    )
    return ToolListOut(items=[_tool_out(session, tool) for tool in tools])


@user_router.get("/practice-tools/{tool_id}", response_model=ToolDetailOut)
def get_published_tool(
    tool_id: str,
    _: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> ToolDetailOut:
    try:
        tool, _category, versions = catalog.get_tool_detail(
            session, tool_id, published_only=True
        )
        published = [
            version
            for version in versions
            if version.review_status == ToolReviewStatus.APPROVED
        ]
        return ToolDetailOut(
            tool=_tool_out(session, tool),
            versions=[_version_out(version) for version in published],
        )
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@user_router.get("/recommendations", response_model=RecommendationListOut)
def list_recommendations(
    surface: RecommendationSurface = Query(default=RecommendationSurface.HOME),
    query: str | None = Query(default=None, max_length=300),
    goal: str | None = Query(default=None, max_length=300),
    risk_level: str | None = Query(default=None, max_length=8),
    safety_decision: str | None = Query(default=None, max_length=20),
    limit: int = Query(default=3, ge=1, le=10),
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> RecommendationListOut:
    try:
        outcome = recommendation.recommend(
            session,
            user,
            surface=surface,
            query_text=query,
            goal_text=goal,
            risk_level=risk_level,
            safety_decision=safety_decision,
            limit=limit,
        )
        session.commit()
        return RecommendationListOut(
            items=[_recommendation_out(session, row) for row in outcome.items],
            exclusions=outcome.exclusions,
        )
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@user_router.post(
    "/recommendations/{recommendation_id}/feedback", response_model=RecommendationOut
)
def submit_recommendation_feedback(
    recommendation_id: str,
    payload: FeedbackIn,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> RecommendationOut:
    try:
        row = recommendation.submit_feedback(
            session,
            user,
            recommendation_public_id=recommendation_id,
            action=payload.action,
            reason_code=payload.reason_code,
            free_text=payload.free_text,
        )
        session.commit()
        return _recommendation_out(session, row)
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@user_router.get("/recommendations/history", response_model=RecommendationListOut)
def recommendation_history(
    surface: RecommendationSurface | None = Query(default=None),
    recommendation_status: RecommendationStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=20, ge=1, le=100),
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> RecommendationListOut:
    rows = recommendation.list_recommendations(
        session, user, surface=surface, status=recommendation_status, limit=limit
    )
    return RecommendationListOut(
        items=[_recommendation_out(session, row) for row in rows], exclusions=[]
    )

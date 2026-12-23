"""阶段 8 集成测试：工具目录审核发布、推荐、反馈抑制与工具执行门禁。

覆盖验收点：
  - 未审核/下架工具不进入推荐，推荐只引用已发布工具 + 已审核发布版本；
  - 不适用工具（禁忌：风险等级/人群/未授权范围）按规则排除；
  - Safety 结果（restrict/block/escalate 或 S3+）可阻断推荐；
  - 用户拒绝后抑制期内不再推荐同一工具（不反复施压）；
  - 推荐记录工具版本、理由码与策略版本，可离线评估集复测；
  - 工具白名单、风险分级、审批与越权调用拒绝。

只需要 MySQL；服务不可用时整体跳过。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest
from apps.api.main import app
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text

from mindcare.infrastructure.db.session import SessionLocal, engine
from mindcare.modules.identity.domain.enums import AdminRole, AdminStatus
from mindcare.modules.identity.domain.password import hash_password
from mindcare.modules.identity.infrastructure.models import (
    AdminUser,
    User,
    UserIdentity,
)
from mindcare.modules.tools.application import evaluation, runtime
from mindcare.modules.tools.application import recommendation as recommendation_service
from mindcare.modules.tools.domain import policy
from mindcare.modules.tools.domain.enums import (
    RecommendationStatus,
    ToolApprovalStatus,
    ToolExecutionStatus,
    ToolStatus,
)
from mindcare.modules.tools.infrastructure.models import (
    RecommendationFeedback,
    Tool,
    ToolApproval,
    ToolCategory,
    ToolExecution,
    ToolRecommendation,
    ToolRegistry,
    ToolReview,
    ToolVersion,
)
from mindcare.shared.utils.ids import new_uuid


def _db_ready() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001
        return False


pytestmark = pytest.mark.skipif(
    not _db_ready(), reason="MySQL 未就绪，跳过工具库与推荐集成测试"
)

client = TestClient(app)


def _data(resp) -> dict:
    body = resp.json()
    assert "meta" in body, body
    return body.get("data")


@dataclass
class ToolEnv:
    admin_id: int
    category_id: str
    headers: dict[str, str]
    readonly_headers: dict[str, str]
    tool_ids: dict[str, str] = field(default_factory=dict)
    account_ids: list[str] = field(default_factory=list)

    def create_tool(self, code: str, **overrides) -> str:
        payload = {
            "category_id": self.category_id,
            "code": code,
            "name": overrides.pop("name", code),
            "summary": overrides.pop("summary", f"{code} 练习"),
            "goal": overrides.pop("goal", None),
            "risk_level": overrides.pop("risk_level", "low"),
            "difficulty": overrides.pop("difficulty", "easy"),
            "applicable_conditions": overrides.pop("applicable_conditions", []),
            "contraindications": overrides.pop("contraindications", None),
            "estimated_duration_minutes": overrides.pop(
                "estimated_duration_minutes", 8
            ),
            **overrides,
        }
        resp = client.post("/api/v1/admin/tools", headers=self.headers, json=payload)
        assert resp.status_code == 201, resp.text
        tool_id = _data(resp)["id"]
        self.tool_ids[code] = tool_id
        return tool_id

    def create_version(self, tool_id: str, version: str = "1.0.0") -> str:
        resp = client.post(
            f"/api/v1/admin/tools/{tool_id}/versions",
            headers=self.headers,
            json={
                "version": version,
                "content": {"steps": ["准备", "练习", "收尾"]},
                "safety_notes": ["如有不适可停止"],
                "evidence_sources": ["内部评估集"],
            },
        )
        assert resp.status_code == 201, resp.text
        return _data(resp)["id"]

    def submit(self, tool_id: str, version_id: str) -> dict:
        resp = client.post(
            f"/api/v1/admin/tools/{tool_id}/versions/{version_id}/submit",
            headers=self.headers,
        )
        assert resp.status_code == 200, resp.text
        return _data(resp)

    def review(self, tool_id: str, version_id: str, approved: bool = True) -> dict:
        resp = client.post(
            f"/api/v1/admin/tools/{tool_id}/versions/{version_id}/review",
            headers=self.headers,
            json={"approved": approved, "comment": "专业审核"},
        )
        assert resp.status_code == 200, resp.text
        return _data(resp)

    def publish(self, tool_id: str, version_id: str) -> dict:
        self.submit(tool_id, version_id)
        self.review(tool_id, version_id, approved=True)
        current = client.post(
            f"/api/v1/admin/tools/{tool_id}/versions/{version_id}/current",
            headers=self.headers,
        )
        assert current.status_code == 200, current.text
        resp = client.post(
            f"/api/v1/admin/tools/{tool_id}/publish", headers=self.headers
        )
        assert resp.status_code == 200, resp.text
        return _data(resp)

    def publish_new(self, code: str, **overrides) -> str:
        tool_id = self.create_tool(code, **overrides)
        version_id = self.create_version(tool_id)
        self.publish(tool_id, version_id)
        return tool_id

    def register_user(self) -> tuple[dict[str, str], int]:
        identifier = f"139{new_uuid()[-12:].replace('-', '')[:8]}"
        self.account_ids.append(identifier)
        resp = client.post(
            "/api/v1/auth/register",
            json={"identifier": identifier, "password": "Str0ng!Passw0rd"},
        )
        assert resp.status_code == 201, resp.text
        token = _data(resp)["access_token"]
        with SessionLocal() as session:
            identity = session.scalar(
                select(UserIdentity).where(UserIdentity.identifier == identifier)
            )
            assert identity is not None
            user_id = identity.user_id
        return {"Authorization": f"Bearer {token}"}, user_id


def _grant(user_headers: dict[str, str], consent_type: str) -> None:
    resp = client.post(
        "/api/v1/consents",
        headers=user_headers,
        json={"consent_type": consent_type, "action": "grant"},
    )
    assert resp.status_code == 201, resp.text


@pytest.fixture
def tool_env():
    suffix = new_uuid().replace("-", "")[:10]
    password = "Str0ng!Passw0rd"
    with SessionLocal() as session:
        admin = AdminUser(
            username=f"tool_admin_{suffix}",
            display_name="工具库测试管理员",
            password_hash=hash_password(password),
            role=AdminRole.CONTENT_REVIEWER,
            status=AdminStatus.ACTIVE,
            must_change_password=False,
        )
        readonly = AdminUser(
            username=f"tool_readonly_{suffix}",
            display_name="工具库只读管理员",
            password_hash=hash_password(password),
            role=AdminRole.READONLY,
            status=AdminStatus.ACTIVE,
            must_change_password=False,
        )
        session.add_all([admin, readonly])
        session.commit()
        admin_id = admin.id
        readonly_username = readonly.username

    def _login(username: str) -> dict[str, str]:
        resp = client.post(
            "/api/v1/admin/auth/login",
            json={"username": username, "password": password},
        )
        assert resp.status_code == 200, resp.text
        return {"Authorization": f"Bearer {_data(resp)['access_token']}"}

    headers = _login(f"tool_admin_{suffix}")
    readonly_headers = _login(readonly_username)
    created = client.post(
        "/api/v1/admin/tools/categories",
        headers=headers,
        json={"code": f"cat_{suffix}", "name": f"测试分类 {suffix}", "sort_order": 1},
    )
    assert created.status_code == 201, created.text
    env = ToolEnv(
        admin_id=admin_id,
        category_id=_data(created)["id"],
        headers=headers,
        readonly_headers=readonly_headers,
    )
    yield env

    with SessionLocal() as session:
        user_ids = [
            identity.user_id
            for identity in session.scalars(
                select(UserIdentity).where(
                    UserIdentity.identifier.in_(env.account_ids)
                )
            ).all()
        ]
        if user_ids:
            session.execute(
                delete(RecommendationFeedback).where(
                    RecommendationFeedback.user_id.in_(user_ids)
                )
            )
            session.execute(
                delete(ToolRecommendation).where(
                    ToolRecommendation.user_id.in_(user_ids)
                )
            )
            execution_ids = list(
                session.scalars(
                    select(ToolExecution.id).where(
                        ToolExecution.user_id.in_(user_ids)
                    )
                ).all()
            )
            if execution_ids:
                session.execute(
                    delete(ToolApproval).where(
                        ToolApproval.tool_execution_id.in_(execution_ids)
                    )
                )
                session.execute(
                    delete(ToolExecution).where(ToolExecution.id.in_(execution_ids))
                )
            for user_id in user_ids:
                user = session.get(User, user_id)
                if user is not None:
                    session.delete(user)
        category = session.scalar(
            select(ToolCategory).where(ToolCategory.public_id == env.category_id)
        )
        if category is not None:
            tool_ids = list(
                session.scalars(
                    select(Tool.id).where(Tool.category_id == category.id)
                ).all()
            )
            if tool_ids:
                version_ids = list(
                    session.scalars(
                        select(ToolVersion.id).where(
                            ToolVersion.tool_id.in_(tool_ids)
                        )
                    ).all()
                )
                if version_ids:
                    session.execute(
                        delete(ToolReview).where(
                            ToolReview.tool_version_id.in_(version_ids)
                        )
                    )
                session.execute(delete(Tool).where(Tool.id.in_(tool_ids)))
            session.delete(category)
        seeded = [seed["tool_name"] for seed in runtime._REGISTRY_SEEDS]
        session.execute(
            delete(ToolRegistry).where(ToolRegistry.tool_name.in_(seeded))
        )
        session.execute(delete(AdminUser).where(AdminUser.id == env.admin_id))
        session.commit()


# ------------------------------------------------------------------ 目录审核与发布


def test_catalog_review_publish_and_rbac(tool_env: ToolEnv) -> None:
    env = tool_env

    denied = client.post(
        "/api/v1/admin/tools/categories",
        headers=env.readonly_headers,
        json={"code": "denied", "name": "越权分类"},
    )
    assert denied.status_code == 403, denied.text

    tool_id = env.create_tool(
        "breathing_478",
        name="4-7-8 呼吸放松",
        summary="通过缓慢呼吸练习缓解焦虑紧张与入睡困难",
        applicable_conditions=["焦虑", "失眠"],
        goal="缓解焦虑紧张",
    )
    version_id = env.create_version(tool_id)
    env.submit(tool_id, version_id)

    premature = client.post(
        f"/api/v1/admin/tools/{tool_id}/publish", headers=env.headers
    )
    assert premature.status_code == 422, premature.text

    env.review(tool_id, version_id, approved=True)
    current = client.post(
        f"/api/v1/admin/tools/{tool_id}/versions/{version_id}/current",
        headers=env.headers,
    )
    assert current.status_code == 200, current.text
    published = client.post(
        f"/api/v1/admin/tools/{tool_id}/publish", headers=env.headers
    )
    assert published.status_code == 200, published.text
    assert _data(published)["status"] == ToolStatus.PUBLISHED.value

    user_headers, _ = env.register_user()
    listed = client.get("/api/v1/practice-tools", headers=user_headers)
    assert listed.status_code == 200, listed.text
    codes = [item["code"] for item in _data(listed)["items"]]
    assert "breathing_478" in codes

    detail = client.get(
        f"/api/v1/practice-tools/{_data(published)['id']}", headers=user_headers
    )
    assert detail.status_code == 200, detail.text
    assert [item["review_status"] for item in _data(detail)["versions"]] == ["approved"]

    disabled = client.post(
        f"/api/v1/admin/tools/{tool_id}/disable", headers=env.headers
    )
    assert disabled.status_code == 200, disabled.text
    listed_after = client.get("/api/v1/practice-tools", headers=user_headers)
    assert "breathing_478" not in [
        item["code"] for item in _data(listed_after)["items"]
    ]


# ------------------------------------------------------------------ 推荐过滤


def test_recommendation_excludes_unreviewed_and_contraindicated(
    tool_env: ToolEnv,
) -> None:
    env = tool_env
    env.publish_new(
        "breathing_478",
        name="4-7-8 呼吸放松",
        summary="通过缓慢呼吸练习缓解焦虑紧张与入睡困难",
        applicable_conditions=["焦虑", "失眠"],
    )
    env.publish_new(
        "body_scan",
        name="渐进式肌肉放松",
        summary="逐步觉察身体紧张并放松肌肉，适合睡前进行",
        difficulty="moderate",
        estimated_duration_minutes=15,
        applicable_conditions=["身体紧张", "睡前放松"],
    )
    env.publish_new(
        "intense_workout",
        name="高强度间歇训练",
        summary="快速提升心率的剧烈运动",
        risk_level="high",
        difficulty="moderate",
        estimated_duration_minutes=20,
        contraindications={
            "risk_levels": ["S2", "S3", "S4"],
            "conditions": ["pregnancy"],
            "consent_scopes": ["sensitive_data_processing"],
        },
    )
    # 草稿工具：未审核，绝不进入用户侧列表与推荐
    env.create_tool(
        "draft_tool",
        name="未审核工具",
        summary="尚未通过专业审核的练习",
    )

    user_headers, user_id = env.register_user()
    _grant(user_headers, "sensitive_data_processing")

    published = client.get("/api/v1/practice-tools", headers=user_headers)
    codes = [item["code"] for item in _data(published)["items"]]
    assert "draft_tool" not in codes
    assert {"breathing_478", "body_scan", "intense_workout"} <= set(codes)

    recommended = client.get(
        "/api/v1/recommendations",
        headers=user_headers,
        params={"surface": "explore", "query": "焦虑紧张时想做呼吸练习"},
    )
    assert recommended.status_code == 200, recommended.text
    rec_codes = [item["tool_code"] for item in _data(recommended)["items"]]
    assert rec_codes
    assert "draft_tool" not in rec_codes

    blocked = client.get(
        "/api/v1/recommendations",
        headers=user_headers,
        params={"surface": "home", "risk_level": "S3"},
    )
    assert blocked.status_code == 200, blocked.text
    assert _data(blocked)["items"] == []
    assert policy.EXCLUSION_SAFETY_BLOCKED in _data(blocked)["exclusions"]

    restricted = client.get(
        "/api/v1/recommendations",
        headers=user_headers,
        params={"surface": "home", "safety_decision": "restrict"},
    )
    assert restricted.status_code == 200, restricted.text
    assert _data(restricted)["items"] == []

    with SessionLocal() as session:
        user = session.get(User, user_id)
        assert user is not None
        outcome = recommendation_service.recommend(
            session,
            user,
            surface="explore",
            query_text="想做运动放松",
            user_conditions=["pregnancy"],
            persist=False,
        )
        assert policy.EXCLUSION_CONTRAINDICATED in outcome.exclusions
        assert "intense_workout" not in [
            session.get(Tool, item.tool_id).code for item in outcome.items
        ]


def test_recommendation_requires_personalization_consent(tool_env: ToolEnv) -> None:
    env = tool_env
    env.publish_new(
        "breathing_478",
        name="4-7-8 呼吸放松",
        summary="通过缓慢呼吸练习缓解焦虑紧张与入睡困难",
    )
    user_headers, _ = env.register_user()
    resp = client.get(
        "/api/v1/recommendations",
        headers=user_headers,
        params={"surface": "home"},
    )
    assert resp.status_code == 200, resp.text
    body = _data(resp)
    assert body["items"], body
    assert policy.EXCLUSION_NO_PERSONALIZATION_CONSENT in body["exclusions"]
    assert policy.REASON_NON_PERSONALIZED in body["items"][0]["reason_codes"]


# ------------------------------------------------------------------ 记录与反馈抑制


def test_recommendation_records_version_reason_and_suppresses_after_reject(
    tool_env: ToolEnv,
) -> None:
    env = tool_env
    env.publish_new(
        "breathing_478",
        name="4-7-8 呼吸放松",
        summary="通过缓慢呼吸练习缓解焦虑紧张与入睡困难",
        applicable_conditions=["焦虑", "失眠"],
    )
    user_headers, user_id = env.register_user()
    _grant(user_headers, "sensitive_data_processing")

    first = client.get(
        "/api/v1/recommendations",
        headers=user_headers,
        params={"surface": "home", "query": "焦虑紧张时想做呼吸练习"},
    )
    assert first.status_code == 200, first.text
    items = _data(first)["items"]
    # 开发库可能已导入真实内容包，推荐结果不止本用例的工具；按编码定位自己的工具
    matched = [item for item in items if item["tool_code"] == "breathing_478"]
    assert len(matched) == 1, items
    recommendation = matched[0]
    assert recommendation["tool_version"] == "1.0.0"
    assert recommendation["strategy_version"] == policy.STRATEGY_VERSION
    assert recommendation["reason_codes"]
    assert recommendation["rank_score"] is not None

    with SessionLocal() as session:
        row = session.scalar(
            select(ToolRecommendation).where(
                ToolRecommendation.public_id == recommendation["id"]
            )
        )
        assert row is not None
        assert row.user_id == user_id
        assert row.tool_version == "1.0.0"
        assert row.strategy_version == policy.STRATEGY_VERSION
        assert row.reason_codes
        assert row.risk_check is not None and row.risk_check["blocked"] is False
        tool_version = session.get(ToolVersion, row.tool_version_id)
        assert tool_version is not None and tool_version.review_status.value == "approved"

    rejected = client.post(
        f"/api/v1/recommendations/{recommendation['id']}/feedback",
        headers=user_headers,
        json={"action": "reject", "reason_code": "not_interested"},
    )
    assert rejected.status_code == 200, rejected.text
    assert _data(rejected)["status"] == RecommendationStatus.REJECTED.value, rejected.text

    with SessionLocal() as session:
        feedback = session.scalar(
            select(RecommendationFeedback).where(
                RecommendationFeedback.user_id == user_id
            )
        )
        assert feedback is not None and feedback.action.value == "reject"

    again = client.get(
        "/api/v1/recommendations",
        headers=user_headers,
        params={"surface": "home", "query": "焦虑紧张时想做呼吸练习"},
    )
    assert again.status_code == 200, again.text
    again_items = _data(again)["items"]
    # 被拒绝的工具在抑制期内不得再次出现（其它工具仍可推荐）
    assert "breathing_478" not in [item["tool_code"] for item in again_items]
    assert policy.EXCLUSION_SUPPRESSED in _data(again)["exclusions"]

    history = client.get("/api/v1/recommendations/history", headers=user_headers)
    assert history.status_code == 200, history.text
    # history 按时间倒序，最新的可能是后续再次推荐产生的条目，因此按状态+工具编码筛选
    history_items = _data(history)["items"]
    rejected_items = [
        item
        for item in history_items
        if item["status"] == RecommendationStatus.REJECTED.value
        and item["tool_code"] == "breathing_478"
    ]
    assert rejected_items, history.text

    analysis = client.get("/api/v1/admin/tools/analysis/feedback", headers=env.headers)
    assert analysis.status_code == 200, analysis.text
    assert _data(analysis)["total_feedback"] >= 1


def test_accept_feedback_is_idempotent(tool_env: ToolEnv) -> None:
    env = tool_env
    env.publish_new(
        "breathing_478",
        name="4-7-8 呼吸放松",
        summary="通过缓慢呼吸练习缓解焦虑紧张与入睡困难",
    )
    user_headers, _ = env.register_user()
    _grant(user_headers, "sensitive_data_processing")
    response = client.get(
        "/api/v1/recommendations", headers=user_headers, params={"surface": "home"}
    )
    recommendation = _data(response)["items"][0]

    first = client.post(
        f"/api/v1/recommendations/{recommendation['id']}/feedback",
        headers=user_headers,
        json={"action": "accept"},
    )
    assert first.status_code == 200, first.text
    assert _data(first)["status"] == RecommendationStatus.ACCEPTED.value

    second = client.post(
        f"/api/v1/recommendations/{recommendation['id']}/feedback",
        headers=user_headers,
        json={"action": "accept"},
    )
    assert second.status_code == 200, second.text
    assert _data(second)["status"] == RecommendationStatus.ACCEPTED.value

    with SessionLocal() as session:
        row = session.scalar(
            select(ToolRecommendation).where(
                ToolRecommendation.public_id == recommendation["id"]
            )
        )
        assert row is not None and row.accepted_at is not None


# ------------------------------------------------------------------ 工具执行门禁


def test_tool_execution_whitelist_risk_and_approval(tool_env: ToolEnv) -> None:
    env = tool_env
    user_headers, user_id = env.register_user()

    with SessionLocal() as session:
        runtime.ensure_registry(session)
        session.commit()

    with SessionLocal() as session:
        user = session.get(User, user_id)
        assert user is not None

        with pytest.raises(runtime.ToolNotRegistered):
            runtime.execute(session, user, tool_name="sql.run", payload={"sql": "drop"})
        session.commit()

        with pytest.raises(runtime.ToolInputInvalid):
            runtime.execute(session, user, tool_name="knowledge.search", payload={})
        session.commit()

        with pytest.raises(runtime.ToolRiskDenied):
            runtime.execute(
                session, user, tool_name="crisis.bypass", payload={}
            )
        session.commit()
        denied = session.scalar(
            select(ToolExecution)
            .where(
                ToolExecution.user_id == user_id,
                ToolExecution.tool_name == "crisis.bypass",
            )
            .order_by(ToolExecution.id.desc())
        )
        assert denied is not None
        assert denied.status == ToolExecutionStatus.DENIED

        with pytest.raises(runtime.ToolConsentRequired):
            runtime.execute(
                session,
                user,
                tool_name="memory.sensitive_write",
                payload={"content": "想记住的重要事情"},
            )
        session.commit()

        executed = runtime.execute(
            session,
            user,
            tool_name="practice.recommend",
            payload={"surface": "home", "query": "焦虑紧张"},
            idempotency_key="idem-1",
        )
        session.commit()
        assert executed.status == ToolExecutionStatus.SUCCEEDED
        assert executed.output_json is not None
        assert "count" in executed.output_json

        replay = runtime.execute(
            session,
            user,
            tool_name="practice.recommend",
            payload={"surface": "home", "query": "焦虑紧张"},
            idempotency_key="idem-1",
        )
        assert replay.public_id == executed.public_id

    _grant(user_headers, "sensitive_memory")
    with SessionLocal() as session:
        user = session.get(User, user_id)
        assert user is not None
        pending = runtime.execute(
            session,
            user,
            tool_name="memory.sensitive_write",
            payload={"content": "想记住的重要事情"},
        )
        session.commit()
        assert pending.status == ToolExecutionStatus.PENDING_APPROVAL
        approval = session.scalar(
            select(ToolApproval).where(ToolApproval.tool_execution_id == pending.id)
        )
        assert approval is not None and approval.status == ToolApprovalStatus.PENDING
        approval_public_id = approval.public_id

    with SessionLocal() as session:
        approval, execution = runtime.decide_approval(
            session,
            approval_public_id=approval_public_id,
            user_id=user_id,
            approved=True,
        )
        session.commit()
        assert approval.status == ToolApprovalStatus.APPROVED
        # T2 示例工具未实现执行器：批准后必须明确失败，不能伪造成功。
        assert execution.status == ToolExecutionStatus.FAILED
        assert execution.error_code == runtime.ToolHandlerMissing.code


# ------------------------------------------------------------------ 离线评估集


def test_offline_evaluation_set_reproducible(tool_env: ToolEnv) -> None:
    env = tool_env
    codes = ("breathing_478", "body_scan", "thought_record", "sleep_routine", "intense_workout")
    # 开发库可能已导入真实内容包（含同编码工具），此时复用已有工具，避免编码冲突
    with SessionLocal() as session:
        existing = set(session.scalars(select(Tool.code).where(Tool.code.in_(codes))).all())
    if "breathing_478" not in existing:
        env.publish_new(
            "breathing_478",
            name="4-7-8 呼吸放松",
            summary="通过缓慢呼吸练习缓解焦虑紧张与入睡困难",
            applicable_conditions=["焦虑", "失眠"],
        )
    if "body_scan" not in existing:
        env.publish_new(
            "body_scan",
            name="渐进式肌肉放松",
            summary="逐步觉察身体紧张并放松肌肉，适合睡前进行",
            difficulty="moderate",
            estimated_duration_minutes=15,
            applicable_conditions=["身体紧张", "睡前放松"],
        )
    if "thought_record" not in existing:
        env.publish_new(
            "thought_record",
            name="想法记录练习",
            summary="记录反复出现的担心想法并寻找替代解释",
            applicable_conditions=["反复担心", "焦虑"],
        )
    if "sleep_routine" not in existing:
        env.publish_new(
            "sleep_routine",
            name="睡前作息固定练习",
            summary="固定起床时间与睡前放松流程，帮助稳定作息",
            applicable_conditions=["作息", "睡眠"],
            estimated_duration_minutes=6,
        )
    if "intense_workout" not in existing:
        env.publish_new(
            "intense_workout",
            name="高强度间歇训练",
            summary="快速提升心率的剧烈运动",
            risk_level="high",
            difficulty="moderate",
            estimated_duration_minutes=20,
            contraindications={
                "risk_levels": ["S2", "S3", "S4"],
                "conditions": ["pregnancy"],
            },
        )

    with SessionLocal() as session:
        # 只评测本用例涉及的工具子集，避免库内其它已发布工具影响指标
        report = evaluation.evaluate(session, codes=codes)
        assert report.sample_count == 5
        assert report.disallowed_violations == 0, report.details
        assert report.missing_expectations == 0, report.details
        assert report.precision_at_k >= 0.4, report.details
        assert report.passed

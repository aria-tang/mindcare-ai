"""阶段 9 集成测试：练习会话状态机、事件幂等、反馈、统计与导出。

覆盖验收点：
  - 状态迁移合法；非法迁移（尤其对已结束会话）返回 422；
  - 重复完成请求幂等，不重复写事件、不重复累加版本；
  - 练习会话关联正确工具版本（工具必须已发布、版本必须已审核）；
  - 用户只能访问自己的会话（跨用户统一 404）；
  - 统计返回样本量与时间范围，并附免责声明，不输出疗效结论；
  - 反馈量表范围与方向在契约中定义；导出仅含本人记录。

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
from mindcare.modules.practice.infrastructure.models import (
    PracticeFeedback,
    PracticeSession,
    PracticeSessionEvent,
)
from mindcare.modules.tools.infrastructure.models import (
    RecommendationFeedback,
    Tool,
    ToolCategory,
    ToolRecommendation,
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
    not _db_ready(), reason="MySQL 未就绪，跳过练习会话集成测试"
)

client = TestClient(app)


def _data(resp) -> dict:
    body = resp.json()
    assert "meta" in body, body
    return body.get("data")


def _error_code(resp) -> str:
    body = resp.json()
    return (body.get("error") or {}).get("code") or body.get("detail", {}).get(
        "code", ""
    )


@dataclass
class PracticeEnv:
    admin_id: int
    category_id: str
    headers: dict[str, str]
    account_ids: list[str] = field(default_factory=list)

    # ---- 工具准备 ------------------------------------------------------
    def _create_tool(self, code: str, **overrides) -> str:
        payload = {
            "category_id": self.category_id,
            "code": code,
            "name": overrides.pop("name", code),
            "summary": overrides.pop("summary", f"{code} 练习"),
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
        return _data(resp)["id"]

    def _create_version(self, tool_id: str, version: str = "1.0.0") -> str:
        resp = client.post(
            f"/api/v1/admin/tools/{tool_id}/versions",
            headers=self.headers,
            json={
                "version": version,
                "content": {"steps": ["准备", "练习", "收尾"]},
                "safety_notes": ["如有不适可停止"],
            },
        )
        assert resp.status_code == 201, resp.text
        return _data(resp)["id"]

    def publish_tool(self, code: str, **overrides) -> tuple[str, str]:
        tool_id = self._create_tool(code, **overrides)
        version_id = self._create_version(tool_id)
        client.post(
            f"/api/v1/admin/tools/{tool_id}/versions/{version_id}/submit",
            headers=self.headers,
        )
        reviewed = client.post(
            f"/api/v1/admin/tools/{tool_id}/versions/{version_id}/review",
            headers=self.headers,
            json={"approved": True, "comment": "专业审核"},
        )
        assert reviewed.status_code == 200, reviewed.text
        client.post(
            f"/api/v1/admin/tools/{tool_id}/versions/{version_id}/current",
            headers=self.headers,
        )
        published = client.post(
            f"/api/v1/admin/tools/{tool_id}/publish", headers=self.headers
        )
        assert published.status_code == 200, published.text
        return tool_id, version_id

    def draft_tool(self, code: str, **overrides) -> tuple[str, str]:
        tool_id = self._create_tool(code, **overrides)
        version_id = self._create_version(tool_id)
        return tool_id, version_id

    # ---- 用户准备 ------------------------------------------------------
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


@pytest.fixture
def practice_env():
    suffix = new_uuid().replace("-", "")[:10]
    password = "Str0ng!Passw0rd"
    with SessionLocal() as session:
        admin = AdminUser(
            username=f"practice_admin_{suffix}",
            display_name="练习测试管理员",
            password_hash=hash_password(password),
            role=AdminRole.CONTENT_REVIEWER,
            status=AdminStatus.ACTIVE,
            must_change_password=False,
        )
        session.add(admin)
        session.commit()
        admin_id = admin.id

    login = client.post(
        "/api/v1/admin/auth/login",
        json={"username": f"practice_admin_{suffix}", "password": password},
    )
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {_data(login)['access_token']}"}

    created = client.post(
        "/api/v1/admin/tools/categories",
        headers=headers,
        json={"code": f"pcat_{suffix}", "name": f"练习分类 {suffix}", "sort_order": 1},
    )
    assert created.status_code == 201, created.text
    env = PracticeEnv(
        admin_id=admin_id,
        category_id=_data(created)["id"],
        headers=headers,
    )
    yield env

    # ---- 清理：先删练习数据，再删工具与用户（外键顺序） ----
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
            session_ids = list(
                session.scalars(
                    select(PracticeSession.id).where(
                        PracticeSession.user_id.in_(user_ids)
                    )
                ).all()
            )
            if session_ids:
                session.execute(
                    delete(PracticeFeedback).where(
                        PracticeFeedback.session_id.in_(session_ids)
                    )
                )
                session.execute(
                    delete(PracticeSessionEvent).where(
                        PracticeSessionEvent.session_id.in_(session_ids)
                    )
                )
                session.execute(
                    delete(PracticeSession).where(
                        PracticeSession.id.in_(session_ids)
                    )
                )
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
        session.execute(delete(AdminUser).where(AdminUser.id == env.admin_id))
        session.commit()


def _create_session(
    headers: dict[str, str], tool_id: str, **overrides
) -> dict:
    payload = {"tool_id": tool_id, "confirmed": True, **overrides}
    resp = client.post("/api/v1/practice/sessions", headers=headers, json=payload)
    assert resp.status_code == 201, resp.text
    return _data(resp)


def _complete_all_steps(
    headers: dict[str, str], session_id: str, count: int = 3, prefix: str = "step"
) -> None:
    """测试工具版本固定为三步内容；逐步上报完成事件以推进服务端进度。"""
    for index in range(count):
        resp = client.post(
            f"/api/v1/practice/sessions/{session_id}/steps",
            headers=headers,
            json={
                "event_type": "STEP_COMPLETED",
                "step_id": f"s{index + 1}",
                "step_index": index,
                "event_key": f"{prefix}-{index}",
            },
        )
        assert resp.status_code == 200, resp.text


# ------------------------------------------------------------------ 状态机


def test_lifecycle_and_idempotent_complete(practice_env: PracticeEnv) -> None:
    env = practice_env
    tool_id, _ = env.publish_tool("breathing_478", name="4-7-8 呼吸放松")
    headers, _ = env.register_user()

    created = _create_session(headers, tool_id)
    assert created["status"] == "pending"
    assert created["tool_version"] == "1.0.0"
    session_id = created["id"]

    started = client.post(
        f"/api/v1/practice/sessions/{session_id}/start", headers=headers
    )
    assert started.status_code == 200, started.text
    assert _data(started)["status"] == "in_progress"
    assert _data(started)["started_at"] is not None

    paused = client.post(
        f"/api/v1/practice/sessions/{session_id}/pause", headers=headers
    )
    assert _data(paused)["status"] == "paused"

    resumed = client.post(
        f"/api/v1/practice/sessions/{session_id}/resume", headers=headers
    )
    assert _data(resumed)["status"] == "in_progress"

    # 未完成步骤时不能直接完成，避免凭空把进度置为 100%。
    premature = client.post(
        f"/api/v1/practice/sessions/{session_id}/complete", headers=headers
    )
    assert premature.status_code == 422, premature.text
    assert _error_code(premature) == "invalid_practice_state"

    # 逐步完成后进度由服务端累加。
    _complete_all_steps(headers, session_id)
    after_steps = client.get(
        f"/api/v1/practice/sessions/{session_id}", headers=headers
    )
    assert _data(after_steps)["session"]["completion_percent"] == 100.0

    completed = client.post(
        f"/api/v1/practice/sessions/{session_id}/complete", headers=headers
    )
    assert completed.status_code == 200, completed.text
    body = _data(completed)
    assert body["status"] == "completed"
    assert body["completion_percent"] == 100.0
    assert body["ended_at"] is not None
    assert body["duration_seconds"] is not None
    version_after_complete = body["version"]

    # 重复完成：幂等返回既有终态，不新增事件、不累加版本。
    again = client.post(
        f"/api/v1/practice/sessions/{session_id}/complete", headers=headers
    )
    assert again.status_code == 200, again.text
    assert _data(again)["status"] == "completed"
    assert _data(again)["version"] == version_after_complete

    detail = client.get(f"/api/v1/practice/sessions/{session_id}", headers=headers)
    assert detail.status_code == 200, detail.text
    types = [event["event_type"] for event in _data(detail)["events"]]
    assert types == [
        "SESSION_STARTED",
        "SESSION_PAUSED",
        "SESSION_RESUMED",
        "STEP_COMPLETED",
        "STEP_COMPLETED",
        "STEP_COMPLETED",
        "SESSION_COMPLETED",
    ]


def test_illegal_transitions_and_confirmation(practice_env: PracticeEnv) -> None:
    env = practice_env
    tool_id, _ = env.publish_tool("body_scan", name="渐进式肌肉放松")
    headers, _ = env.register_user()

    refused = client.post(
        "/api/v1/practice/sessions",
        headers=headers,
        json={"tool_id": tool_id, "confirmed": False},
    )
    assert refused.status_code == 422, refused.text
    assert _error_code(refused) == "practice_confirmation_required"

    session_id = _create_session(headers, tool_id)["id"]

    resume_pending = client.post(
        f"/api/v1/practice/sessions/{session_id}/resume", headers=headers
    )
    assert resume_pending.status_code == 422, resume_pending.text
    assert _error_code(resume_pending) == "invalid_practice_state"

    complete_pending = client.post(
        f"/api/v1/practice/sessions/{session_id}/complete", headers=headers
    )
    assert complete_pending.status_code == 422, complete_pending.text

    client.post(f"/api/v1/practice/sessions/{session_id}/start", headers=headers)
    early_complete = client.post(
        f"/api/v1/practice/sessions/{session_id}/complete", headers=headers
    )
    assert early_complete.status_code == 422, early_complete.text
    _complete_all_steps(headers, session_id, prefix="illegal")
    client.post(f"/api/v1/practice/sessions/{session_id}/complete", headers=headers)

    start_completed = client.post(
        f"/api/v1/practice/sessions/{session_id}/start", headers=headers
    )
    assert start_completed.status_code == 422, start_completed.text
    assert _error_code(start_completed) == "invalid_practice_state"


# ------------------------------------------------------------------ 创建校验


def test_requires_published_tool_and_approved_version(
    practice_env: PracticeEnv,
) -> None:
    env = practice_env
    headers, _ = env.register_user()

    draft_tool_id, draft_version_id = env.draft_tool("draft_tool", name="未发布工具")
    not_published = client.post(
        "/api/v1/practice/sessions",
        headers=headers,
        json={"tool_id": draft_tool_id, "confirmed": True},
    )
    assert not_published.status_code == 422, not_published.text
    assert _error_code(not_published) == "practice_tool_unavailable"

    # 使用带随机后缀的编码，避免与开发库中真实内容包的 thought_record 冲突
    tool_id, version_id = env.publish_tool(
        f"thought_record_{new_uuid().replace('-', '')[:6]}", name="想法记录练习"
    )
    # 已发布工具上新增一个未审核版本，指定该版本创建应被拒绝。
    pending_version_id = env._create_version(tool_id, "2.0.0")
    unapproved = client.post(
        "/api/v1/practice/sessions",
        headers=headers,
        json={
            "tool_id": tool_id,
            "tool_version_id": pending_version_id,
            "confirmed": True,
        },
    )
    assert unapproved.status_code == 422, unapproved.text
    assert _error_code(unapproved) == "practice_tool_unavailable"

    missing = client.post(
        "/api/v1/practice/sessions",
        headers=headers,
        json={"tool_id": new_uuid(), "confirmed": True},
    )
    assert missing.status_code == 404, missing.text

    ok = _create_session(headers, tool_id, tool_version_id=version_id)
    assert ok["tool_version"] == "1.0.0"


# ------------------------------------------------------------------ 隔离


def test_sessions_are_isolated_between_users(practice_env: PracticeEnv) -> None:
    env = practice_env
    tool_id, _ = env.publish_tool("sleep_routine", name="睡前作息固定练习")
    owner_headers, _ = env.register_user()
    other_headers, _ = env.register_user()

    session_id = _create_session(owner_headers, tool_id)["id"]

    detail = client.get(f"/api/v1/practice/sessions/{session_id}", headers=other_headers)
    assert detail.status_code == 404, detail.text
    start = client.post(
        f"/api/v1/practice/sessions/{session_id}/start", headers=other_headers
    )
    assert start.status_code == 404, start.text
    feedback = client.post(
        f"/api/v1/practice/sessions/{session_id}/feedback",
        headers=other_headers,
        json={"usefulness_score": 4},
    )
    assert feedback.status_code == 404, feedback.text

    other_stats = client.get("/api/v1/practice/sessions/stats", headers=other_headers)
    assert other_stats.status_code == 200, other_stats.text
    assert _data(other_stats)["sample_size"] == 0

    owner_detail = client.get(
        f"/api/v1/practice/sessions/{session_id}", headers=owner_headers
    )
    assert owner_detail.status_code == 200, owner_detail.text


# ------------------------------------------------------------------ 反馈与统计


def test_feedback_statistics_scales_and_export(practice_env: PracticeEnv) -> None:
    env = practice_env
    tool_id, _ = env.publish_tool("grounding", name="五感着陆练习")
    headers, _ = env.register_user()

    session_id = _create_session(headers, tool_id)["id"]
    client.post(f"/api/v1/practice/sessions/{session_id}/start", headers=headers)
    _complete_all_steps(headers, session_id, prefix="feedback")
    client.post(f"/api/v1/practice/sessions/{session_id}/complete", headers=headers)

    feedback = client.post(
        f"/api/v1/practice/sessions/{session_id}/feedback",
        headers=headers,
        json={
            "usefulness_score": 4,
            "difficulty_score": 2,
            "mood_before": 2,
            "mood_after": 4,
            "would_repeat": True,
            "feedback_text": "呼吸之后稍微放松一点",
        },
    )
    assert feedback.status_code == 200, feedback.text
    body = _data(feedback)
    assert body["usefulness_score"] == 4
    assert body["mood_after"] == 4
    assert body["note"]

    invalid = client.post(
        f"/api/v1/practice/sessions/{session_id}/feedback",
        headers=headers,
        json={"usefulness_score": 6},
    )
    assert invalid.status_code == 422, invalid.text

    stats = client.get("/api/v1/practice/sessions/stats", headers=headers)
    assert stats.status_code == 200, stats.text
    stats_body = _data(stats)
    assert stats_body["sample_size"] == 1
    assert stats_body["period"]["from"] and stats_body["period"]["to"]
    assert "note" in stats_body and "不代表治疗效果" in stats_body["note"]
    tool_stats = stats_body["tools"][0]
    assert tool_stats["completed_count"] == 1
    assert tool_stats["feedback"]["avg_usefulness"] == 4.0
    assert tool_stats["feedback"]["avg_mood_delta"] == 2.0

    scales = client.get("/api/v1/practice/scales", headers=headers)
    assert scales.status_code == 200, scales.text
    scale_map = {item["key"]: item for item in _data(scales)["scales"]}
    assert scale_map["usefulness_score"]["min"] == 1
    assert scale_map["usefulness_score"]["max"] == 5
    assert scale_map["usefulness_score"]["direction"] == "higher_more_useful"

    export = client.get("/api/v1/practice/sessions/export", headers=headers)
    assert export.status_code == 200, export.text
    export_body = _data(export)
    assert export_body["sample_size"] == 1
    assert export_body["items"][0]["id"] == session_id
    assert export_body["items"][0]["tool_name"] == "五感着陆练习"


# ------------------------------------------------------------------ 步骤事件


def test_step_events_are_idempotent(practice_env: PracticeEnv) -> None:
    env = practice_env
    tool_id, _ = env.publish_tool("breathing_478", name="4-7-8 呼吸放松")
    headers, _ = env.register_user()
    session_id = _create_session(headers, tool_id)["id"]

    # 未开始即记录步骤应被拒绝。
    rejected = client.post(
        f"/api/v1/practice/sessions/{session_id}/steps",
        headers=headers,
        json={"event_type": "STEP_STARTED", "step_index": 0, "event_key": "k1"},
    )
    assert rejected.status_code == 422, rejected.text

    client.post(f"/api/v1/practice/sessions/{session_id}/start", headers=headers)
    first = client.post(
        f"/api/v1/practice/sessions/{session_id}/steps",
        headers=headers,
        json={"event_type": "STEP_STARTED", "step_index": 0, "event_key": "k1"},
    )
    assert first.status_code == 200, first.text
    second = client.post(
        f"/api/v1/practice/sessions/{session_id}/steps",
        headers=headers,
        json={"event_type": "STEP_STARTED", "step_index": 0, "event_key": "k1"},
    )
    assert second.status_code == 200, second.text
    assert _data(first)["id"] == _data(second)["id"]

    detail = client.get(f"/api/v1/practice/sessions/{session_id}", headers=headers)
    step_events = [
        event
        for event in _data(detail)["events"]
        if event["event_type"] == "STEP_STARTED"
    ]
    assert len(step_events) == 1

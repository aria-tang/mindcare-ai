"""MVP 主链路端到端（E2E）测试：一次连续流程跑通「对话 -> 记忆 -> 练习 -> 目标」后端部分。

对应 PRD「MVP Demo 验收脚本」后端步骤：
  1. 注册 -> 登录态可用（`POST /api/v1/auth/register`、`GET /api/v1/me`）；
  2. 授权长期/敏感记忆并开启记忆抽取与检索（`/api/v1/consents`、`PATCH /api/v1/memory/settings`）；
  3. 创建会话并同步发消息，assistant 消息 completed 且有文本；
  4. 敏感记忆候选 -> 用户确认 -> 成为可检索的正式记忆；
  5. 推荐 -> 练习会话 -> 开始 -> 完成 -> 提交反馈；
  6. 创建成长目标 -> 确认（active）；
  7. 再次访问统计 / 目标 / 记忆，验证前序结果仍在。

与分域集成测试的区别：这里只有一个用例，数据在同一条链路里前后传递，用于验证
「前端按顺序点下去能走完」而不是单点行为，因此同时校验状态流转与数据留存。

需要 MySQL；服务不可用时整体跳过（离线环境自动跳过）。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from apps.api.main import app
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text

from mindcare.infrastructure.db.session import SessionLocal, engine
from mindcare.modules.conversation.infrastructure.models import Conversation
from mindcare.modules.growth.infrastructure.models import (
    GrowthGoal,
    GrowthGoalAction,
    GrowthGoalEvent,
)
from mindcare.modules.identity.domain.enums import AdminRole, AdminStatus
from mindcare.modules.identity.domain.password import hash_password
from mindcare.modules.identity.infrastructure.models import (
    AdminUser,
    User,
    UserIdentity,
)
from mindcare.modules.memory.infrastructure.models import Memory
from mindcare.modules.platform.outbox import OutboxEvent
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


def _infra_ready() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001
        return False


pytestmark = pytest.mark.skipif(not _infra_ready(), reason="MySQL 未就绪，跳过 MVP 端到端测试")

client = TestClient(app)

PASSWORD = "Str0ng!Passw0rd"


def _data(resp) -> object:
    body = resp.json()
    assert "meta" in body, body
    return body.get("data")


def _error_code(resp) -> str:
    body = resp.json()
    return (body.get("error") or {}).get("code") or body.get("detail", {}).get("code", "")


# ------------------------------------------------------------------ 数据准备


def _publish_tool(admin_headers: dict[str, str], category_id: str, code: str) -> tuple[str, str]:
    """走完「建工具 -> 建版本 -> 提交 -> 审核 -> 设为当前 -> 发布」。"""
    created = client.post(
        "/api/v1/admin/tools",
        headers=admin_headers,
        json={
            "category_id": category_id,
            "code": code,
            "name": "E2E 4-7-8 呼吸放松",
            "summary": "跟随呼吸节奏的短时放松练习",
            "risk_level": "low",
            "difficulty": "easy",
            "estimated_duration_minutes": 8,
            "applicable_conditions": ["睡前紧张"],
        },
    )
    assert created.status_code == 201, created.text
    tool_id = _data(created)["id"]

    version = client.post(
        f"/api/v1/admin/tools/{tool_id}/versions",
        headers=admin_headers,
        json={"version": "1.0.0", "content": {"steps": ["准备", "呼吸", "收尾"]}},
    )
    assert version.status_code == 201, version.text
    version_id = _data(version)["id"]

    client.post(
        f"/api/v1/admin/tools/{tool_id}/versions/{version_id}/submit",
        headers=admin_headers,
    )
    reviewed = client.post(
        f"/api/v1/admin/tools/{tool_id}/versions/{version_id}/review",
        headers=admin_headers,
        json={"approved": True, "comment": "专业审核"},
    )
    assert reviewed.status_code == 200, reviewed.text
    client.post(
        f"/api/v1/admin/tools/{tool_id}/versions/{version_id}/current",
        headers=admin_headers,
    )
    published = client.post(f"/api/v1/admin/tools/{tool_id}/publish", headers=admin_headers)
    assert published.status_code == 200, published.text
    assert _data(published)["status"] == "published"
    return tool_id, version_id


def _create_conversation(headers: dict[str, str], title: str) -> str:
    resp = client.post(
        "/api/v1/conversations",
        headers={**headers, "Idempotency-Key": new_uuid()},
        json={"title": title},
    )
    assert resp.status_code == 201, resp.text
    return _data(resp)["public_id"]


def _send(headers: dict[str, str], conversation_id: str, content: str) -> dict:
    resp = client.post(
        f"/api/v1/conversations/{conversation_id}/messages",
        headers={**headers, "Idempotency-Key": new_uuid()},
        json={"content": content, "response_mode": "sync"},
    )
    assert resp.status_code == 200, resp.text
    return _data(resp)


def _cleanup(env: SimpleNamespace) -> None:
    """按外键顺序清理：目标 -> 练习（feedback/事件/会话）-> 推荐 -> 会话 -> 记忆索引 -> 用户 -> 工具。"""
    with SessionLocal() as session:
        goal_ids = list(
            session.scalars(
                select(GrowthGoal.id).where(GrowthGoal.user_id.in_(env.user_ids))
            ).all()
        )
        if goal_ids:
            session.execute(
                delete(GrowthGoalEvent).where(GrowthGoalEvent.goal_id.in_(goal_ids))
            )
            session.execute(
                delete(GrowthGoalAction).where(GrowthGoalAction.goal_id.in_(goal_ids))
            )
            session.execute(delete(GrowthGoal).where(GrowthGoal.id.in_(goal_ids)))

        session_ids = list(
            session.scalars(
                select(PracticeSession.id).where(
                    PracticeSession.user_id.in_(env.user_ids)
                )
            ).all()
        )
        if session_ids:
            # users 对 practice_feedback 为 RESTRICT，必须先删反馈再删用户。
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
                delete(PracticeSession).where(PracticeSession.id.in_(session_ids))
            )

        session.execute(
            delete(RecommendationFeedback).where(
                RecommendationFeedback.user_id.in_(env.user_ids)
            )
        )
        session.execute(
            delete(ToolRecommendation).where(
                ToolRecommendation.user_id.in_(env.user_ids)
            )
        )
        session.execute(
            delete(Conversation).where(Conversation.user_id.in_(env.user_ids))
        )

        memory_ids = list(
            session.scalars(
                select(Memory.public_id).where(Memory.user_id.in_(env.user_ids))
            ).all()
        )
        if memory_ids:
            session.execute(
                delete(OutboxEvent).where(OutboxEvent.aggregate_id.in_(memory_ids))
            )

        for user_id in env.user_ids:
            user = session.get(User, user_id)
            if user is not None:
                session.delete(user)

        category = session.scalar(
            select(ToolCategory).where(ToolCategory.public_id == env.category_id)
        )
        if category is not None:
            tool_ids = list(
                session.scalars(select(Tool.id).where(Tool.category_id == category.id)).all()
            )
            if tool_ids:
                version_ids = list(
                    session.scalars(
                        select(ToolVersion.id).where(ToolVersion.tool_id.in_(tool_ids))
                    ).all()
                )
                if version_ids:
                    session.execute(
                        delete(ToolReview).where(
                            ToolReview.tool_version_id.in_(version_ids)
                        )
                    )
                session.execute(
                    delete(ToolRecommendation).where(
                        ToolRecommendation.tool_id.in_(tool_ids)
                    )
                )
                session.execute(delete(Tool).where(Tool.id.in_(tool_ids)))
            session.delete(category)
        session.execute(delete(AdminUser).where(AdminUser.id == env.admin_id))
        session.commit()


@pytest.fixture
def mvp_env():
    """准备一个已发布工具 + 一个全新用户；结束后清理本次创建的全部数据。"""
    suffix = new_uuid().replace("-", "")[:10]
    with SessionLocal() as session:
        admin = AdminUser(
            username=f"e2e_admin_{suffix}",
            display_name="MVP E2E 管理员",
            password_hash=hash_password(PASSWORD),
            role=AdminRole.CONTENT_REVIEWER,
            status=AdminStatus.ACTIVE,
            must_change_password=False,
        )
        session.add(admin)
        session.commit()
        admin_id = admin.id

    login = client.post(
        "/api/v1/admin/auth/login",
        json={"username": f"e2e_admin_{suffix}", "password": PASSWORD},
    )
    assert login.status_code == 200, login.text
    admin_headers = {"Authorization": f"Bearer {_data(login)['access_token']}"}

    category = client.post(
        "/api/v1/admin/tools/categories",
        headers=admin_headers,
        json={"code": f"e2ecat_{suffix}", "name": f"MVP 分类 {suffix}", "sort_order": 1},
    )
    assert category.status_code == 201, category.text
    category_id = _data(category)["id"]
    tool_id, tool_version_id = _publish_tool(admin_headers, category_id, f"e2e_breath_{suffix}")

    identifier = f"136{new_uuid()[-12:].replace('-', '')[:8]}"
    registered = client.post(
        "/api/v1/auth/register",
        json={"identifier": identifier, "password": PASSWORD},
    )
    assert registered.status_code == 201, registered.text
    headers = {"Authorization": f"Bearer {_data(registered)['access_token']}"}

    with SessionLocal() as session:
        identity = session.scalar(
            select(UserIdentity).where(UserIdentity.identifier == identifier)
        )
        assert identity is not None
        user = session.get(User, identity.user_id)
        assert user is not None
        user_id = user.id
        user_public_id = user.public_id

    env = SimpleNamespace(
        admin_id=admin_id,
        admin_headers=admin_headers,
        category_id=category_id,
        tool_id=tool_id,
        tool_version_id=tool_version_id,
        identifier=identifier,
        headers=headers,
        user_id=user_id,
        user_public_id=user_public_id,
        user_ids=[user_id],
    )
    yield env
    _cleanup(env)


# ------------------------------------------------------------------ 主链路


def test_mvp_end_to_end_flow(mvp_env: SimpleNamespace) -> None:
    env = mvp_env
    headers = env.headers

    # ---- 步骤 1：注册后登录态应立即可用 ----
    me = client.get("/api/v1/me", headers=headers)
    assert me.status_code == 200, me.text
    me_body = _data(me)
    assert me_body["public_id"] == env.user_public_id
    assert me_body["status"] == "active"

    # ---- 步骤 2：授权记忆 + 开启记忆抽取与检索 ----
    # 未授权时开启抽取必须被拒绝，避免「默认开启」的隐私风险。
    blocked = client.patch(
        "/api/v1/memory/settings",
        headers=headers,
        json={"extraction_enabled": True, "retrieval_enabled": True},
    )
    assert blocked.status_code == 403, blocked.text
    assert _error_code(blocked) == "consent_required"

    for consent_type in ("long_term_memory", "sensitive_memory"):
        granted = client.post(
            "/api/v1/consents",
            headers=headers,
            json={"consent_type": consent_type, "action": "grant"},
        )
        assert granted.status_code == 201, granted.text
        assert _data(granted)["status"] == "granted"

    enabled = client.patch(
        "/api/v1/memory/settings",
        headers=headers,
        json={"extraction_enabled": True, "retrieval_enabled": True},
    )
    assert enabled.status_code == 200, enabled.text
    settings = _data(enabled)
    assert settings["extraction_enabled"] is True
    assert settings["retrieval_enabled"] is True
    assert settings["consent_granted"] is True
    assert settings["sensitive_consent_granted"] is True

    # ---- 步骤 3：创建会话并同步对话（带 Idempotency-Key）----
    conversation_id = _create_conversation(headers, "MVP 端到端会话")

    first_turn = _send(headers, conversation_id, "我习惯每天早上七点跑步")
    assert first_turn["execution"]["status"] == "succeeded"
    assert first_turn["user_message"]["role"] == "user"
    assert first_turn["user_message"]["sequence"] == 1
    assistant = first_turn["assistant_message"]
    assert assistant is not None
    assert assistant["role"] == "assistant"
    assert assistant["status"] == "completed"
    assert assistant["content_text"].strip()
    assert assistant["sequence"] == 2

    # 第二条消息故意包含敏感信息（服药），用于验证「候选 -> 用户确认」链路。
    second_turn = _send(headers, conversation_id, "我习惯每天服药")
    assert second_turn["assistant_message"]["status"] == "completed"
    assert second_turn["assistant_message"]["sequence"] == 4

    history = _data(
        client.get(f"/api/v1/conversations/{conversation_id}/messages", headers=headers)
    )
    assert [item["sequence"] for item in history] == [1, 2, 3, 4]
    assert all(item["status"] == "completed" for item in history)

    # ---- 步骤 4：记忆候选 -> 用户确认 -> 正式记忆 ----
    active_before = _data(client.get("/api/v1/memories", headers=headers))
    assert any("跑步" in item["content"] for item in active_before), active_before
    assert all("服药" not in item["content"] for item in active_before)

    pending = _data(client.get("/api/v1/memories/pending", headers=headers))
    sensitive = [item for item in pending if "服药" in item["content"]]
    assert len(sensitive) == 1, pending
    candidate = sensitive[0]
    assert candidate["sensitivity"] == "sensitive"
    assert candidate["status"] == "pending_confirmation"

    confirmed = client.post(
        f"/api/v1/memories/{candidate['id']}/confirm",
        headers=headers,
        json={"expected_version": candidate["version"]},
    )
    assert confirmed.status_code == 200, confirmed.text
    confirmed_body = _data(confirmed)
    assert confirmed_body["status"] == "active"
    assert confirmed_body["source_type"] == "user_confirmed"
    assert _data(client.get("/api/v1/memories/pending", headers=headers)) == []

    # ---- 步骤 5：推荐 -> 练习会话 -> 开始 -> 完成 -> 反馈 ----
    outcome = _data(
        client.get("/api/v1/recommendations", headers=headers, params={"limit": 10})
    )
    assert outcome["items"], outcome
    recommendation = next(
        (item for item in outcome["items"] if item["tool_id"] == env.tool_id),
        outcome["items"][0],
    )
    assert recommendation["status"] == "recommended"
    assert recommendation["tool_version"]

    payload: dict[str, object] = {
        "tool_id": recommendation["tool_id"],
        "recommendation_id": recommendation["id"],
        "confirmed": True,
    }
    if recommendation["tool_id"] == env.tool_id:
        payload["tool_version_id"] = env.tool_version_id
    practice = client.post("/api/v1/practice/sessions", headers=headers, json=payload)
    assert practice.status_code == 201, practice.text
    practice_body = _data(practice)
    assert practice_body["status"] == "pending"
    assert practice_body["tool_id"] == recommendation["tool_id"]
    assert practice_body["tool_version"] == recommendation["tool_version"]
    assert practice_body["completion_percent"] == 0.0
    session_id = practice_body["id"]

    started = client.post(f"/api/v1/practice/sessions/{session_id}/start", headers=headers)
    assert started.status_code == 200, started.text
    assert _data(started)["status"] == "in_progress"
    assert _data(started)["started_at"] is not None

    # 完成条件以工具版本步骤为准：逐步上报完成事件后再完成会话。
    tool_detail = client.get(
        f"/api/v1/practice-tools/{practice_body['tool_id']}", headers=headers
    )
    assert tool_detail.status_code == 200, tool_detail.text
    versions = _data(tool_detail)["versions"]
    current = next(
        (item for item in versions if item["version"] == practice_body["tool_version"]),
        versions[0],
    )
    step_count = len((current.get("content") or {}).get("steps") or [])
    for index in range(step_count):
        step = client.post(
            f"/api/v1/practice/sessions/{session_id}/steps",
            headers=headers,
            json={
                "event_type": "STEP_COMPLETED",
                "step_index": index,
                "event_key": f"e2e-step-{index}",
            },
        )
        assert step.status_code == 200, step.text

    completed = client.post(f"/api/v1/practice/sessions/{session_id}/complete", headers=headers)
    assert completed.status_code == 200, completed.text
    completed_body = _data(completed)
    assert completed_body["status"] == "completed"
    assert completed_body["completion_percent"] == 100.0
    assert completed_body["ended_at"] is not None
    assert completed_body["version"] > practice_body["version"]

    feedback = client.post(
        f"/api/v1/practice/sessions/{session_id}/feedback",
        headers=headers,
        json={
            "usefulness_score": 4,
            "difficulty_score": 2,
            "mood_before": 2,
            "mood_after": 4,
            "would_repeat": True,
            "feedback_text": "呼吸几轮之后手心没那么紧了",
        },
    )
    assert feedback.status_code == 200, feedback.text
    feedback_body = _data(feedback)
    assert feedback_body["session_id"] == session_id
    assert feedback_body["usefulness_score"] == 4
    assert feedback_body["mood_after"] == 4
    assert feedback_body["would_repeat"] is True
    assert feedback_body["note"]

    detail = _data(client.get(f"/api/v1/practice/sessions/{session_id}", headers=headers))
    assert detail["session"]["status"] == "completed"
    # 步骤事件按工具版本的步骤数逐个记录，进度由服务端据此计算。
    event_types = [event["event_type"] for event in detail["events"]]
    assert event_types[0] == "SESSION_STARTED"
    assert event_types[-1] == "SESSION_COMPLETED"
    assert event_types.count("STEP_COMPLETED") == step_count
    assert detail["session"]["completion_percent"] == 100.0
    assert detail["feedback"]["usefulness_score"] == 4

    # ---- 步骤 6：创建成长目标 -> 确认 ----
    goal = client.post(
        "/api/v1/growth/goals",
        headers=headers,
        json={
            "title": "两周内养成睡前放松的习惯",
            "description": "每天睡前完成一次呼吸练习",
            "idempotency_key": new_uuid(),
            "confirmed": True,
        },
    )
    assert goal.status_code == 201, goal.text
    goal_body = _data(goal)
    assert goal_body["status"] == "active"
    assert goal_body["source_type"] == "manual"
    assert goal_body["confirmed_at"] is not None
    goal_id = goal_body["id"]

    goal_confirmed = client.post(f"/api/v1/growth/goals/{goal_id}/confirm", headers=headers)
    assert goal_confirmed.status_code == 200, goal_confirmed.text
    assert _data(goal_confirmed)["status"] == "active"
    assert _data(goal_confirmed)["confirmed_at"] is not None

    action = client.post(
        f"/api/v1/growth/goals/{goal_id}/actions",
        headers=headers,
        json={"title": "睡前做一次呼吸练习", "tool_id": env.tool_id},
    )
    assert action.status_code == 201, action.text
    action_body = _data(action)
    assert action_body["tool_id"] == env.tool_id
    assert action_body["tool_version"] == "1.0.0"

    action_done = client.patch(
        f"/api/v1/growth/goals/{goal_id}/actions/{action_body['id']}",
        headers=headers,
        json={"status": "completed", "practice_session_id": session_id},
    )
    assert action_done.status_code == 200, action_done.text
    assert _data(action_done)["status"] == "completed"
    assert _data(action_done)["practice_session_id"] == session_id

    # ---- 步骤 7：再次访问，前面产生的数据仍在 ----
    stats = _data(client.get("/api/v1/practice/sessions/stats", headers=headers))
    assert stats["sample_size"] == 1
    assert stats["period"]["from"] and stats["period"]["to"]
    assert "不代表治疗效果" in stats["note"]
    tool_stats = next(
        item for item in stats["tools"] if item["tool_id"] == recommendation["tool_id"]
    )
    assert tool_stats["completed_count"] == 1
    assert tool_stats["completion_rate"] == 1.0
    assert tool_stats["feedback"]["avg_usefulness"] == 4.0
    assert tool_stats["feedback"]["avg_mood_delta"] == 2.0

    goals = _data(client.get("/api/v1/growth/goals", headers=headers))
    assert goals["total"] == 1
    assert goals["items"][0]["id"] == goal_id
    assert goals["items"][0]["status"] == "active"

    goal_detail = _data(client.get(f"/api/v1/growth/goals/{goal_id}", headers=headers))
    assert [item["id"] for item in goal_detail["actions"]] == [action_body["id"]]
    assert goal_detail["actions"][0]["practice_session_id"] == session_id
    assert goal_detail["goal"]["progress_percent"] == 100.0
    assert "created" in [event["event_type"] for event in goal_detail["events"]]
    assert "action_completed" in [event["event_type"] for event in goal_detail["events"]]

    memories = _data(client.get("/api/v1/memories", headers=headers))
    contents = [item["content"] for item in memories]
    assert any("跑步" in content for content in contents), contents
    assert any("服药" in content for content in contents), contents
    assert all(item["status"] == "active" for item in memories)

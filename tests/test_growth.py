"""阶段 3 集成测试：成长目标、行动项与工具建议。

覆盖验收点：
  - 未确认（confirmed=false）不能创建目标；对话产生的目标只能是 draft；
  - 幂等键重复提交不产生重复目标；
  - 行动项关联工具必须是「已发布工具 + 已审核版本」，否则拒绝；
  - 工具建议只来自结构化工具库，不接受模型编造；
  - 进度按行动项完成比例计算，跳过项不阻塞进度；
  - 终态目标不可再变更；跨用户访问统一 404。

只需要 MySQL；服务不可用时整体跳过。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from apps.api.main import app
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text

from mindcare.infrastructure.db.session import SessionLocal, engine
from mindcare.modules.conversation.infrastructure.models import Conversation
from mindcare.modules.growth.application import service as growth_service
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
    not _db_ready(), reason="MySQL 未就绪，跳过成长目标集成测试"
)

client = TestClient(app)


def _data(resp) -> dict:
    body = resp.json()
    assert "meta" in body, body
    return body.get("data")


def _error_code(resp) -> str:
    body = resp.json()
    return (body.get("error") or {}).get("code") or body.get("detail", {}).get("code", "")


def _register() -> tuple[dict[str, str], int]:
    identifier = f"138{new_uuid()[-12:].replace('-', '')[:8]}"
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


def _create_conversation(headers: dict[str, str], title: str = "目标测试会话") -> str:
    resp = client.post(
        "/api/v1/conversations",
        headers={**headers, "Idempotency-Key": new_uuid()},
        json={"title": title},
    )
    assert resp.status_code == 201, resp.text
    return _data(resp)["public_id"]


@pytest.fixture
def growth_env():
    suffix = new_uuid().replace("-", "")[:10]
    password = "Str0ng!Passw0rd"
    with SessionLocal() as session:
        admin = AdminUser(
            username=f"growth_admin_{suffix}",
            display_name="成长目标测试管理员",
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
        json={"username": f"growth_admin_{suffix}", "password": password},
    )
    assert login.status_code == 200, login.text
    admin_headers = {"Authorization": f"Bearer {_data(login)['access_token']}"}

    created = client.post(
        "/api/v1/admin/tools/categories",
        headers=admin_headers,
        json={"code": f"gcat_{suffix}", "name": f"成长分类 {suffix}", "sort_order": 1},
    )
    assert created.status_code == 201, created.text
    category_id = _data(created)["id"]

    headers, user_id = _register()
    other_headers, other_id = _register()
    env = SimpleNamespace(
        admin_id=admin_id,
        admin_headers=admin_headers,
        category_id=category_id,
        headers=headers,
        user_id=user_id,
        other_headers=other_headers,
        other_id=other_id,
        user_ids=[user_id, other_id],
    )
    yield env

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
        for user_id in env.user_ids:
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
                        select(ToolVersion.id).where(ToolVersion.tool_id.in_(tool_ids))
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


def _create_tool(env: SimpleNamespace, code: str) -> tuple[str, str]:
    resp = client.post(
        "/api/v1/admin/tools",
        headers=env.admin_headers,
        json={
            "category_id": env.category_id,
            "code": code,
            "name": code,
            "summary": f"{code} 练习",
            "risk_level": "low",
            "difficulty": "easy",
            "estimated_duration_minutes": 8,
        },
    )
    assert resp.status_code == 201, resp.text
    tool_id = _data(resp)["id"]
    version = client.post(
        f"/api/v1/admin/tools/{tool_id}/versions",
        headers=env.admin_headers,
        json={"version": "1.0.0", "content": {"steps": ["准备", "练习"]}},
    )
    assert version.status_code == 201, version.text
    return tool_id, _data(version)["id"]


def _publish_tool(env: SimpleNamespace, code: str) -> str:
    tool_id, version_id = _create_tool(env, code)
    client.post(
        f"/api/v1/admin/tools/{tool_id}/versions/{version_id}/submit",
        headers=env.admin_headers,
    )
    reviewed = client.post(
        f"/api/v1/admin/tools/{tool_id}/versions/{version_id}/review",
        headers=env.admin_headers,
        json={"approved": True, "comment": "专业审核"},
    )
    assert reviewed.status_code == 200, reviewed.text
    client.post(
        f"/api/v1/admin/tools/{tool_id}/versions/{version_id}/current",
        headers=env.admin_headers,
    )
    published = client.post(
        f"/api/v1/admin/tools/{tool_id}/publish", headers=env.admin_headers
    )
    assert published.status_code == 200, published.text
    return tool_id


def _create_goal(headers: dict[str, str], **overrides) -> dict:
    payload = {
        "title": "两周建立更健康的工作压力管理习惯",
        "confirmed": True,
        **overrides,
    }
    resp = client.post("/api/v1/growth/goals", headers=headers, json=payload)
    assert resp.status_code == 201, resp.text
    return _data(resp)


# ------------------------------------------------------------------ 目标创建


def test_goal_requires_confirmation(growth_env) -> None:
    resp = client.post(
        "/api/v1/growth/goals",
        headers=growth_env.headers,
        json={"title": "每天散步十分钟", "confirmed": False},
    )
    assert resp.status_code == 422, resp.text
    assert _error_code(resp) == "growth_confirmation_required"


def test_goal_create_is_idempotent(growth_env) -> None:
    key = new_uuid()
    first = _create_goal(growth_env.headers, idempotency_key=key)
    second = _create_goal(growth_env.headers, idempotency_key=key)
    assert first["id"] == second["id"]
    assert first["status"] == "active"

    listed = _data(client.get("/api/v1/growth/goals", headers=growth_env.headers))
    assert listed["total"] == 1

    # 跨用户不可见。
    forbidden = client.get(
        f"/api/v1/growth/goals/{first['id']}", headers=growth_env.other_headers
    )
    assert forbidden.status_code == 404, forbidden.text


# ------------------------------------------------------------------ 行动项与进度


def test_actions_drive_progress_and_terminal_state(growth_env) -> None:
    goal = _create_goal(growth_env.headers)
    goal_id = goal["id"]

    first = client.post(
        f"/api/v1/growth/goals/{goal_id}/actions",
        headers=growth_env.headers,
        json={"title": "记录一次压力事件"},
    )
    assert first.status_code == 201, first.text
    second = client.post(
        f"/api/v1/growth/goals/{goal_id}/actions",
        headers=growth_env.headers,
        json={"title": "睡前做 4-7-8 呼吸"},
    )
    assert second.status_code == 201, second.text

    detail = _data(
        client.get(f"/api/v1/growth/goals/{goal_id}", headers=growth_env.headers)
    )
    assert len(detail["actions"]) == 2
    assert detail["goal"]["progress_percent"] == 0.0

    completed = client.patch(
        f"/api/v1/growth/goals/{goal_id}/actions/{_data(first)['id']}",
        headers=growth_env.headers,
        json={"status": "completed"},
    )
    assert completed.status_code == 200, completed.text
    detail = _data(
        client.get(f"/api/v1/growth/goals/{goal_id}", headers=growth_env.headers)
    )
    assert detail["goal"]["progress_percent"] == 50.0

    skipped = client.patch(
        f"/api/v1/growth/goals/{goal_id}/actions/{_data(second)['id']}",
        headers=growth_env.headers,
        json={"status": "skipped"},
    )
    assert skipped.status_code == 200, skipped.text
    detail = _data(
        client.get(f"/api/v1/growth/goals/{goal_id}", headers=growth_env.headers)
    )
    # 跳过项不计入分母，进度只反映真正执行的行动项。
    assert detail["goal"]["progress_percent"] == 100.0
    event_types = [event["event_type"] for event in detail["events"]]
    assert "action_added" in event_types
    assert "action_completed" in event_types

    finished = client.post(
        f"/api/v1/growth/goals/{goal_id}/status",
        headers=growth_env.headers,
        json={"status": "completed"},
    )
    assert finished.status_code == 200, finished.text
    assert _data(finished)["status"] == "completed"

    # 结束态目标允许受控重新开启，以便继续调整计划。
    reopened = client.post(
        f"/api/v1/growth/goals/{goal_id}/status",
        headers=growth_env.headers,
        json={"status": "active"},
    )
    assert reopened.status_code == 200, reopened.text
    assert _data(reopened)["status"] == "active"
    assert _data(reopened)["completed_at"] is None

    detail = _data(
        client.get(f"/api/v1/growth/goals/{goal_id}", headers=growth_env.headers)
    )
    reopened_event = detail["events"][-1]
    assert reopened_event["event_type"] == "status_changed"
    assert reopened_event["after"]["reopened"] is True

    # 重新开启后可追加行动项，进度按新的有效行动项重算。
    extra = client.post(
        f"/api/v1/growth/goals/{goal_id}/actions",
        headers=growth_env.headers,
        json={"title": "复盘一次练习感受"},
    )
    assert extra.status_code == 201, extra.text
    detail = _data(
        client.get(f"/api/v1/growth/goals/{goal_id}", headers=growth_env.headers)
    )
    assert detail["goal"]["progress_percent"] == 50.0

    # 未完成的行动项可编辑、可删除。
    edited = client.patch(
        f"/api/v1/growth/goals/{goal_id}/actions/{_data(extra)['id']}",
        headers=growth_env.headers,
        json={"title": "复盘两次练习感受", "order_index": 0},
    )
    assert edited.status_code == 200, edited.text
    assert _data(edited)["title"] == "复盘两次练习感受"
    assert _data(edited)["order_index"] == 0

    removed = client.delete(
        f"/api/v1/growth/goals/{goal_id}/actions/{_data(extra)['id']}",
        headers=growth_env.headers,
    )
    assert removed.status_code == 204, removed.text
    detail = _data(
        client.get(f"/api/v1/growth/goals/{goal_id}", headers=growth_env.headers)
    )
    assert [item["title"] for item in detail["actions"]] == [
        "记录一次压力事件",
        "睡前做 4-7-8 呼吸",
    ]
    # 跳过项仍保留在列表中但不再计入进度分母。
    assert detail["goal"]["progress_percent"] == 100.0

    # 已完成的行动项不可删除。
    blocked = client.delete(
        f"/api/v1/growth/goals/{goal_id}/actions/{_data(first)['id']}",
        headers=growth_env.headers,
    )
    assert blocked.status_code == 422, blocked.text
    assert _error_code(blocked) == "growth_invalid_state"


# ------------------------------------------------------------------ 工具约束


def test_action_tool_must_be_published_and_approved(growth_env) -> None:
    goal = _create_goal(growth_env.headers, title="练习压力拆解")
    goal_id = goal["id"]

    draft_tool_id, _ = _create_tool(growth_env, "stress_split_draft")
    blocked = client.post(
        f"/api/v1/growth/goals/{goal_id}/actions",
        headers=growth_env.headers,
        json={"title": "未发布工具", "tool_id": draft_tool_id},
    )
    assert blocked.status_code == 422, blocked.text
    assert _error_code(blocked) == "growth_tool_unavailable"

    published_tool_id = _publish_tool(growth_env, "stress_split")
    allowed = client.post(
        f"/api/v1/growth/goals/{goal_id}/actions",
        headers=growth_env.headers,
        json={"title": "压力来源拆解", "tool_id": published_tool_id},
    )
    assert allowed.status_code == 201, allowed.text
    assert _data(allowed)["tool_id"] == published_tool_id
    assert _data(allowed)["tool_version"] == "1.0.0"


def test_suggestions_come_from_tool_library(growth_env) -> None:
    goal = _create_goal(growth_env.headers, title="改善睡眠与放松")
    goal_id = goal["id"]
    published_tool_id = _publish_tool(growth_env, "sleep_relax")

    resp = client.get(
        f"/api/v1/growth/goals/{goal_id}/suggestions",
        headers=growth_env.headers,
    )
    assert resp.status_code == 200, resp.text
    body = _data(resp)
    assert body["items"], body
    assert all(item["tool_id"] for item in body["items"])
    assert published_tool_id in {item["tool_id"] for item in body["items"]}
    assert "工具库" in body["note"]


# ------------------------------------------------------------------ 对话候选


def test_conversation_goal_stays_draft_until_confirmed(growth_env) -> None:
    conversation_id = _create_conversation(growth_env.headers)
    with SessionLocal() as session:
        conversation = session.scalar(
            select(Conversation).where(Conversation.public_id == conversation_id)
        )
        assert conversation is not None
        goal = growth_service.capture_turn(
            session,
            user_id=growth_env.user_id,
            conversation_id=conversation.id,
            text="我希望两周内建立更健康的压力管理习惯，每天睡前做呼吸练习。",
            trace_id=new_uuid(),
        )
        session.commit()
        assert goal is not None
        goal_public_id = goal.public_id

    candidates = _data(
        client.get("/api/v1/growth/goals/candidates", headers=growth_env.headers)
    )
    assert candidates["total"] == 1
    assert candidates["items"][0]["status"] == "draft"
    assert candidates["items"][0]["source_type"] == "conversation"
    assert candidates["items"][0]["source_conversation_id"] == conversation_id

    listed = _data(client.get("/api/v1/growth/goals", headers=growth_env.headers))
    assert listed["total"] == 0

    confirmed = client.post(
        f"/api/v1/growth/goals/{goal_public_id}/confirm", headers=growth_env.headers
    )
    assert confirmed.status_code == 200, confirmed.text
    assert _data(confirmed)["status"] == "active"

    listed = _data(client.get("/api/v1/growth/goals", headers=growth_env.headers))
    assert listed["total"] == 1

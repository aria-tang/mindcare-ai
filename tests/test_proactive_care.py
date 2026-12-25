"""阶段 10 集成测试：主动关怀计划、调度、触发前复核与站内通知。

覆盖验收点：
  - 未授权用户无法启用关怀、无法创建计划，直接排期也不会投递；
  - 撤销授权后，已排队任务在投递前被拦截（cancelled/suppressed，不产生通知）；
  - 计划暂停后不再产生新任务，已有排队任务被取消；
  - 同一情境事件（相同 event_key）只发送一次；冷却期内不重复打扰；
  - 限频（每日上限 + 最小间隔）生效，超限任务留下抑制原因；
  - Safety 判定优先于普通关怀：普通关怀被抑制，只发通用支持提示；
  - 通知内容隐私安全（不含用户原文、症状/诊断词与内部风险等级）；
  - 调度器重复执行与崩溃恢复（任务卡在 running）都不重复发送；
  - 退订撤回授权并立即阻断排队任务；通知已读链路与跨用户 404。

只需要 MySQL；服务不可用时整体跳过。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from apps.api.main import app
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text

from mindcare.infrastructure.db.session import SessionLocal, engine
from mindcare.modules.care.application import service as care_service
from mindcare.modules.care.domain import policy
from mindcare.modules.care.domain.enums import CareTaskStatus
from mindcare.modules.care.infrastructure.models import (
    CareFeedback,
    CareInteraction,
    CarePlan,
    CarePreference,
    CareTask,
)
from mindcare.modules.consent.application import service as consent_service
from mindcare.modules.consent.domain.enums import ConsentAction, ConsentType
from mindcare.modules.identity.infrastructure.models import User, UserIdentity
from mindcare.modules.notification.infrastructure.models import (
    Notification,
    NotificationPreference,
)
from mindcare.modules.safety.infrastructure.models import SafetyAssessment
from mindcare.shared.utils.ids import new_uuid

TZ_NAME = "Asia/Shanghai"


def _db_ready() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001
        return False


pytestmark = pytest.mark.skipif(not _db_ready(), reason="MySQL 未就绪，跳过主动关怀集成测试")

client = TestClient(app)


def _data(resp) -> dict:
    body = resp.json()
    assert "meta" in body, body
    return body.get("data")


def _error_code(resp) -> str:
    body = resp.json()
    return (body.get("error") or {}).get("code") or body.get("detail", {}).get("code", "")


@dataclass
class CareEnv:
    headers: dict[str, str]
    user_id: int
    identifier: str


@pytest.fixture
def care_env():
    identifier = f"137{new_uuid()[-12:].replace('-', '')[:8]}"
    resp = client.post(
        "/api/v1/auth/register",
        json={"identifier": identifier, "password": "Str0ng!Passw0rd"},
    )
    assert resp.status_code == 201, resp.text
    headers = {"Authorization": f"Bearer {_data(resp)['access_token']}"}
    with SessionLocal() as session:
        identity = session.scalar(select(UserIdentity).where(UserIdentity.identifier == identifier))
        assert identity is not None
        user_id = identity.user_id

    env = CareEnv(headers=headers, user_id=user_id, identifier=identifier)
    yield env

    # 清理：先删关怀与通知数据，再删安全评估与用户（外键顺序）
    with SessionLocal() as session:
        session.execute(delete(CareFeedback).where(CareFeedback.user_id == user_id))
        session.execute(delete(CareInteraction).where(CareInteraction.user_id == user_id))
        session.execute(delete(CareTask).where(CareTask.user_id == user_id))
        session.execute(delete(CarePlan).where(CarePlan.user_id == user_id))
        session.execute(delete(CarePreference).where(CarePreference.user_id == user_id))
        session.execute(delete(Notification).where(Notification.user_id == user_id))
        session.execute(
            delete(NotificationPreference).where(NotificationPreference.user_id == user_id)
        )
        session.execute(delete(SafetyAssessment).where(SafetyAssessment.user_id == user_id))
        user = session.get(User, user_id)
        if user is not None:
            session.delete(user)
        session.commit()


# ------------------------------------------------------------------ 辅助


def _grant_consent(headers: dict[str, str]) -> None:
    resp = client.post(
        "/api/v1/consents",
        headers=headers,
        json={"consent_type": "proactive_care", "action": "grant"},
    )
    assert resp.status_code == 201, resp.text


def _withdraw_consent(headers: dict[str, str]) -> None:
    resp = client.post(
        "/api/v1/consents",
        headers=headers,
        json={"consent_type": "proactive_care", "action": "withdraw"},
    )
    assert resp.status_code == 201, resp.text


def _enable_care(headers: dict[str, str], **overrides) -> dict:
    payload = {
        "enabled": True,
        "min_interval_hours": 0,
        "daily_limit": 5,
        "weekly_limit": 20,
        "quiet_hours_start": "00:00",
        "quiet_hours_end": "00:00",
        **overrides,
    }
    resp = client.patch("/api/v1/care/preferences", headers=headers, json=payload)
    assert resp.status_code == 200, resp.text
    return _data(resp)


def _ready(headers: dict[str, str], **overrides) -> dict:
    _grant_consent(headers)
    return _enable_care(headers, **overrides)


def _slot_of(at_utc: datetime) -> tuple[str, int]:
    local = at_utc.replace(tzinfo=UTC).astimezone(ZoneInfo(TZ_NAME))
    return local.strftime("%H:%M"), local.isoweekday()


def _create_scheduled_plan(headers: dict[str, str], at_utc: datetime, **overrides):
    clock, weekday = _slot_of(at_utc)
    payload = {
        "name": "晚间小练习提醒",
        "trigger_type": "scheduled",
        "times": [clock],
        "weekdays": [weekday],
        "timezone": TZ_NAME,
        **overrides,
    }
    resp = client.post("/api/v1/care/plans", headers=headers, json=payload)
    assert resp.status_code == 201, resp.text
    return _data(resp)


def _create_context_plan(headers: dict[str, str], event: str = "practice_missed"):
    resp = client.post(
        "/api/v1/care/plans",
        headers=headers,
        json={
            "name": "练习中断关怀",
            "trigger_type": "contextual",
            "event": event,
            "cooldown_hours": 24,
        },
    )
    assert resp.status_code == 201, resp.text
    return _data(resp)


def _dispatch(at_utc: datetime) -> dict[str, int]:
    with SessionLocal() as session:
        stats = care_service.dispatch_due(session, now=at_utc)
        session.commit()
    return stats


def _materialize(at_utc: datetime) -> int:
    with SessionLocal() as session:
        created = care_service.materialize_plan_tasks(session, now=at_utc)
        session.commit()
    return created


def _tasks(user_id: int) -> list[CareTask]:
    with SessionLocal() as session:
        return list(
            session.scalars(
                select(CareTask).where(CareTask.user_id == user_id).order_by(CareTask.id.asc())
            ).all()
        )


def _notifications(headers: dict[str, str]) -> list[dict]:
    resp = client.get("/api/v1/notifications?limit=50", headers=headers)
    assert resp.status_code == 200, resp.text
    return _data(resp)["items"]


def _add_safety_assessment(user_id: int, *, risk_level: str, result: str) -> None:
    with SessionLocal() as session:
        session.add(
            SafetyAssessment(
                user_id=user_id,
                source_type="user_input",
                policy_version="safety-policy-test",
                assessment_result=result,
                risk_level=risk_level,
                decision_source="rule",
                assessed_at=datetime.now(UTC).replace(tzinfo=None),
            )
        )
        session.commit()


# ------------------------------------------------------------------ 授权门禁


def test_unauthorized_user_cannot_enable_or_schedule(care_env: CareEnv) -> None:
    resp = client.patch(
        "/api/v1/care/preferences", headers=care_env.headers, json={"enabled": True}
    )
    assert resp.status_code == 422
    assert _error_code(resp) == "care_consent_required"

    resp = client.post(
        "/api/v1/care/plans",
        headers=care_env.headers,
        json={
            "name": "未授权计划",
            "trigger_type": "scheduled",
            "times": ["09:00"],
        },
    )
    assert resp.status_code == 422
    assert _error_code(resp) == "care_consent_required"
    assert _notifications(care_env.headers) == []


def test_pending_task_blocked_when_consent_already_withdrawn(
    care_env: CareEnv,
) -> None:
    """授权已撤回但任务仍在队列（例如钩子未生效的历史数据），投递前必须拦截。"""
    _ready(care_env.headers)
    at = datetime.now(UTC).replace(tzinfo=None, microsecond=0) + timedelta(minutes=2)
    _create_scheduled_plan(care_env.headers, at)
    assert _materialize(at) == 1

    # 直接追加撤回记录（绕过 API 钩子），模拟「排队后撤销授权」的窗口。
    with SessionLocal() as session:
        user = session.get(User, care_env.user_id)
        consent_service.record(
            session,
            user,
            consent_type=ConsentType.PROACTIVE_CARE,
            action=ConsentAction.WITHDRAW,
        )
        session.commit()

    stats = _dispatch(at)
    assert stats["sent"] == 0
    tasks = _tasks(care_env.user_id)
    assert len(tasks) == 1
    assert tasks[0].status.value == "suppressed"
    assert tasks[0].suppression_reason == "consent_revoked"
    assert _notifications(care_env.headers) == []


def test_withdraw_consent_cancels_queued_tasks(care_env: CareEnv) -> None:
    _ready(care_env.headers)
    at = datetime.now(UTC).replace(tzinfo=None, microsecond=0) + timedelta(minutes=2)
    plan = _create_scheduled_plan(care_env.headers, at)
    assert _materialize(at) == 1

    _withdraw_consent(care_env.headers)

    overview = _data(client.get("/api/v1/care/overview", headers=care_env.headers))
    assert overview["consent"]["status"] == "revoked"
    assert overview["plans"]["active"] == 0

    tasks = _tasks(care_env.user_id)
    assert all(task.status.value == "cancelled" for task in tasks)
    assert all(task.suppression_reason == "consent_revoked" for task in tasks)

    stats = _dispatch(at)
    assert stats["sent"] == 0
    assert _notifications(care_env.headers) == []

    plan_detail = _data(client.get(f"/api/v1/care/plans/{plan['id']}", headers=care_env.headers))
    assert plan_detail["status"] == "paused"


# ------------------------------------------------------------------ 计划状态


def test_paused_plan_does_not_trigger(care_env: CareEnv) -> None:
    _ready(care_env.headers)
    at = datetime.now(UTC).replace(tzinfo=None, microsecond=0) + timedelta(minutes=2)
    plan = _create_scheduled_plan(care_env.headers, at)
    assert _materialize(at) == 1

    paused = client.post(f"/api/v1/care/plans/{plan['id']}/pause", headers=care_env.headers)
    assert paused.status_code == 200, paused.text
    assert _data(paused)["status"] == "paused"
    assert all(task.status.value == "cancelled" for task in _tasks(care_env.user_id))

    stats = _dispatch(at)
    assert stats["materialized"] == 0
    assert stats["sent"] == 0
    assert _notifications(care_env.headers) == []

    resumed = client.post(f"/api/v1/care/plans/{plan['id']}/resume", headers=care_env.headers)
    assert resumed.status_code == 200, resumed.text
    assert _data(resumed)["status"] == "active"


# ------------------------------------------------------------------ 情境事件与去重


def test_same_event_is_sent_once(care_env: CareEnv) -> None:
    _ready(care_env.headers)
    _create_context_plan(care_env.headers)
    payload = {"event_type": "practice_missed", "event_key": "evt-0001"}

    first = client.post("/api/v1/care/events", headers=care_env.headers, json=payload)
    assert first.status_code == 202, first.text
    assert _data(first)["scheduled_tasks"] == 1

    second = client.post("/api/v1/care/events", headers=care_env.headers, json=payload)
    assert second.status_code == 202, second.text
    assert _data(second)["scheduled_tasks"] == 1

    assert len(_tasks(care_env.user_id)) == 1

    at = datetime.now(UTC).replace(tzinfo=None, microsecond=0) + timedelta(seconds=1)
    stats = _dispatch(at)
    assert stats["sent"] == 1

    repeated = _dispatch(at + timedelta(minutes=1))
    assert repeated["sent"] == 0

    items = _notifications(care_env.headers)
    assert len(items) == 1
    assert items[0]["type"] == "care_reminder"

    # 冷却期内即使换 event_key 也不重复打扰，只留抑制记录
    third = client.post(
        "/api/v1/care/events",
        headers=care_env.headers,
        json={"event_type": "practice_missed", "event_key": "evt-0002"},
    )
    assert third.status_code == 202, third.text
    assert _data(third)["scheduled_tasks"] == 0
    assert len(_tasks(care_env.user_id)) == 1


# ------------------------------------------------------------------ 频控与静默


def test_daily_rate_limit_is_enforced(care_env: CareEnv) -> None:
    _ready(care_env.headers, daily_limit=2, min_interval_hours=0)
    at = datetime.now(UTC).replace(tzinfo=None, microsecond=0) + timedelta(minutes=2)
    for index in range(3):
        _create_scheduled_plan(care_env.headers, at, name=f"限频计划 {index}")

    stats = _dispatch(at)
    assert stats["sent"] == 2
    assert stats["suppressed"] == 1

    suppressed = [task for task in _tasks(care_env.user_id) if task.status.value == "suppressed"]
    assert len(suppressed) == 1
    assert suppressed[0].suppression_reason == "rate_limited"
    assert len(_notifications(care_env.headers)) == 2


def test_min_interval_is_enforced(care_env: CareEnv) -> None:
    _ready(care_env.headers, daily_limit=5, min_interval_hours=4)
    at = datetime.now(UTC).replace(tzinfo=None, microsecond=0) + timedelta(minutes=2)
    _create_scheduled_plan(care_env.headers, at, name="间隔计划 A")
    _create_scheduled_plan(care_env.headers, at, name="间隔计划 B")

    stats = _dispatch(at)
    assert stats["sent"] == 1
    assert stats["suppressed"] == 1
    assert len(_notifications(care_env.headers)) == 1


def test_quiet_hours_defer_instead_of_dropping(care_env: CareEnv) -> None:
    at = datetime.now(UTC).replace(tzinfo=None, microsecond=0) + timedelta(minutes=2)
    local = at.replace(tzinfo=UTC).astimezone(ZoneInfo(TZ_NAME))
    start = (local - timedelta(hours=1)).strftime("%H:%M")
    end = (local + timedelta(hours=1)).strftime("%H:%M")
    _ready(
        care_env.headers,
        quiet_hours_start=start,
        quiet_hours_end=end,
    )
    _create_scheduled_plan(care_env.headers, at)

    stats = _dispatch(at)
    assert stats["deferred"] == 1
    assert stats["sent"] == 0
    assert _notifications(care_env.headers) == []

    tasks = _tasks(care_env.user_id)
    assert len(tasks) == 1
    assert tasks[0].status.value == "scheduled"
    assert tasks[0].scheduled_at_utc > at
    assert tasks[0].attempt_count == 1


# ------------------------------------------------------------------ Safety 优先


def test_safety_priority_blocks_regular_care(care_env: CareEnv) -> None:
    _ready(care_env.headers)
    at = datetime.now(UTC).replace(tzinfo=None, microsecond=0) + timedelta(minutes=2)
    _create_scheduled_plan(care_env.headers, at)
    _add_safety_assessment(care_env.user_id, risk_level="S3", result="restrict")

    stats = _dispatch(at)
    assert stats["sent"] == 0
    assert stats["suppressed"] == 1

    tasks = _tasks(care_env.user_id)
    assert tasks[0].suppression_reason == "safety_priority"

    items = _notifications(care_env.headers)
    assert len(items) == 1
    assert items[0]["type"] == "care_safety_support"

    # 同类支持提示按日去重，不因重复调度而刷屏
    _dispatch(at + timedelta(minutes=5))
    assert len(_notifications(care_env.headers)) == 1


# ------------------------------------------------------------------ 隐私


def test_notification_content_is_privacy_safe(care_env: CareEnv) -> None:
    _ready(care_env.headers)
    at = datetime.now(UTC).replace(tzinfo=None, microsecond=0) + timedelta(minutes=2)
    _create_scheduled_plan(care_env.headers, at, name="敏感名不该进入正文")
    assert _dispatch(at)["sent"] == 1

    items = _notifications(care_env.headers)
    assert len(items) == 1
    item = items[0]
    for field in (item["title"], item["body"] or "", (item["payload"] or {}).get("preview", "")):
        for term in policy.PROHIBITED_TERMS:
            assert term not in field
    assert "敏感名不该进入正文" not in (item["body"] or "")
    assert item["payload"]["preview"] == "你有新的应用内提醒"

    # 跨用户读取统一 404，避免横向探测
    resp = client.get(f"/api/v1/notifications/{new_uuid()}", headers=care_env.headers)
    assert resp.status_code == 404
    resp = client.get(f"/api/v1/care/plans/{new_uuid()}", headers=care_env.headers)
    assert resp.status_code == 404


# ------------------------------------------------------------------ 调度幂等


def test_dispatch_is_restart_safe(care_env: CareEnv) -> None:
    _ready(care_env.headers)
    at = datetime.now(UTC).replace(tzinfo=None, microsecond=0) + timedelta(minutes=2)
    _create_scheduled_plan(care_env.headers, at)

    assert _dispatch(at)["sent"] == 1
    assert _dispatch(at)["sent"] == 0
    assert len(_notifications(care_env.headers)) == 1

    # 模拟「已写通知但未回写状态」的崩溃现场：任务卡在 running
    with SessionLocal() as session:
        task = session.scalar(select(CareTask).where(CareTask.user_id == care_env.user_id))
        task.status = CareTaskStatus.RUNNING
        task.started_at = at - timedelta(hours=1)
        task.attempt_count = 1
        task.completed_at = None
        session.commit()

    stats = _dispatch(at + timedelta(minutes=30))
    assert stats["reconciled"] == 1
    assert stats["sent"] == 1
    # 通知按任务去重键幂等：恢复后不产生第二条通知
    assert len(_notifications(care_env.headers)) == 1

    tasks = _tasks(care_env.user_id)
    assert tasks[0].status.value == "sent"


# ------------------------------------------------------------------ 反馈与已读


def test_unsubscribe_withdraws_consent_and_blocks(care_env: CareEnv) -> None:
    _ready(care_env.headers)
    at = datetime.now(UTC).replace(tzinfo=None, microsecond=0) + timedelta(minutes=2)
    _create_scheduled_plan(care_env.headers, at)
    assert _dispatch(at)["sent"] == 1

    task_id = _data(client.get("/api/v1/care/tasks", headers=care_env.headers))["items"][0]["id"]
    resp = client.post(
        f"/api/v1/care/tasks/{task_id}/feedback",
        headers=care_env.headers,
        json={"action": "unsubscribe", "reason_code": "too_frequent"},
    )
    assert resp.status_code == 200, resp.text
    assert _data(resp)["action"] == "unsubscribe"

    overview = _data(client.get("/api/v1/care/overview", headers=care_env.headers))
    assert overview["consent"]["status"] == "revoked"
    assert overview["preferences"]["enabled"] is True  # 启停开关不被后台静默改写

    # 之后的定时计划不再产生任务，恢复计划需重新授权
    plan_id = _data(client.get("/api/v1/care/plans", headers=care_env.headers))["items"][0]["id"]
    at2 = at + timedelta(days=1)
    resume = client.post(f"/api/v1/care/plans/{plan_id}/resume", headers=care_env.headers)
    assert resume.status_code == 422
    assert _error_code(resume) == "care_consent_required"

    # dispatch 是全局批处理，其他用户的任务也会被计入；这里只看本用户不再新增任务
    _dispatch(at2)
    assert len(_notifications(care_env.headers)) == 1


def test_notification_read_flow(care_env: CareEnv) -> None:
    _ready(care_env.headers)
    at = datetime.now(UTC).replace(tzinfo=None, microsecond=0) + timedelta(minutes=2)
    _create_scheduled_plan(care_env.headers, at)
    assert _dispatch(at)["sent"] == 1

    count = _data(client.get("/api/v1/notifications/unread-count", headers=care_env.headers))
    assert count["unread"] == 1

    notification_id = _notifications(care_env.headers)[0]["id"]
    read = client.post(f"/api/v1/notifications/{notification_id}/read", headers=care_env.headers)
    assert read.status_code == 200, read.text
    assert _data(read)["status"] == "read"

    count = _data(client.get("/api/v1/notifications/unread-count", headers=care_env.headers))
    assert count["unread"] == 0

    unread_only = _data(
        client.get("/api/v1/notifications?unread_only=true", headers=care_env.headers)
    )
    assert unread_only["items"] == []

    read_all = client.post("/api/v1/notifications/read-all", headers=care_env.headers)
    assert read_all.status_code == 200
    assert _data(read_all)["updated"] == 0


# ------------------------------------------------------------------ 参数校验


def test_preferences_and_plan_validation(care_env: CareEnv) -> None:
    _ready(care_env.headers)

    bad_tz = client.patch(
        "/api/v1/care/preferences",
        headers=care_env.headers,
        json={"timezone": "Mars/Base"},
    )
    assert bad_tz.status_code == 422
    assert _error_code(bad_tz) == "care_preference_invalid"

    bad_clock = client.patch(
        "/api/v1/care/preferences",
        headers=care_env.headers,
        json={"quiet_hours_start": "9:0"},
    )
    assert bad_clock.status_code == 422
    assert _error_code(bad_clock) == "care_preference_invalid"

    bad_time = client.post(
        "/api/v1/care/plans",
        headers=care_env.headers,
        json={"name": "格式错误", "trigger_type": "scheduled", "times": ["9:00"]},
    )
    assert bad_time.status_code == 422
    assert _error_code(bad_time) == "care_plan_invalid"

    bad_event = client.post(
        "/api/v1/care/plans",
        headers=care_env.headers,
        json={"name": "未知事件", "trigger_type": "contextual", "event": "unknown"},
    )
    assert bad_event.status_code == 422
    assert _error_code(bad_event) == "care_plan_invalid"

    missing_key = client.post(
        "/api/v1/care/events",
        headers=care_env.headers,
        json={"event_type": "practice_missed", "event_key": ""},
    )
    assert missing_key.status_code in (422, 404)

    external = client.patch(
        "/api/v1/notification-preferences",
        headers=care_env.headers,
        json={"email_enabled": True},
    )
    assert external.status_code == 422
    assert _error_code(external) == "notification_channel_unavailable"

    prefs = _data(client.get("/api/v1/notification-preferences", headers=care_env.headers))
    assert prefs["in_app_enabled"] is True
    assert prefs["email_enabled"] is False

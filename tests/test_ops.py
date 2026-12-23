"""阶段 7 运维可观测性测试：/readyz 就绪探针与 /metrics 指标。

`/health` 的存活语义已有 test_smoke.py 覆盖，这里只覆盖阶段 7 新增的两处：
  1. 就绪探针在关键依赖失败时返回 503，并如实上报各依赖状态；
  2. 指标端点输出 Prometheus 文本格式，且不被统一响应封装包裹。
"""

from __future__ import annotations

import pytest
from apps.api.main import app
from fastapi.testclient import TestClient
from sqlalchemy import text

from mindcare.core import metrics, readiness
from mindcare.infrastructure.db.session import engine

client = TestClient(app)


def _db_ready() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001
        return False


requires_db = pytest.mark.skipif(not _db_ready(), reason="MySQL 未就绪，跳过就绪探针测试")


# ------------------------------------------------------------------ 指标


def test_metrics_render_exposes_expected_series() -> None:
    metrics.reset()
    metrics.observe_request("get", "/api/v1/me", 200, 12.5)
    metrics.observe_request("GET", "/api/v1/me", 500, 240.0)
    metrics.set_dependency_up("mysql", True)
    metrics.set_dependency_up("redis", False)

    payload = metrics.render(app_env="test", version="0.1.0")

    assert 'mindcare_api_requests_total{method="GET",path="/api/v1/me",status="200"} 1' in payload
    assert 'mindcare_api_requests_total{method="GET",path="/api/v1/me",status="500"} 1' in payload
    # 两个请求都落在 500ms 桶内
    assert 'mindcare_api_request_duration_ms_bucket{method="GET",path="/api/v1/me",le="500"} 2' in payload
    assert 'mindcare_api_request_duration_ms_count{method="GET",path="/api/v1/me"} 2' in payload
    assert 'mindcare_dependency_up{dependency="mysql"} 1' in payload
    assert 'mindcare_dependency_up{dependency="redis"} 0' in payload
    assert 'mindcare_build_info{app_env="test",version="0.1.0"} 1' in payload
    metrics.reset()


def test_metrics_endpoint_is_plain_text_and_not_enveloped() -> None:
    metrics.reset()
    client.get("/health")  # 产生一条 /health 请求计数
    resp = client.get("/metrics")

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain")
    body = resp.text
    assert '"meta"' not in body, "指标端点不应被统一响应封装包裹"
    assert "mindcare_api_requests_total" in body
    assert 'mindcare_api_requests_total{method="GET",path="/health",status="200"}' in body
    metrics.reset()


# ------------------------------------------------------------------ 就绪探针


def test_readyz_reports_degraded_when_critical_dependency_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _broken() -> readiness.DependencyCheck:
        return readiness.DependencyCheck("mysql", False, "OperationalError")

    monkeypatch.setattr(readiness, "check_mysql", _broken)

    resp = client.get("/readyz")
    assert resp.status_code == 503, resp.text
    body = resp.json()
    assert body["status"] == "degraded"
    assert body["checks"]["mysql"] == {"ok": False, "detail": "OperationalError"}
    assert "meta" not in body, "就绪探针不应被统一响应封装"
    metrics.reset()


def test_readyz_ignores_non_critical_dependency(monkeypatch: pytest.MonkeyPatch) -> None:
    """MinIO/Milvus 不可用只降级 RAG，不应让整个服务不就绪。"""

    def _up() -> readiness.DependencyCheck:
        return readiness.DependencyCheck("mysql", True, "select_ok")

    def _cache_up() -> readiness.DependencyCheck:
        return readiness.DependencyCheck("redis", True, "ping_ok")

    def _down(name: str):
        def _check() -> readiness.DependencyCheck:
            return readiness.DependencyCheck(name, False, "tcp_unreachable")

        return _check

    monkeypatch.setattr(readiness, "check_mysql", _up)
    monkeypatch.setattr(readiness, "check_redis", _cache_up)
    monkeypatch.setattr(readiness, "check_minio", _down("minio"))
    monkeypatch.setattr(readiness, "check_milvus", _down("milvus"))

    resp = client.get("/readyz")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "ok"
    assert body["checks"]["minio"]["ok"] is False
    assert body["checks"]["milvus"]["ok"] is False
    metrics.reset()


@requires_db
def test_readyz_ok_with_local_infrastructure() -> None:
    resp = client.get("/readyz")
    body = resp.json()
    if not body["checks"]["redis"]["ok"]:
        pytest.skip("Redis 未就绪，跳过就地验证")
    assert resp.status_code == 200, resp.text
    assert body["checks"]["mysql"]["ok"] is True
    metrics.reset()

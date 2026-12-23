"""进程内轻量指标（Prometheus 文本格式，无第三方依赖）。

阶段 7「日志与监控补齐」的最小落地：
  - 请求量 / 状态码：`mindcare_api_requests_total{method,path,status}`
  - 请求耗时直方图：`mindcare_api_request_duration_ms_bucket{le}` / `_sum` / `_count`
  - 依赖就绪状态：`mindcare_dependency_up{dependency}`（由 /readyz 刷新）
  - 运行信息：`mindcare_build_info{app_env,version}`

设计取舍：单进程内存聚合，进程重启即清零；多副本部署时应由各副本分别抓取后
在监控侧聚合，不追求跨进程一致性。标签做基数保护（`_MAX_SERIES`），避免
带路径参数的 URL 造成序列爆炸。
"""

from __future__ import annotations

import time
from collections import defaultdict

from starlette.types import ASGIApp, Message, Receive, Scope, Send

_MAX_SERIES = 500
_LATENCY_BUCKETS_MS = (50.0, 100.0, 200.0, 500.0, 1000.0, 3000.0, 10000.0)

# (method, path, status) -> 次数
_requests: dict[tuple[str, str, str], int] = defaultdict(int)
# (method, path) -> 各桶累计次数
_latency_buckets: dict[tuple[str, str], list[int]] = {}
# (method, path) -> (总耗时毫秒, 次数)
_latency_totals: dict[tuple[str, str], list[float]] = {}
# dependency -> 0/1
_dependency_up: dict[str, int] = {}


def _guard_series(key) -> bool:
    """标签基数保护：超出上限时归入 __overflow__。"""
    return len(_requests) + len(_latency_buckets) < _MAX_SERIES


def observe_request(method: str, path: str, status: int, duration_ms: float) -> None:
    method = method.upper()
    if not _guard_series((method, path, status)):
        path = "__overflow__"
    _requests[(method, path, str(status))] += 1

    bucket_key = (method, path)
    buckets = _latency_buckets.setdefault(bucket_key, [0] * len(_LATENCY_BUCKETS_MS))
    for index, bound in enumerate(_LATENCY_BUCKETS_MS):
        if duration_ms <= bound:
            buckets[index] += 1
    totals = _latency_totals.setdefault(bucket_key, [0.0, 0.0])
    totals[0] += duration_ms
    totals[1] += 1


def set_dependency_up(name: str, up: bool) -> None:
    _dependency_up[name] = 1 if up else 0


def reset() -> None:
    """测试用：清空所有序列。"""
    _requests.clear()
    _latency_buckets.clear()
    _latency_totals.clear()
    _dependency_up.clear()


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def render(*, app_env: str, version: str) -> str:
    """渲染 Prometheus 文本格式（按序列名排序，便于 diff）。"""
    lines: list[str] = [
        "# HELP mindcare_api_requests_total HTTP 请求总数",
        "# TYPE mindcare_api_requests_total counter",
    ]
    for (method, path, status), count in sorted(_requests.items()):
        lines.append(
            f'mindcare_api_requests_total{{method="{_escape(method)}",'
            f'path="{_escape(path)}",status="{status}"}} {count}'
        )

    lines.extend(
        [
            "# HELP mindcare_api_request_duration_ms HTTP 请求耗时（毫秒）",
            "# TYPE mindcare_api_request_duration_ms histogram",
        ]
    )
    for (method, path), buckets in sorted(_latency_buckets.items()):
        for bound, cumulative in zip(_LATENCY_BUCKETS_MS, buckets, strict=True):
            lines.append(
                f'mindcare_api_request_duration_ms_bucket{{method="{_escape(method)}",'
                f'path="{_escape(path)}",le="{bound:g}"}} {cumulative}'
            )
        total_ms, sample_count = _latency_totals[(method, path)]
        lines.append(
            f'mindcare_api_request_duration_ms_sum{{method="{_escape(method)}",'
            f'path="{_escape(path)}"}} {total_ms:.3f}'
        )
        lines.append(
            f'mindcare_api_request_duration_ms_count{{method="{_escape(method)}",'
            f'path="{_escape(path)}"}} {int(sample_count)}'
        )

    lines.extend(
        [
            "# HELP mindcare_dependency_up 依赖就绪状态（1=可用，0=不可用）",
            "# TYPE mindcare_dependency_up gauge",
        ]
    )
    for name, value in sorted(_dependency_up.items()):
        lines.append(f'mindcare_dependency_up{{dependency="{_escape(name)}"}} {value}')

    lines.extend(
        [
            "# HELP mindcare_build_info 构建信息（恒为 1）",
            "# TYPE mindcare_build_info gauge",
            f'mindcare_build_info{{app_env="{_escape(app_env)}",version="{_escape(version)}"}} 1',
        ]
    )
    return "\n".join(lines) + "\n"


class MetricsMiddleware:
    """统计请求量与耗时；标签使用路由模板优先，避免路径参数造成基数爆炸。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        status_holder = {"status": 500}

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                status_holder["status"] = int(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            path = _route_path(scope)
            observe_request(
                scope.get("method", "GET"),
                path,
                status_holder["status"],
                (time.perf_counter() - started) * 1000,
            )


def _route_path(scope: Scope) -> str:
    route = scope.get("route")
    path = getattr(route, "path", None)
    if path:
        return str(path)
    raw = scope.get("path", "")
    # 未匹配到路由（404）时按前缀归并，避免记录任意扫描路径
    return raw if len(raw) <= 64 else raw[:64]

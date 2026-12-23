"""统一响应封装与 request_id 中间件（ADR-008 / V2.3 §13.x 响应契约）。

契约：
  成功  { "data": <业务体>, "meta": {"request_id": str, "served_at": ISO8601Z} }
  失败  { "error": {"code", "message", "details", "retryable"}, "meta": {...} }

仅对 `/api/` 下的 `application/json` 响应封装；SSE（text/event-stream）、204、
文档与健康检查路径原样透传，避免破坏流式响应。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from starlette.types import ASGIApp, Message, Receive, Scope, Send

_ENVELOPE_PREFIX = "/api/"
_EXEMPT_PATHS = frozenset(
    {"/health", "/healthz", "/readyz", "/metrics", "/openapi.json", "/docs", "/redoc"}
)

_DEFAULT_CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    413: "payload_too_large",
    422: "validation_error",
    429: "rate_limited",
    500: "internal_error",
    503: "service_unavailable",
}


def _served_at() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _header(headers: list[tuple[bytes, bytes]], name: bytes) -> str | None:
    for key, value in headers:
        if key.lower() == name:
            return value.decode("latin-1")
    return None


def _error_body(payload: Any, status_code: int) -> dict[str, Any]:
    fallback_code = _DEFAULT_CODES.get(status_code, "error")
    retryable_default = status_code >= 500 or status_code == 429

    detail = payload.get("detail") if isinstance(payload, dict) else None
    if isinstance(detail, list):  # Pydantic 请求体校验失败
        return {
            "code": "validation_error",
            "message": "请求参数校验失败",
            "details": detail,
            "retryable": False,
        }
    if isinstance(detail, dict):
        return {
            "code": str(detail.get("code") or fallback_code),
            "message": str(detail.get("message") or fallback_code),
            "details": detail.get("details"),
            "retryable": bool(detail.get("retryable", retryable_default)),
        }
    return {
        "code": fallback_code,
        "message": str(detail) if detail else fallback_code,
        "details": None,
        "retryable": retryable_default,
    }


class RequestIdMiddleware:
    """生成或透传 request_id，写入 scope.state 与 X-Request-ID 响应头。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = _header(scope.get("headers", []), b"x-request-id")
        request_id = (incoming or "").strip()[:64] or str(uuid4())
        scope.setdefault("state", {})["request_id"] = request_id

        async def send_with_header(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.append((b"x-request-id", request_id.encode("latin-1")))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_header)


class ResponseEnvelopeMiddleware:
    """把 JSON 响应包装成统一 {data|error, meta} 结构。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self._enabled(scope):
            await self.app(scope, receive, send)
            return

        request_id = scope.get("state", {}).get("request_id") or str(uuid4())
        start: Message | None = None
        chunks: list[bytes] = []
        passthrough = False

        async def send_wrapper(message: Message) -> None:
            nonlocal start, passthrough
            if message["type"] == "http.response.start":
                content_type = _header(message.get("headers", []), b"content-type") or ""
                passthrough = (
                    message["status"] == 204
                    or not content_type.lower().startswith("application/json")
                )
                if passthrough:
                    await send(message)
                else:
                    start = message
                return
            if message["type"] == "http.response.body":
                if passthrough:
                    await send(message)
                    return
                chunks.append(message.get("body", b""))
                if message.get("more_body"):
                    return
                await self._emit(start, b"".join(chunks), request_id, send)
                return
            await send(message)

        await self.app(scope, receive, send_wrapper)

    @staticmethod
    def _enabled(scope: Scope) -> bool:
        path = scope.get("path", "")
        return path.startswith(_ENVELOPE_PREFIX) and path not in _EXEMPT_PATHS

    @staticmethod
    async def _emit(start: Message | None, body: bytes, request_id: str, send: Send) -> None:
        meta = {"request_id": request_id, "served_at": _served_at()}
        status_code = int(start["status"]) if start else 200
        headers = [item for item in (start or {}).get("headers", []) if item[0].lower() != b"content-length"]

        try:
            payload = json.loads(body) if body else None
        except json.JSONDecodeError:
            payload = None

        if payload is None and body:
            # 非 JSON 内容无法封装，按原样返回
            headers.append((b"content-length", str(len(body)).encode("latin-1")))
            await send({"type": "http.response.start", "status": status_code, "headers": headers})
            await send({"type": "http.response.body", "body": body})
            return

        if status_code >= 400:
            envelope: dict[str, Any] = {"error": _error_body(payload, status_code), "meta": meta}
        else:
            envelope = {"data": payload, "meta": meta}

        new_body = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
        headers.append((b"content-length", str(len(new_body)).encode("latin-1")))
        await send({"type": "http.response.start", "status": status_code, "headers": headers})
        await send({"type": "http.response.body", "body": new_body})

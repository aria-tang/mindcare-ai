"""SSE 事件序列化（V2.3 §17.7）。

每个事件：
  id: {sequence}
  event: {event_type}
  data: {"event_id","sequence","execution_id","occurred_at", ...业务字段}

`id` 与 payload.sequence 一致，客户端可用 `Last-Event-ID` 或 `after_sequence` 恢复。
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def format_event(
    *,
    sequence: int,
    event_type: str,
    execution_public_id: str,
    payload: dict[str, Any] | None = None,
    occurred_at: datetime | None = None,
) -> str:
    body: dict[str, Any] = {
        "event_id": str(sequence),
        "sequence": sequence,
        "execution_id": execution_public_id,
        "occurred_at": (occurred_at.isoformat(timespec="milliseconds") + "Z")
        if occurred_at is not None
        else None,
    }
    if payload:
        body.update(payload)
    data = json.dumps(body, ensure_ascii=False)
    return f"id: {sequence}\nevent: {event_type}\ndata: {data}\n\n"

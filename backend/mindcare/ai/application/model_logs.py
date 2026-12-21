"""模型调用记录落库（供 Worker 侧在生成成功/失败后调用）。"""

from __future__ import annotations

from sqlalchemy.orm import Session

from mindcare.ai.gateway import ModelCallRecord
from mindcare.ai.infrastructure.models import ModelCallLog


def record_model_call(
    session: Session,
    record: ModelCallRecord,
    *,
    user_id: int | None = None,
    conversation_id: int | None = None,
    execution_id: int | None = None,
    trace_id: str | None = None,
) -> ModelCallLog:
    row = ModelCallLog(
        user_id=user_id,
        conversation_id=conversation_id,
        agent_execution_id=execution_id,
        provider=record.provider,
        model_name=record.model_name,
        model_version=record.model_version,
        model_profile=record.profile,
        prompt_code=record.prompt_code,
        prompt_version=record.prompt_version,
        status=record.status,
        error_code=record.error_code,
        attempt_count=record.attempt_count,
        latency_ms=record.latency_ms,
        token_input=record.token_input,
        token_output=record.token_output,
        trace_id=trace_id,
    )
    session.add(row)
    session.flush()
    return row

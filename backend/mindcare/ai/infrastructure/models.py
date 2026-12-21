"""模型调用日志 ORM（V2.3 §8.4 `ai.model_call.completed` 的持久化部分）。

只记录元数据：不保存 Prompt 正文、用户消息、模型隐藏推理或密钥。
与业务表的关联列不建外键：日志需在业务记录删除后仍可对账。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Index, Integer, String, func
from sqlalchemy.dialects.mysql import BIGINT, CHAR, DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from mindcare.infrastructure.db.base import Base, IdMixin


class ModelCallLog(IdMixin, Base):
    __tablename__ = "model_call_logs"
    __table_args__ = (
        Index("ix_model_call_logs_status_created", "status", "created_at"),
        Index("ix_model_call_logs_execution", "agent_execution_id"),
    )

    user_id: Mapped[int | None] = mapped_column(BIGINT(unsigned=True), nullable=True)
    conversation_id: Mapped[int | None] = mapped_column(BIGINT(unsigned=True), nullable=True)
    agent_execution_id: Mapped[int | None] = mapped_column(BIGINT(unsigned=True), nullable=True)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    model_version: Mapped[str] = mapped_column(String(64), nullable=False)
    model_profile: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_code: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    token_input: Mapped[int | None] = mapped_column(Integer, nullable=True)
    token_output: Mapped[int | None] = mapped_column(Integer, nullable=True)
    trace_id: Mapped[str | None] = mapped_column(CHAR(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=3), nullable=False, server_default=func.now()
    )

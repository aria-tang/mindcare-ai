"""管理后台治理 ORM（阶段 11）。

三张表：
  - `admin_audit_logs`：追加式安全审计，只增不改；不建到 `admin_users` 的外键，
    避免账号停用/清理后审计断链（对齐 `model_call_logs` 的对账思路）；
  - `admin_config_versions`：模型 Profile / Prompt / Safety 规则的版本库与激活状态；
  - `admin_confirmations`：高危操作二次确认令牌（一次性、短时效、绑定操作人）。

审计与快照只保存元数据，不复制用户私密对话正文或任何凭据（V2.3 §8.3 / §18.1）。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Enum, ForeignKey, Index, String, UniqueConstraint, func
from sqlalchemy.dialects.mysql import BIGINT, CHAR, DATETIME, JSON
from sqlalchemy.orm import Mapped, mapped_column

from mindcare.infrastructure.db.base import Base, IdMixin, TimestampMixin
from mindcare.modules.admin.domain.enums import (
    ActorType,
    AuditResult,
    ConfigStatus,
    ConfigType,
)


def _enum(py_enum: type, name: str) -> Enum:
    return Enum(
        py_enum,
        name=name,
        native_enum=True,
        values_callable=lambda e: [member.value for member in e],
    )


class AdminAuditLog(IdMixin, Base):
    """安全审计日志（追加写，无更新/删除接口）。"""

    __tablename__ = "admin_audit_logs"
    __table_args__ = (
        Index("ix_admin_audit_logs_action_created", "action", "created_at"),
        Index(
            "ix_admin_audit_logs_resource",
            "resource_type",
            "resource_public_id",
            "created_at",
        ),
        Index("ix_admin_audit_logs_actor_created", "actor_admin_id", "created_at"),
        Index("ix_admin_audit_logs_subject_created", "subject_user_id", "created_at"),
    )

    actor_type: Mapped[ActorType] = mapped_column(
        _enum(ActorType, "admin_actor_type"), nullable=False, default=ActorType.ADMIN
    )
    # 不建外键：保留账号停用/删除后的审计可追溯性
    actor_admin_id: Mapped[int | None] = mapped_column(BIGINT(unsigned=True), nullable=True)
    actor_public_id: Mapped[str | None] = mapped_column(CHAR(36), nullable=True)
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_public_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    subject_user_id: Mapped[int | None] = mapped_column(BIGINT(unsigned=True), nullable=True)
    result: Mapped[AuditResult] = mapped_column(
        _enum(AuditResult, "admin_audit_result"),
        nullable=False,
        default=AuditResult.SUCCESS,
    )
    reason_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    before_snapshot: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    after_snapshot: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    trace_id: Mapped[str | None] = mapped_column(CHAR(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=3), nullable=False, server_default=func.now()
    )


class AdminConfigVersion(IdMixin, TimestampMixin, Base):
    """配置版本（模型 / Prompt / Safety 规则），同一键同时最多一个 active。"""

    __tablename__ = "admin_config_versions"
    __table_args__ = (
        UniqueConstraint(
            "config_type", "config_key", "version", name="uq_admin_config_versions_key"
        ),
        Index("ix_admin_config_versions_active", "config_type", "config_key", "status"),
    )

    config_type: Mapped[ConfigType] = mapped_column(
        _enum(ConfigType, "admin_config_type"), nullable=False
    )
    config_key: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[ConfigStatus] = mapped_column(
        _enum(ConfigStatus, "admin_config_status"),
        nullable=False,
        default=ConfigStatus.DRAFT,
    )
    content_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    checksum: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    change_summary: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_by_admin_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True), nullable=True
    )
    activated_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    rollback_of_version: Mapped[str | None] = mapped_column(String(32), nullable=True)


class AdminConfirmation(IdMixin, Base):
    """高危操作二次确认令牌：绑定操作人 / 动作 / 资源 / 载荷摘要，一次性使用。"""

    __tablename__ = "admin_confirmations"
    __table_args__ = (
        Index("ix_admin_confirmations_actor_created", "admin_user_id", "created_at"),
    )

    admin_user_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("admin_users.id", ondelete="CASCADE"),
        nullable=False,
    )
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_public_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DATETIME(fsp=3), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=3), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=3), nullable=False, server_default=func.now()
    )

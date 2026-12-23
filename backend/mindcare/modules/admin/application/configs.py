"""配置版本库：模型 Profile / Prompt / Safety 规则的登记、激活与回滚。

边界（阶段 11）：
  - 版本库是**管理侧权威记录**：谁在何时创建/激活/回滚了哪个版本，全部可追；
  - 运行时装配仍由 `.env`（模型）、文件模板（Prompt）与代码规则（Safety）决定，
    接口同时返回 `runtime` 与 `drift`，避免"后台显示已切换、实际没生效"的假象；
  - 同一 `(config_type, config_key)` 同时最多一个 active 版本，激活即归档上一版；
  - Safety 规则的激活在路由层额外要求 `admin:safety:write`（见 router）。
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mindcare.ai.prompts import get_prompt, list_prompts
from mindcare.core.config import get_settings
from mindcare.modules.admin.domain.enums import ConfigStatus, ConfigType
from mindcare.modules.admin.domain.policy import (
    ConfigVersionNotFound,
    DuplicateConfigVersion,
    InvalidAdminOperation,
    UnknownConfigKey,
)
from mindcare.modules.admin.infrastructure.models import AdminConfigVersion
from mindcare.modules.identity.infrastructure.models import AdminUser
from mindcare.modules.safety.domain import policy as safety_policy


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def content_checksum(content: dict | None) -> str:
    canonical = json.dumps(content or {}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def known_keys(config_type: ConfigType) -> list[str]:
    if config_type == ConfigType.MODEL_PROFILE:
        return [get_settings().model_profile]
    if config_type == ConfigType.PROMPT:
        return [template.code for template in list_prompts()]
    if config_type == ConfigType.SAFETY_RULES:
        return [safety_policy.SAFETY_POLICY_CODE]
    return []


def _runtime_model() -> dict:
    settings = get_settings()
    return {
        "profile": settings.model_profile,
        "provider": settings.model_provider,
        "model_name": settings.effective_model_name,
        "model_version": settings.model_version,
        "timeout_seconds": settings.model_timeout_seconds,
        "max_attempts": settings.model_max_attempts,
        "retry_backoff_seconds": settings.model_retry_backoff_seconds,
        "credential_reference": settings.model_credential_reference,
        # 只暴露"是否已配置"，永不返回凭证值
        "credential_configured": bool(settings.deepseek_api_key.strip())
        if settings.model_provider == "deepseek"
        else True,
        "source": "env",
    }


def runtime_effective(config_type: ConfigType, config_key: str) -> dict | None:
    """当前进程实际生效的配置值（只读对照用）。"""
    if config_type == ConfigType.MODEL_PROFILE:
        if config_key != get_settings().model_profile:
            return None
        return _runtime_model()
    if config_type == ConfigType.PROMPT:
        try:
            template = get_prompt(config_key)
        except KeyError:
            return None
        return {
            "version": template.version,
            "review_status": template.review_status,
            "checksum": template.checksum,
            "source": "file",
        }
    if config_type == ConfigType.SAFETY_RULES:
        if config_key != safety_policy.SAFETY_POLICY_CODE:
            return None
        return {
            "version": safety_policy.SAFETY_POLICY_VERSION,
            "status": safety_policy.SAFETY_POLICY_STATUS,
            "rule_count": len(safety_policy.RULES),
            "rule_codes": [rule.code for rule in safety_policy.RULES],
            "source": "code",
        }
    return None


def is_drifted(config_type: ConfigType, content: dict | None, runtime: dict | None) -> bool | None:
    if content is None or runtime is None:
        return None
    if config_type == ConfigType.MODEL_PROFILE:
        return any(
            content.get(field) != runtime[field]
            for field in ("provider", "model_name", "model_version")
        )
    return content.get("version") != runtime.get("version")


def _assert_known_key(config_type: ConfigType, config_key: str) -> None:
    if config_key not in known_keys(config_type):
        raise UnknownConfigKey(f"未登记的配置键：{config_type.value}/{config_key}")


def active_version(
    session: Session, config_type: ConfigType, config_key: str
) -> AdminConfigVersion | None:
    return session.scalar(
        select(AdminConfigVersion).where(
            AdminConfigVersion.config_type == config_type,
            AdminConfigVersion.config_key == config_key,
            AdminConfigVersion.status == ConfigStatus.ACTIVE,
        )
    )


def catalog(session: Session) -> list[dict]:
    entries: list[dict] = []
    for config_type in ConfigType:
        for config_key in known_keys(config_type):
            active = active_version(session, config_type, config_key)
            runtime = runtime_effective(config_type, config_key)
            total = session.scalar(
                select(func.count())
                .select_from(AdminConfigVersion)
                .where(
                    AdminConfigVersion.config_type == config_type,
                    AdminConfigVersion.config_key == config_key,
                )
            )
            entries.append(
                {
                    "config_type": config_type.value,
                    "config_key": config_key,
                    "active_version": active.version if active is not None else None,
                    "activated_at": active.activated_at if active is not None else None,
                    "version_count": int(total or 0),
                    "runtime": runtime,
                    "drift": is_drifted(
                        config_type, active.content_json if active else None, runtime
                    ),
                }
            )
    return entries


def list_versions(
    session: Session, config_type: ConfigType, config_key: str
) -> list[AdminConfigVersion]:
    _assert_known_key(config_type, config_key)
    return list(
        session.scalars(
            select(AdminConfigVersion)
            .where(
                AdminConfigVersion.config_type == config_type,
                AdminConfigVersion.config_key == config_key,
            )
            .order_by(AdminConfigVersion.id.asc())
        ).all()
    )


def create_version(
    session: Session,
    admin: AdminUser,
    *,
    config_type: ConfigType,
    config_key: str,
    version: str,
    content: dict | None,
    change_summary: str | None,
) -> AdminConfigVersion:
    _assert_known_key(config_type, config_key)
    exists = session.scalar(
        select(AdminConfigVersion.id).where(
            AdminConfigVersion.config_type == config_type,
            AdminConfigVersion.config_key == config_key,
            AdminConfigVersion.version == version,
        )
    )
    if exists is not None:
        raise DuplicateConfigVersion(f"版本已存在：{config_key}@{version}")
    row = AdminConfigVersion(
        config_type=config_type,
        config_key=config_key,
        version=version,
        status=ConfigStatus.DRAFT,
        content_json=content,
        checksum=content_checksum(content),
        change_summary=change_summary,
        created_by_admin_id=admin.id,
    )
    session.add(row)
    session.flush()
    return row


def _get_version(
    session: Session, config_type: ConfigType, config_key: str, version: str
) -> AdminConfigVersion:
    row = session.scalar(
        select(AdminConfigVersion).where(
            AdminConfigVersion.config_type == config_type,
            AdminConfigVersion.config_key == config_key,
            AdminConfigVersion.version == version,
        )
    )
    if row is None:
        raise ConfigVersionNotFound(f"配置版本不存在：{config_key}@{version}")
    return row


def _switch_active(
    session: Session, target: AdminConfigVersion, *, rollback_of: str | None
) -> AdminConfigVersion | None:
    current = active_version(session, target.config_type, target.config_key)
    if current is not None and current.id == target.id:
        raise InvalidAdminOperation("该版本已是生效版本")
    now = utcnow()
    if current is not None:
        current.status = ConfigStatus.ARCHIVED
        current.archived_at = now
    target.status = ConfigStatus.ACTIVE
    target.activated_at = now
    target.archived_at = None
    target.rollback_of_version = rollback_of
    session.flush()
    return current


def activate(
    session: Session,
    *,
    config_type: ConfigType,
    config_key: str,
    version: str,
) -> tuple[AdminConfigVersion, AdminConfigVersion | None]:
    """激活指定版本；返回（新生效版本, 被归档的上一版本）。"""
    _assert_known_key(config_type, config_key)
    target = _get_version(session, config_type, config_key, version)
    previous = _switch_active(session, target, rollback_of=None)
    return target, previous


def rollback(
    session: Session,
    *,
    config_type: ConfigType,
    config_key: str,
    target_version: str | None,
) -> tuple[AdminConfigVersion, AdminConfigVersion | None]:
    """回滚到上一个（或指定）曾生效版本；记录 rollback_of_version。"""
    _assert_known_key(config_type, config_key)
    current = active_version(session, config_type, config_key)
    if current is None:
        raise InvalidAdminOperation("当前没有生效版本，无法回滚")
    # 分支内分别来自「显式指定版本」与「查上一版本」，后者可能为空
    target: AdminConfigVersion | None
    if target_version:
        target = _get_version(session, config_type, config_key, target_version)
        if target.id == current.id:
            raise InvalidAdminOperation("目标版本与当前生效版本相同")
    else:
        target = session.scalar(
            select(AdminConfigVersion)
            .where(
                AdminConfigVersion.config_type == config_type,
                AdminConfigVersion.config_key == config_key,
                AdminConfigVersion.id != current.id,
                AdminConfigVersion.activated_at.is_not(None),
            )
            .order_by(AdminConfigVersion.activated_at.desc())
            .limit(1)
        )
        if target is None:
            raise InvalidAdminOperation("没有可回滚的历史版本")
    previous = _switch_active(session, target, rollback_of=current.version)
    return target, previous

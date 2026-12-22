"""管理后台枚举（阶段 11）。"""

from __future__ import annotations

from enum import StrEnum


class ConfigType(StrEnum):
    """可版本化的配置种类（V2.3 §7.2 / §7.3 / §21.4）。"""

    MODEL_PROFILE = "model_profile"
    PROMPT = "prompt"
    SAFETY_RULES = "safety_rules"


class ConfigStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    ARCHIVED = "archived"


class AuditResult(StrEnum):
    SUCCESS = "success"
    DENIED = "denied"
    FAILED = "failed"


class ActorType(StrEnum):
    ADMIN = "admin"
    SYSTEM = "system"


class TaskSource(StrEnum):
    """任务状态聚合来源：Outbox / 主动关怀 / 知识摄取。"""

    OUTBOX = "outbox"
    CARE = "care"
    KNOWLEDGE = "knowledge"

"""授权域枚举。"""

from __future__ import annotations

from enum import StrEnum


class ConsentType(StrEnum):
    PRIVACY_POLICY = "privacy_policy"
    TERMS_OF_SERVICE = "terms_of_service"
    SENSITIVE_DATA_PROCESSING = "sensitive_data_processing"
    AI_DISCLAIMER = "ai_disclaimer"
    MARKETING = "marketing"
    RESEARCH_REUSE = "research_reuse"
    # 阶段 6 补齐：长期记忆与敏感记忆为独立授权范围（V2.3 §21.5.1）
    LONG_TERM_MEMORY = "long_term_memory"
    SENSITIVE_MEMORY = "sensitive_memory"


class ConsentAction(StrEnum):
    GRANT = "grant"
    WITHDRAW = "withdraw"

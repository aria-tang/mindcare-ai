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


class ConsentAction(StrEnum):
    GRANT = "grant"
    WITHDRAW = "withdraw"

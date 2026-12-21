"""Prompt 模板注册表（V2.3 §8.2 / §7.3）。

约束：
  - 模板文件纳入版本控制，版本号写在文件头，变更必须提升版本并跑回归测试；
  - Safety 相关 Prompt 变更需额外审批，生产启用前由专业审核通过；
  - 系统指令与用户输入严格分离：本模块只提供系统侧模板，用户内容永不被拼接为指令。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

_PROMPT_DIR = Path(__file__).resolve().parent


class PromptCode(StrEnum):
    SYSTEM_BASE = "SYSTEM_BASE"


@dataclass(frozen=True)
class PromptTemplate:
    code: str
    version: str
    review_status: str
    text: str

    @property
    def version_ref(self) -> str:
        """可写入日志/消息的稳定引用，如 `SYSTEM_BASE@2026.12.1`。"""
        return f"{self.code}@{self.version}"

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()


def _parse(path: Path) -> PromptTemplate:
    raw = path.read_text(encoding="utf-8")
    if not raw.startswith("---\n"):
        raise ValueError(f"Prompt 缺少头部元数据: {path.name}")
    _, header, body = raw.split("---\n", 2)
    meta: dict[str, str] = {}
    for line in header.splitlines():
        key, _, value = line.partition(":")
        meta[key.strip()] = value.strip()
    for key in ("code", "version", "review_status"):
        if not meta.get(key):
            raise ValueError(f"Prompt 头部缺少 {key}: {path.name}")
    return PromptTemplate(
        code=meta["code"],
        version=meta["version"],
        review_status=meta["review_status"],
        text=body.strip(),
    )


_REGISTRY: dict[str, PromptTemplate] = {}


def _load_registry() -> None:
    for path in sorted(_PROMPT_DIR.glob("*.md")):
        template = _parse(path)
        if template.code in _REGISTRY:
            raise ValueError(f"Prompt code 重复: {template.code}")
        _REGISTRY[template.code] = template


_load_registry()


def get_prompt(code: PromptCode | str) -> PromptTemplate:
    key = code.value if isinstance(code, PromptCode) else str(code)
    try:
        return _REGISTRY[key]
    except KeyError as exc:
        raise KeyError(f"未注册的 Prompt: {key}") from exc


def list_prompts() -> tuple[PromptTemplate, ...]:
    return tuple(_REGISTRY.values())

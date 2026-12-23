"""内容包加载与结构校验。

设计原则：
  1. 结构错误在导入前暴露（失败即报错，不做静默兜底）；
  2. 校验规则只依赖纯数据，不连数据库，便于在 CI 中离线执行；
  3. 内容合规要求（来源、发布日期、适用范围、版权、审核说明）逐字段强制。
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any, cast

PACK_DIR = Path(__file__).with_name("packs")
# 知识内容按主题拆文件，便于逐篇评审与版本对照
KNOWLEDGE_PACK_DIR = PACK_DIR / "knowledge"
KNOWLEDGE_PACK = KNOWLEDGE_PACK_DIR
TOOL_PACK = PACK_DIR / "tools.json"

# 与 practice 反馈契约保持一致的反馈字段（新增字段必须先扩展 practice 契约）
ALLOWED_FEEDBACK_KEYS = frozenset(
    {
        "usefulness_score",
        "difficulty_score",
        "mood_before",
        "mood_after",
        "feedback_text",
        "would_repeat",
    }
)
ALLOWED_INPUT_TYPES = frozenset({"text", "scale", "select", "number", "boolean"})
ALLOWED_RISK_LEVELS = frozenset({"low", "medium", "high"})
ALLOWED_DIFFICULTY = frozenset({"easy", "moderate", "advanced"})
ALLOWED_EVIDENCE_LEVELS = frozenset({"A", "B", "C"})
ALLOWED_CONSENT_SCOPES = frozenset(
    {
        "privacy_policy",
        "terms_of_service",
        "sensitive_data_processing",
        "ai_disclaimer",
        "long_term_memory",
        "sensitive_memory",
        "proactive_care",
    }
)

EXPECTED_TOPIC_COUNT = 6
MIN_ARTICLES_PER_TOPIC = 5
MIN_ARTICLE_BODY_LENGTH = 300
EXPECTED_TOOL_COUNT = 12
MIN_STEP_COUNT = 3
MAX_STEP_COUNT = 8
MIN_STEP_LENGTH = 8
MIN_DURATION_MINUTES = 3
MAX_DURATION_MINUTES = 60

KNOWLEDGE_ARTICLE_FIELDS = (
    "slug",
    "title",
    "tags",
    "source_title",
    "source_publisher",
    "source_url",
    "source_published_on",
    "applicable_scope",
    "copyright_note",
    "review_note",
    "body",
)
TOOL_FIELDS = (
    "code",
    "category",
    "name",
    "summary",
    "goal",
    "risk_level",
    "difficulty",
    "evidence_level",
    "applicable_conditions",
    "contraindications",
    "estimated_duration_minutes",
    "tags",
    "version",
    "safety_notes",
    "evidence_sources",
    "content",
)


class ContentPackError(ValueError):
    """内容包结构或合规校验失败。"""


def _read_json(path: Path) -> dict:
    if not path.exists():
        raise ContentPackError(f"内容包文件不存在：{path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ContentPackError(f"内容包不是合法 JSON：{path}（{exc}）") from exc
    if not isinstance(payload, dict):
        raise ContentPackError(f"内容包根节点必须是对象：{path}")
    return payload


def load_knowledge_pack(path: Path | None = None) -> dict:
    """加载知识内容包：目录下按主题分文件，合并为统一结构。"""
    target = path or KNOWLEDGE_PACK_DIR
    if target.is_dir():
        files = sorted(target.glob("*.json"))
        if not files:
            raise ContentPackError(f"知识内容目录为空：{target}")
        payloads = [_read_json(file) for file in files]
        topics: list[dict] = []
        for file, payload in zip(files, payloads, strict=True):
            for topic in payload.get("topics", []):
                topics.append({**topic, "source_file": file.name})
        pack = {
            "version": payloads[0].get("version", "1.0.0"),
            "document_note": payloads[0].get("document_note"),
            "topics": topics,
        }
    else:
        pack = _read_json(target)
    validate_knowledge_pack(pack)
    return pack


def load_tool_pack(path: Path | None = None) -> dict:
    pack = _read_json(path or TOOL_PACK)
    validate_tool_pack(pack)
    return pack


def _require_fields(item: dict, fields: tuple[str, ...], where: str) -> None:
    missing = [field for field in fields if item.get(field) in (None, "", [], {})]
    if missing:
        raise ContentPackError(f"{where} 缺少必填字段：{missing}")


def _require_text(value: Any, where: str, *, min_length: int = 1, max_length: int | None = None) -> str:
    if not isinstance(value, str):
        raise ContentPackError(f"{where} 必须是字符串")
    text = value.strip()
    if len(text) < min_length:
        raise ContentPackError(f"{where} 长度不足 {min_length}")
    if max_length is not None and len(text) > max_length:
        raise ContentPackError(f"{where} 超过 {max_length} 字符")
    return text


def _require_list_of_text(value: Any, where: str, *, min_items: int = 1) -> list[str]:
    if not isinstance(value, list) or len(value) < min_items:
        raise ContentPackError(f"{where} 至少需要 {min_items} 项")
    for index, item in enumerate(value):
        _require_text(item, f"{where}[{index}]")
    return value


def _parse_date(value: Any, where: str) -> date:
    if not isinstance(value, str):
        raise ContentPackError(f"{where} 必须是 YYYY-MM-DD 字符串")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ContentPackError(f"{where} 不是合法日期：{value}") from exc
    if parsed.year < 2000 or parsed > date.today():
        raise ContentPackError(f"{where} 超出合理范围：{value}")
    return parsed


def validate_knowledge_pack(pack: dict) -> None:
    """校验知识内容包：主题数量、篇数、来源与合规字段。"""
    topics = pack.get("topics")
    if not isinstance(topics, list) or len(topics) != EXPECTED_TOPIC_COUNT:
        raise ContentPackError(f"知识主题必须为 {EXPECTED_TOPIC_COUNT} 个")
    seen_codes: set[str] = set()
    seen_slugs: set[str] = set()
    for topic in topics:
        _require_fields(topic, ("code", "name", "description", "articles"), "知识主题")
        code = _require_text(topic["code"], "知识主题.code", max_length=40)
        if code in seen_codes:
            raise ContentPackError(f"知识主题编码重复：{code}")
        seen_codes.add(code)
        articles = topic["articles"]
        if not isinstance(articles, list) or len(articles) < MIN_ARTICLES_PER_TOPIC:
            raise ContentPackError(f"主题 {code} 至少需要 {MIN_ARTICLES_PER_TOPIC} 篇文章")
        for article in articles:
            where = f"主题 {code} 文章"
            _require_fields(article, KNOWLEDGE_ARTICLE_FIELDS, where)
            slug = _require_text(article["slug"], f"{where}.slug", max_length=80)
            if slug in seen_slugs:
                raise ContentPackError(f"文章 slug 重复：{slug}")
            seen_slugs.add(slug)
            _require_text(article["title"], f"{where}.title", min_length=4, max_length=120)
            _require_list_of_text(article["tags"], f"{where}[{slug}].tags")
            _require_text(article["source_title"], f"{where}[{slug}].source_title", max_length=300)
            _require_text(
                article["source_publisher"], f"{where}[{slug}].source_publisher", max_length=200
            )
            url = _require_text(article["source_url"], f"{where}[{slug}].source_url", max_length=500)
            if not url.startswith("http"):
                raise ContentPackError(f"{where}[{slug}].source_url 必须是 http(s) 链接")
            _parse_date(article["source_published_on"], f"{where}[{slug}].source_published_on")
            _require_text(
                article["applicable_scope"], f"{where}[{slug}].applicable_scope", max_length=300
            )
            _require_text(
                article["copyright_note"], f"{where}[{slug}].copyright_note", max_length=300
            )
            _require_text(article["review_note"], f"{where}[{slug}].review_note", max_length=300)
            body = _require_text(
                article["body"], f"{where}[{slug}].body", min_length=MIN_ARTICLE_BODY_LENGTH
            )
            if "免责声明" not in body and "不替代" not in body:
                raise ContentPackError(f"{where}[{slug}].body 必须包含明确的免责边界说明")


def validate_tool_pack(pack: dict) -> None:
    """校验工具内容包：12 个工具、完整执行契约与安全字段。"""
    tools = pack.get("tools")
    if not isinstance(tools, list) or len(tools) != EXPECTED_TOOL_COUNT:
        raise ContentPackError(f"自助工具必须为 {EXPECTED_TOOL_COUNT} 个")
    categories = pack.get("categories")
    if not isinstance(categories, list) or not categories:
        raise ContentPackError("工具分类不能为空")
    category_codes: set[str] = set()
    for category in categories:
        _require_fields(category, ("code", "name"), "工具分类")
        code = _require_text(category["code"], "工具分类.code", max_length=40)
        if code in category_codes:
            raise ContentPackError(f"工具分类编码重复：{code}")
        category_codes.add(code)

    seen_codes: set[str] = set()
    for tool in tools:
        _require_fields(tool, TOOL_FIELDS, "工具")
        code = _require_text(tool["code"], "工具.code", max_length=80)
        if code in seen_codes:
            raise ContentPackError(f"工具编码重复：{code}")
        seen_codes.add(code)
        where = f"工具 {code}"
        if tool["category"] not in category_codes:
            raise ContentPackError(f"{where}.category 不存在：{tool['category']}")
        _require_text(tool["name"], f"{where}.name", min_length=2, max_length=60)
        _require_text(tool["summary"], f"{where}.summary", min_length=8, max_length=200)
        _require_text(tool["goal"], f"{where}.goal", min_length=8, max_length=300)
        if tool["risk_level"] not in ALLOWED_RISK_LEVELS:
            raise ContentPackError(f"{where}.risk_level 非法：{tool['risk_level']}")
        if tool["difficulty"] not in ALLOWED_DIFFICULTY:
            raise ContentPackError(f"{where}.difficulty 非法：{tool['difficulty']}")
        if tool["evidence_level"] not in ALLOWED_EVIDENCE_LEVELS:
            raise ContentPackError(f"{where}.evidence_level 非法：{tool['evidence_level']}")
        _require_list_of_text(tool["applicable_conditions"], f"{where}.applicable_conditions", min_items=2)
        _require_list_of_text(tool["safety_notes"], f"{where}.safety_notes", min_items=1)
        _require_list_of_text(tool["evidence_sources"], f"{where}.evidence_sources", min_items=1)
        _require_list_of_text(tool["tags"], f"{where}.tags", min_items=2)
        duration = tool["estimated_duration_minutes"]
        if not isinstance(duration, int) or not (
            MIN_DURATION_MINUTES <= duration <= MAX_DURATION_MINUTES
        ):
            raise ContentPackError(f"{where}.estimated_duration_minutes 超出范围")
        _require_text(tool["version"], f"{where}.version", max_length=32)
        if not tool["version"].count(".") >= 1:
            raise ContentPackError(f"{where}.version 需要形如 1.0.0 的版本号")
        _validate_contraindications(tool["contraindications"], where)
        _validate_content(tool["content"], where)


def _validate_contraindications(rules: Any, where: str) -> None:
    if not isinstance(rules, dict):
        raise ContentPackError(f"{where}.contraindications 必须是对象")
    risk_levels = rules.get("risk_levels", [])
    if not isinstance(risk_levels, list):
        raise ContentPackError(f"{where}.contraindications.risk_levels 必须是数组")
    unknown = set(risk_levels) - ALLOWED_RISK_LEVELS - {"critical"}
    if unknown:
        raise ContentPackError(f"{where}.contraindications.risk_levels 非法：{sorted(unknown)}")
    conditions = rules.get("conditions", [])
    if not isinstance(conditions, list) or not all(isinstance(item, str) for item in conditions):
        raise ContentPackError(f"{where}.contraindications.conditions 必须是字符串数组")
    scopes = rules.get("consent_scopes", [])
    if not isinstance(scopes, list) or set(scopes) - ALLOWED_CONSENT_SCOPES:
        raise ContentPackError(f"{where}.contraindications.consent_scopes 非法")


def _validate_content(content: Any, where: str) -> None:
    if not isinstance(content, dict):
        raise ContentPackError(f"{where}.content 必须是对象")
    steps = content.get("steps")
    if not isinstance(steps, list) or not (
        MIN_STEP_COUNT <= len(steps) <= MAX_STEP_COUNT
    ):
        raise ContentPackError(f"{where}.content.steps 需要 {MIN_STEP_COUNT}-{MAX_STEP_COUNT} 步")
    for index, step in enumerate(steps):
        _require_text(step, f"{where}.content.steps[{index}]", min_length=MIN_STEP_LENGTH)

    step_details = content.get("step_details")
    if not isinstance(step_details, list) or len(step_details) != len(steps):
        raise ContentPackError(f"{where}.content.step_details 必须与 steps 等长")
    for index, detail in enumerate(step_details):
        if not isinstance(detail, dict):
            raise ContentPackError(f"{where}.content.step_details[{index}] 必须是对象")
        if not isinstance(detail.get("duration_seconds"), int) or detail["duration_seconds"] <= 0:
            raise ContentPackError(f"{where}.content.step_details[{index}].duration_seconds 非法")
        _require_text(detail.get("tip"), f"{where}.content.step_details[{index}].tip")

    _validate_fields(content.get("input_fields"), f"{where}.content.input_fields", minimum=1)
    feedback_fields = content.get("feedback_fields")
    _validate_fields(feedback_fields, f"{where}.content.feedback_fields", minimum=3)
    # 上一行已校验 feedback_fields 必为列表，cast 仅补类型信息，不改运行时行为
    feedback_items = cast(list[dict], feedback_fields)
    unknown_feedback = {item["key"] for item in feedback_items} - ALLOWED_FEEDBACK_KEYS
    if unknown_feedback:
        raise ContentPackError(
            f"{where}.content.feedback_fields 含未支持字段：{sorted(unknown_feedback)}"
        )


def _validate_fields(fields: Any, where: str, *, minimum: int) -> None:
    if not isinstance(fields, list) or len(fields) < minimum:
        raise ContentPackError(f"{where} 至少需要 {minimum} 个字段")
    seen: set[str] = set()
    for index, field in enumerate(fields):
        if not isinstance(field, dict):
            raise ContentPackError(f"{where}[{index}] 必须是对象")
        key = _require_text(field.get("key"), f"{where}[{index}].key", max_length=64)
        if key in seen:
            raise ContentPackError(f"{where} 字段 key 重复：{key}")
        seen.add(key)
        _require_text(field.get("label"), f"{where}[{index}].label", max_length=80)
        if field.get("type") not in ALLOWED_INPUT_TYPES:
            raise ContentPackError(f"{where}[{index}].type 非法：{field.get('type')}")
        if not isinstance(field.get("required"), bool):
            raise ContentPackError(f"{where}[{index}].required 必须是布尔值")
        if field["type"] == "scale":
            if not isinstance(field.get("min"), int) or not isinstance(field.get("max"), int):
                raise ContentPackError(f"{where}[{index}] 量表需要整数 min/max")
            if field["min"] >= field["max"]:
                raise ContentPackError(f"{where}[{index}] 量表范围非法")
        if field["type"] == "select":
            _require_list_of_text(field.get("options"), f"{where}[{index}].options", min_items=2)

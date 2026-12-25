"""阶段 6 内容建设测试：内容包结构、审核门禁、工具可执行与反馈收集。

离线用例只校验内容包数据本身；集成用例需要 MySQL / MinIO / Milvus，
不满足时自动跳过（与阶段 7 知识库集成测试保持一致）。
"""

from __future__ import annotations

import copy
from datetime import date

import pytest
from pymilvus import MilvusClient
from sqlalchemy import delete, select, text

from mindcare.content.importer import (
    import_knowledge_pack,
    import_tool_pack,
    resolve_admin,
)
from mindcare.content.pack import (
    ContentPackError,
    load_knowledge_pack,
    load_tool_pack,
    validate_knowledge_pack,
    validate_tool_pack,
)
from mindcare.core.config import get_settings
from mindcare.infrastructure.db.session import SessionLocal, engine
from mindcare.modules.files.infrastructure import storage
from mindcare.modules.files.infrastructure.models import FileObject
from mindcare.modules.identity.domain.enums import AdminRole, AdminStatus, UserStatus
from mindcare.modules.identity.domain.password import hash_password
from mindcare.modules.identity.infrastructure.models import AdminUser, User
from mindcare.modules.knowledge.application import ingestion, retrieval
from mindcare.modules.knowledge.infrastructure.models import (
    KnowledgeBase,
    KnowledgeDocument,
    KnowledgeDocumentVersion,
)
from mindcare.modules.platform.outbox import OutboxEvent
from mindcare.modules.practice.application import service as practice_service
from mindcare.modules.practice.infrastructure.models import (
    PracticeFeedback,
    PracticeSession,
    PracticeSessionEvent,
)
from mindcare.modules.tools.application import recommendation
from mindcare.modules.tools.infrastructure.models import (
    Tool,
    ToolCategory,
    ToolRecommendation,
    ToolVersion,
)
from mindcare.shared.utils.ids import new_uuid

TEST_BODY = (
    "# 测试文章：呼吸与压力\n\n"
    "## 机制说明\n"
    "压力升高时呼吸会变浅变快，延长呼气有助于把生理唤醒降下来。"
    "这是一种可重复练习的自我调节方式，适合在会议或沟通前使用。\n\n"
    "## 具体做法\n"
    "坐稳后先用三次自然呼吸，再按吸四秒、呼六秒的节律重复八到十轮，"
    "过程中把注意力放在呼气末端的放松感上，跑神时带回即可。\n\n"
    "## 注意事项\n"
    "若出现头晕或手麻，请恢复自然呼吸；有呼吸系统或心血管疾病者应先咨询医生。"
    "本篇为心理健康科普内容，不替代心理咨询、医学诊断或治疗。"
)


def _infra_ready() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        MilvusClient(uri=get_settings().milvus_uri).list_collections()
        storage.get_client()
        return True
    except Exception:  # noqa: BLE001
        return False


requires_infra = pytest.mark.skipif(
    not _infra_ready(), reason="MySQL / MinIO / Milvus 未全部就绪，跳过内容包集成测试"
)


# ---------------------------------------------------------------- 离线结构校验


def test_knowledge_pack_covers_six_topics_and_thirty_articles() -> None:
    pack = load_knowledge_pack()
    topics = pack["topics"]
    assert len(topics) == 6
    assert sum(len(topic["articles"]) for topic in topics) == 30
    for topic in topics:
        assert len(topic["articles"]) >= 5, topic["code"]
        assert topic["description"].strip()


def test_knowledge_articles_record_source_and_review_metadata() -> None:
    pack = load_knowledge_pack()
    for topic in pack["topics"]:
        for article in topic["articles"]:
            assert article["source_title"].strip()
            assert article["source_publisher"].strip()
            assert article["source_url"].startswith("http")
            assert date.fromisoformat(article["source_published_on"]) <= date.today()
            assert article["applicable_scope"].strip()
            assert "原创" in article["copyright_note"]
            assert article["review_note"].strip()
            # 合规兜底：每篇文章必须写清边界，避免被当作诊断或治疗建议
            assert "不替代" in article["body"] or "免责声明" in article["body"]
            assert len(article["body"]) >= 300


def test_knowledge_pack_rejects_missing_source() -> None:
    pack = load_knowledge_pack()
    broken = copy.deepcopy(pack)
    broken["topics"][0]["articles"][0]["source_publisher"] = ""
    with pytest.raises(ContentPackError):
        validate_knowledge_pack(broken)


def test_tool_pack_has_twelve_structured_tools() -> None:
    pack = load_tool_pack()
    tools = pack["tools"]
    assert len(tools) == 12
    codes = {tool["code"] for tool in tools}
    assert codes == {
        "emotion_log",
        "emotion_thermometer",
        "gratitude_journal",
        "breathing_awareness",
        "stress_unpacking",
        "self_compassion",
        "thought_record",
        "strengths_exploration",
        "values_clarification",
        "problem_solving",
        "interpersonal_boundaries",
        "weekly_review",
    }
    category_codes = {category["code"] for category in pack["categories"]}
    for tool in tools:
        assert tool["category"] in category_codes
        assert tool["goal"].strip()
        assert tool["applicable_conditions"]
        assert tool["safety_notes"]
        assert tool["evidence_sources"]
        assert tool["version"] == "1.0.0"
        content = tool["content"]
        assert 3 <= len(content["steps"]) <= 8
        assert len(content["step_details"]) == len(content["steps"])
        assert content["input_fields"]
        assert content["feedback_fields"]


def test_tool_feedback_fields_match_practice_contract() -> None:
    """工具声明的反馈字段必须能被 practice 反馈接口真实接收。"""
    pack = load_tool_pack()
    supported = {
        "usefulness_score",
        "difficulty_score",
        "mood_before",
        "mood_after",
        "feedback_text",
        "would_repeat",
    }
    for tool in pack["tools"]:
        keys = {field["key"] for field in tool["content"]["feedback_fields"]}
        assert keys <= supported, tool["code"]
        assert {"usefulness_score", "difficulty_score"} <= keys, tool["code"]


def test_tool_pack_rejects_unknown_feedback_field() -> None:
    pack = load_tool_pack()
    broken = copy.deepcopy(pack)
    broken["tools"][0]["content"]["feedback_fields"].append(
        {"key": "unknown_metric", "label": "未知指标", "type": "scale", "min": 1, "max": 5, "required": False}
    )
    with pytest.raises(ContentPackError):
        validate_tool_pack(broken)


# ---------------------------------------------------------------- 集成用例


def _create_admin(session) -> AdminUser:
    admin = AdminUser(
        username=f"content-reviewer-{new_uuid()[:8]}",
        display_name="内容审核员",
        password_hash=hash_password("Review#2026Pass"),
        role=AdminRole.CONTENT_REVIEWER,
        status=AdminStatus.ACTIVE,
    )
    session.add(admin)
    session.flush()
    return admin


def _mini_knowledge_pack(title: str) -> dict:
    return {
        "version": "test",
        "topics": [
            {
                "code": f"test_topic_{new_uuid()[:6]}",
                "name": "测试主题",
                "description": "测试用主题",
                "articles": [
                    {
                        "slug": f"test-{new_uuid()[:8]}",
                        "title": title,
                        "tags": ["测试"],
                        "source_title": "How to deal with stress",
                        "source_publisher": "NHS",
                        "source_url": "https://www.nhs.uk/",
                        "source_published_on": "2022-01-01",
                        "applicable_scope": "仅用于自动化测试",
                        "copyright_note": "测试数据，原创改写",
                        "review_note": "测试审核记录",
                        "body": TEST_BODY,
                    }
                ],
            }
        ],
    }


def _mini_tool_pack(code: str) -> dict:
    tool = copy.deepcopy(load_tool_pack()["tools"][3])
    tool["code"] = code
    tool["name"] = f"呼吸觉察-{code}"
    return {
        "version": "test",
        "categories": [
            {
                "code": f"test_cat_{code}",
                "name": "测试分类",
                "description": "测试用分类",
                "sort_order": 99,
            }
        ],
        "tools": [{**tool, "category": f"test_cat_{code}"}],
    }


@requires_infra
def test_review_gate_blocks_unapproved_knowledge_and_import_is_idempotent() -> None:
    title = f"审核门禁测试-{new_uuid()[:8]}"
    pack = _mini_knowledge_pack(title)
    base_ids: list[int] = []
    admin_ids: list[int] = []
    file_ids: list[int] = []
    try:
        with SessionLocal() as session:
            admin = _create_admin(session)
            admin_ids.append(admin.id)
            session.commit()

            report = import_knowledge_pack(
                session, admin, pack=pack, approve=False, sync_index=False
            )
            assert report.created == 1
            assert report.failed == []

            base = session.scalar(
                select(KnowledgeBase).where(KnowledgeBase.name == "MindCare 心理健康知识库")
            )
            assert base is not None
            base_ids.append(base.id)
            document = session.scalar(
                select(KnowledgeDocument).where(KnowledgeDocument.title == title)
            )
            assert document is not None
            assert document.review_status.value == "pending"
            version = session.scalar(
                select(KnowledgeDocumentVersion).where(
                    KnowledgeDocumentVersion.document_id == document.id
                )
            )
            assert version is not None
            # 已发布但未审核：不可检索
            assert version.public_id not in retrieval.retrievable_version_public_ids(session)

            # 幂等：重复导入不再新建文档
            again = import_knowledge_pack(
                session, admin, pack=pack, approve=False, sync_index=False
            )
            assert again.created == 0
            assert again.skipped == 1

            # 审核通过后进入检索范围
            document = ingestion.review_document(
                session,
                admin,
                document_public_id=document.public_id,
                approved=True,
                comment="测试：审核通过",
            )
            session.commit()
            assert document.review_status.value == "approved"
            assert version.public_id in retrieval.retrievable_version_public_ids(session)

            reviews = ingestion.list_document_reviews(session, document)
            assert reviews and reviews[0].decision.value == "approved"
            assert reviews[0].document_version == document.published_version

            # 下架后立即退出检索范围（版本下架流程）
            ingestion.archive_document(session, document.public_id)
            session.commit()
            assert version.public_id not in retrieval.retrievable_version_public_ids(session)

            file_ids = list(
                session.scalars(
                    select(FileObject.id).where(
                        FileObject.object_key.like("content-packs/knowledge/%")
                    )
                ).all()
            )
    finally:
        with SessionLocal() as session:
            aggregate_ids: list[str] = []
            for base_id in base_ids:
                documents = list(
                    session.scalars(
                        select(KnowledgeDocument).where(
                            KnowledgeDocument.knowledge_base_id == base_id
                        )
                    ).all()
                )
                aggregate_ids.append(
                    session.get(KnowledgeBase, base_id).public_id
                )
                for document in documents:
                    aggregate_ids.append(document.public_id)
                    aggregate_ids.extend(
                        session.scalars(
                            select(KnowledgeDocumentVersion.public_id).where(
                                KnowledgeDocumentVersion.document_id == document.id
                            )
                        ).all()
                    )
            if aggregate_ids:
                session.execute(
                    delete(OutboxEvent).where(OutboxEvent.aggregate_id.in_(aggregate_ids))
                )
            for base_id in base_ids:
                session.execute(delete(KnowledgeBase).where(KnowledgeBase.id == base_id))
            if file_ids:
                session.execute(delete(FileObject).where(FileObject.id.in_(file_ids)))
            for admin_id in admin_ids:
                session.execute(delete(AdminUser).where(AdminUser.id == admin_id))
            session.commit()


@requires_infra
def test_imported_tool_is_recommendable_and_collects_feedback() -> None:
    code = f"test_breathing_{new_uuid()[:8]}"
    pack = _mini_tool_pack(code)
    tool_ids: list[int] = []
    category_ids: list[int] = []
    user_ids: list[int] = []
    admin_ids: list[int] = []
    try:
        with SessionLocal() as session:
            admin = _create_admin(session)
            admin_ids.append(admin.id)
            user = User(nickname=f"tool-user-{new_uuid()[:6]}", status=UserStatus.ACTIVE)
            session.add(user)
            session.commit()
            user_ids.append(user.id)
            resolved = resolve_admin(session, admin.username)
            assert resolved.id == admin.id

            report = import_tool_pack(session, admin, pack=pack)
            assert report.created == 1
            assert report.published == 1
            assert report.failed == []

            tool = session.scalar(select(Tool).where(Tool.code == code))
            assert tool is not None
            assert tool.status.value == "published"
            tool_ids.append(tool.id)
            category_ids.append(tool.category_id)

            outcome = recommendation.recommend(session, user, surface="home", persist=False)
            assert tool.id in {item.tool_id for item in outcome.items}

            practice = practice_service.create_session(
                session,
                user,
                tool_public_id=tool.public_id,
                confirmed=True,
            )
            session.commit()
            practice_service.apply_action(
                session, user, session_public_id=practice.public_id, action="start"
            )
            # 完成态需要全部步骤事件（服务端按步骤事件计算进度）
            steps = practice_service.steps_of(
                session.get(ToolVersion, practice.tool_version_id)
            )
            for step in steps:
                practice_service.record_step(
                    session,
                    user,
                    session_public_id=practice.public_id,
                    event_type="STEP_COMPLETED",
                    step_id=step["step_id"],
                )
            practice_service.apply_action(
                session, user, session_public_id=practice.public_id, action="complete"
            )
            feedback = practice_service.submit_feedback(
                session,
                user,
                session_public_id=practice.public_id,
                usefulness_score=5,
                difficulty_score=2,
                mood_before=2,
                mood_after=4,
                would_repeat=True,
                feedback_text="呼吸节律清晰，容易跟着做",
            )
            session.commit()
            assert feedback.usefulness_score == 5
            assert feedback.would_repeat is True

            # 重复导入保持幂等
            again = import_tool_pack(session, admin, pack=pack)
            assert again.created == 0 and again.skipped == 1
    finally:
        with SessionLocal() as session:
            for user_id in user_ids:
                session.execute(
                    delete(PracticeFeedback).where(PracticeFeedback.user_id == user_id)
                )
                practice_session_ids = list(
                    session.scalars(
                        select(PracticeSession.id).where(PracticeSession.user_id == user_id)
                    ).all()
                )
                if practice_session_ids:
                    session.execute(
                        delete(PracticeSessionEvent).where(
                            PracticeSessionEvent.session_id.in_(practice_session_ids)
                        )
                    )
                    session.execute(
                        delete(PracticeSession).where(
                            PracticeSession.id.in_(practice_session_ids)
                        )
                    )
                session.execute(
                    delete(ToolRecommendation).where(
                        ToolRecommendation.user_id == user_id
                    )
                )
                session.execute(delete(User).where(User.id == user_id))
            session.commit()
            for tool_id in tool_ids:
                session.execute(delete(Tool).where(Tool.id == tool_id))
            for category_id in category_ids:
                session.execute(delete(ToolCategory).where(ToolCategory.id == category_id))
            for admin_id in admin_ids:
                session.execute(delete(AdminUser).where(AdminUser.id == admin_id))
            session.commit()

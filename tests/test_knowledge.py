"""阶段 7 集成测试：摄取 -> Outbox -> Milvus -> 检索 -> 引用。

覆盖验收点：
  - 原始文件只在 MinIO，MySQL 只存元数据与 Chunk 文本；
  - 版本切换后旧版本不会混用，删除后旧索引不再返回；
  - 用户/知识域过滤有效，无结果/低质量不产生引用；
  - 同步失败可退避重试，死信可观测，对账可补缺失/删多余；
  - 对话回复写入 message_sources 并推送 citation 事件。

需要 MySQL / MinIO / Milvus 同时可用，否则整体跳过。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import timedelta

import pytest
from apps.api.main import app
from fastapi.testclient import TestClient
from pymilvus import MilvusClient
from sqlalchemy import delete, select, text

from mindcare.ai.embeddings import embed_text
from mindcare.core.config import get_settings
from mindcare.infrastructure.db.session import SessionLocal, engine
from mindcare.modules.conversation.infrastructure.models import (
    Conversation,
    Message,
    MessageSource,
)
from mindcare.modules.files.infrastructure import storage
from mindcare.modules.files.infrastructure.models import (
    FileLifecycleStatus,
    FileObject,
    FilePurpose,
    FileScanStatus,
    FileVisibility,
)
from mindcare.modules.identity.domain.enums import AdminRole, AdminStatus
from mindcare.modules.identity.domain.password import hash_password
from mindcare.modules.identity.infrastructure.models import (
    AdminUser,
    User,
    UserIdentity,
)
from mindcare.modules.knowledge.application import index_sync, ingestion, retrieval
from mindcare.modules.knowledge.domain.enums import (
    ChunkIndexStatus,
    DocumentStatus,
    DocumentVersionStatus,
    RetrievalQuality,
)
from mindcare.modules.knowledge.infrastructure.models import (
    KnowledgeBase,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeDocumentVersion,
    RetrievalRun,
)
from mindcare.modules.knowledge.infrastructure.vector_store import (
    KnowledgeVector,
    MilvusKnowledgeIndex,
    VectorIndexError,
)
from mindcare.modules.platform.outbox import (
    STATUS_FAILED,
    STATUS_PENDING,
    OutboxEvent,
)
from mindcare.shared.utils.ids import new_uuid

SLEEP_DOC = """# 睡眠卫生指南

## 咖啡因与入睡
咖啡因会推迟入睡时间。下午和傍晚应避免咖啡、浓茶与能量饮料，睡前四小时尤其重要。

## 卧室环境
保持卧室安静、黑暗和凉爽。睡前减少屏幕光照，固定起床时间，有助于稳定作息节律。

## 放松练习
睡前可以温水淋浴、轻柔拉伸，并把明天的事情写下来，减少躺床后的反复思考。
"""

ANXIETY_DOC = """# 焦虑呼吸练习

## 腹式呼吸
焦虑紧张时，把手放在腹部，用鼻子吸气四秒，感受腹部隆起，再缓慢呼气六秒。

## 方框呼吸
吸气四秒、屏息四秒、呼气四秒、再屏息四秒，像沿着方框行走。每天练习两次，每次三分钟。

## 注意事项
练习中出现头晕时恢复自然呼吸。呼吸练习用于缓解紧张，不能替代专业治疗。
"""


def _infra_ready() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        MilvusClient(uri=get_settings().milvus_uri).list_collections()
        storage.get_client()
        return True
    except Exception:  # noqa: BLE001
        return False


pytestmark = pytest.mark.skipif(
    not _infra_ready(), reason="MySQL / MinIO / Milvus 未全部就绪，跳过知识库集成测试"
)

client = TestClient(app)


def _data(resp) -> dict:
    body = resp.json()
    assert "meta" in body, body
    return body.get("data")


def _events(raw: str) -> list[dict]:
    parsed: list[dict] = []
    for block in raw.strip().split("\n\n"):
        if not block.strip():
            continue
        item: dict = {"id": None, "event": None, "data": None}
        for line in block.splitlines():
            if line.startswith("id: "):
                item["id"] = line[4:]
            elif line.startswith("event: "):
                item["event"] = line[7:]
            elif line.startswith("data: "):
                item["data"] = json.loads(line[6:])
        parsed.append(item)
    return parsed


@dataclass
class KnowledgeEnv:
    admin_id: int
    base_id: str
    headers: dict[str, str]
    readonly_headers: dict[str, str]
    object_keys: list[str] = field(default_factory=list)
    file_ids: list[int] = field(default_factory=list)
    account_ids: list[str] = field(default_factory=list)
    run_ids: list[int] = field(default_factory=list)
    fake_vectors: list[str] = field(default_factory=list)


def _seed_file(
    session,
    content: str,
    *,
    filename: str = "guide.md",
    purpose: FilePurpose = FilePurpose.KNOWLEDGE_UPLOAD,
    content_type: str = "text/markdown",
) -> tuple[FileObject, str, bytes]:
    bucket = get_settings().minio_bucket_uploads
    key = f"knowledge-tests/{new_uuid()}/{filename}"
    data = content.encode("utf-8")
    storage.put_bytes(bucket, key, data, content_type)
    file = FileObject(
        bucket_name=bucket,
        object_key=key,
        original_filename=filename,
        content_type=content_type,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        purpose=purpose,
        visibility=FileVisibility.INTERNAL,
        scan_status=FileScanStatus.CLEAN,
        lifecycle_status=FileLifecycleStatus.ACTIVE,
    )
    session.add(file)
    session.flush()
    return file, key, data


@pytest.fixture
def knowledge_env():
    suffix = new_uuid().replace("-", "")[:10]
    password = "Str0ng!Passw0rd"
    with SessionLocal() as session:
        admin = AdminUser(
            username=f"kb_admin_{suffix}",
            display_name="知识库测试管理员",
            password_hash=hash_password(password),
            role=AdminRole.CONTENT_REVIEWER,
            status=AdminStatus.ACTIVE,
            must_change_password=False,
        )
        readonly = AdminUser(
            username=f"kb_readonly_{suffix}",
            display_name="知识库只读管理员",
            password_hash=hash_password(password),
            role=AdminRole.READONLY,
            status=AdminStatus.ACTIVE,
            must_change_password=False,
        )
        session.add_all([admin, readonly])
        session.commit()
        admin_id = admin.id
        readonly_username = readonly.username

    def _login(username: str) -> dict[str, str]:
        resp = client.post(
            "/api/v1/admin/auth/login",
            json={"username": username, "password": password},
        )
        assert resp.status_code == 200, resp.text
        return {"Authorization": f"Bearer {_data(resp)['access_token']}"}

    headers = _login(f"kb_admin_{suffix}")
    readonly_headers = _login(readonly_username)
    created = client.post(
        "/api/v1/admin/knowledge/bases",
        headers=headers,
        json={"name": f"测试知识域 {suffix}", "description": "阶段 7 集成测试"},
    )
    assert created.status_code == 201, created.text
    env = KnowledgeEnv(
        admin_id=admin_id,
        base_id=_data(created)["id"],
        headers=headers,
        readonly_headers=readonly_headers,
    )
    yield env

    with SessionLocal() as session:
        base = session.scalar(
            select(KnowledgeBase).where(KnowledgeBase.public_id == env.base_id)
        )
        if base is not None:
            documents = list(
                session.scalars(
                    select(KnowledgeDocument).where(
                        KnowledgeDocument.knowledge_base_id == base.id
                    )
                ).all()
            )
            versions = list(
                session.scalars(
                    select(KnowledgeDocumentVersion).where(
                        KnowledgeDocumentVersion.document_id.in_(
                            [document.id for document in documents]
                        )
                    )
                ).all()
            )
            index = MilvusKnowledgeIndex()
            for document in documents:
                try:
                    index.delete_document(document.public_id)
                except Exception:  # noqa: BLE001
                    pass
            aggregate_ids = [document.public_id for document in documents] + [
                version.public_id for version in versions
            ]
            aggregate_ids.append(base.public_id)
            session.execute(
                delete(OutboxEvent).where(OutboxEvent.aggregate_id.in_(aggregate_ids))
            )
            session.execute(delete(KnowledgeBase).where(KnowledgeBase.id == base.id))
        if env.run_ids:
            session.execute(delete(RetrievalRun).where(RetrievalRun.id.in_(env.run_ids)))
        identifiers = [
            session.scalar(
                select(UserIdentity).where(UserIdentity.identifier == identifier)
            )
            for identifier in env.account_ids
        ]
        user_ids = [identity.user_id for identity in identifiers if identity is not None]
        if user_ids:
            runs = list(
                session.scalars(
                    select(RetrievalRun.id).where(RetrievalRun.user_id.in_(user_ids))
                ).all()
            )
            if runs:
                session.execute(delete(RetrievalRun).where(RetrievalRun.id.in_(runs)))
            for user_id in user_ids:
                user = session.get(User, user_id)
                if user is not None:
                    session.delete(user)
        for file_id in env.file_ids:
            session.execute(delete(FileObject).where(FileObject.id == file_id))
        session.execute(
            delete(AdminUser).where(AdminUser.id == env.admin_id)
        )
        session.commit()

    for key in env.object_keys:
        try:
            storage.remove_object(get_settings().minio_bucket_uploads, key)
        except Exception:  # noqa: BLE001
            pass
    if env.fake_vectors:
        try:
            MilvusKnowledgeIndex().delete_ids(
                get_settings().milvus_collection_knowledge, env.fake_vectors
            )
        except Exception:  # noqa: BLE001
            pass


def _sync(session, aggregate_ids: list[str], *, limit: int = 10):
    events = list(
        session.scalars(
            select(OutboxEvent.id).where(
                OutboxEvent.aggregate_id.in_(aggregate_ids),
                OutboxEvent.status.in_((STATUS_PENDING, STATUS_FAILED)),
            )
        ).all()
    )
    if events:
        return index_sync.process_pending_events(
            session, event_ids=events, limit=max(limit, len(events))
        )
    return index_sync.SyncReport()


def _ingest(
    env: KnowledgeEnv,
    session,
    file: FileObject,
    *,
    title: str,
    document=None,
    approve: bool = True,
):
    """登记并摄取文档；默认走完内容审核，使文档进入检索可见范围。"""
    admin = session.get(AdminUser, env.admin_id)
    if document is None:
        document, version, job = ingestion.create_document(
            session,
            admin,
            knowledge_base_public_id=env.base_id,
            file_public_id=file.public_id,
            title=title,
        )
    else:
        document, version, job = ingestion.create_version(
            session,
            document_public_id=document.public_id,
            file_public_id=file.public_id,
        )
    session.commit()
    outcome = ingestion.run_ingestion_job(session, job.public_id)
    assert outcome.status.value == "succeeded", outcome
    if approve:
        ingestion.review_document(
            session,
            admin,
            document_public_id=document.public_id,
            approved=True,
            comment="测试：内容审核通过",
        )
        session.commit()
    session.refresh(version)
    session.refresh(document)
    return document, version


def _register_user(env: KnowledgeEnv) -> dict[str, str]:
    identifier = f"139{new_uuid()[-12:].replace('-', '')[:8]}"
    env.account_ids.append(identifier)
    resp = client.post(
        "/api/v1/auth/register",
        json={"identifier": identifier, "password": "Str0ng!Passw0rd"},
    )
    assert resp.status_code == 201, resp.text
    return {"Authorization": f"Bearer {_data(resp)['access_token']}"}


# ------------------------------------------------------------------ 摄取与检索


def test_ingestion_publishes_and_retrieval_is_scoped(knowledge_env: KnowledgeEnv) -> None:
    env = knowledge_env
    with SessionLocal() as session:
        file, key, raw = _seed_file(session, SLEEP_DOC)
        env.object_keys.append(key)
        env.file_ids.append(file.id)
        document, version = _ingest(env, session, file, title="睡眠卫生测试文档")
        _sync(session, [version.public_id, document.public_id])
        session.refresh(version)
        session.refresh(document)

        assert document.status == DocumentStatus.ACTIVE
        assert document.published_version == 1
        assert version.status == DocumentVersionStatus.PUBLISHED
        assert version.chunk_count > 0
        # 原始文件只在 MinIO；MySQL 只有元数据与 Chunk 文本
        assert storage.get_bytes(
            version.source_bucket, version.source_object_key, max_bytes=1024 * 1024
        ) == raw
        chunks = list(
            session.scalars(
                select(KnowledgeChunk).where(KnowledgeChunk.version_id == version.id)
            ).all()
        )
        assert chunks and all(chunk.index_status == ChunkIndexStatus.SYNCED for chunk in chunks)
        assert any("咖啡因" in chunk.content for chunk in chunks)

        outcome = retrieval.retrieve(
            session,
            query="睡前喝咖啡会影响入睡吗",
            knowledge_base_public_ids=[env.base_id],
        )
        if outcome.run is not None:
            env.run_ids.append(outcome.run.id)
        assert outcome.quality in (RetrievalQuality.OK, RetrievalQuality.HIGH)
        assert outcome.citations
        assert outcome.citations[0].document_public_id == document.public_id
        assert "咖啡" in (outcome.context_block or "")
        assert outcome.run is not None and outcome.run.result_count == len(outcome.citations)

        scoped = retrieval.retrieve(
            session,
            query="睡前喝咖啡会影响入睡吗",
            knowledge_base_public_ids=[str(new_uuid())],
        )
        if scoped.run is not None:
            env.run_ids.append(scoped.run.id)
        assert scoped.quality == RetrievalQuality.NONE
        assert not scoped.citations
        session.commit()


def test_version_switch_and_delete_never_return_old_index(knowledge_env: KnowledgeEnv) -> None:
    env = knowledge_env
    storage_index = MilvusKnowledgeIndex()
    with SessionLocal() as session:
        first, key1, _ = _seed_file(session, SLEEP_DOC, filename="v1.md")
        env.object_keys.append(key1)
        env.file_ids.append(first.id)
        document, version1 = _ingest(env, session, first, title="版本切换测试")
        _sync(session, [version1.public_id, document.public_id])

        second, key2, _ = _seed_file(session, ANXIETY_DOC, filename="v2.md")
        env.object_keys.append(key2)
        env.file_ids.append(second.id)
        document, version2 = _ingest(env, session, second, title="版本切换测试", document=document)
        _sync(
            session,
            [version1.public_id, version2.public_id, document.public_id],
        )
        session.refresh(version1)
        session.refresh(version2)
        session.refresh(document)
        assert version1.status == DocumentVersionStatus.SUPERSEDED
        assert version2.status == DocumentVersionStatus.PUBLISHED
        assert document.published_version == 2

        stale = retrieval.retrieve(
            session,
            query="睡前喝咖啡会影响入睡吗",
            knowledge_base_public_ids=[env.base_id],
        )
        if stale.run is not None:
            env.run_ids.append(stale.run.id)
        assert not stale.citations
        assert stale.quality in (RetrievalQuality.NONE, RetrievalQuality.LOW)

        fresh = retrieval.retrieve(
            session,
            query="焦虑紧张时怎么做呼吸练习",
            knowledge_base_public_ids=[env.base_id],
        )
        if fresh.run is not None:
            env.run_ids.append(fresh.run.id)
        assert fresh.citations
        assert {citation.version for citation in fresh.citations} == {2}
        assert all("呼吸" in citation.snippet for citation in fresh.citations)

        ingestion.delete_document(session, document.public_id)
        _sync(session, [document.public_id, version1.public_id, version2.public_id])
        session.commit()

        after_delete = retrieval.retrieve(
            session,
            query="焦虑紧张时怎么做呼吸练习",
            knowledge_base_public_ids=[env.base_id],
        )
        if after_delete.run is not None:
            env.run_ids.append(after_delete.run.id)
        assert after_delete.quality == RetrievalQuality.NONE
        assert not after_delete.citations
        remaining = storage_index.query_ids(
            storage_index.knowledge_collection, f'document_id == "{document.public_id}"'
        )
        assert remaining == []
        session.commit()


# ------------------------------------------------------------------ 重试 / 对账 / 重建


class _FailingStore:
    def upsert_knowledge(self, records) -> int:
        raise VectorIndexError("milvus_unavailable", "模拟 Milvus 故障")

    def delete_version(self, version_public_id: str) -> None:
        return None

    def delete_document(self, document_public_id: str) -> None:
        return None

    def delete_memory(self, memory_public_id: str) -> None:
        return None


def test_outbox_retries_then_reconcile_repairs_index(knowledge_env: KnowledgeEnv) -> None:
    env = knowledge_env
    from mindcare.modules.platform import outbox

    with SessionLocal() as session:
        file, key, _ = _seed_file(session, SLEEP_DOC)
        env.object_keys.append(key)
        env.file_ids.append(file.id)
        document, version = _ingest(env, session, file, title="对账测试文档")
        _sync(session, [version.public_id, document.public_id])

        event = outbox.enqueue(
            session,
            aggregate_type="knowledge_version",
            aggregate_id=version.public_id,
            event_type="knowledge.version.index",
            payload={"version_id": version.public_id},
        )
        session.commit()
        event_id = event.id

        failed = index_sync.process_pending_events(
            session, event_ids=[event_id], store=_FailingStore(), limit=1
        )
        assert failed.failed == 1
        session.refresh(event)
        assert event.status == STATUS_FAILED
        assert event.attempts == 1
        assert event.last_error_code == "milvus_unavailable"

        later = event.available_at + timedelta(seconds=1)
        retried = index_sync.process_pending_events(
            session, event_ids=[event_id], now=later, limit=1
        )
        assert retried.published == 1
        session.refresh(event)
        assert event.last_error_code is None

        index = MilvusKnowledgeIndex()
        index.delete_version(version.public_id)
        report = index_sync.reconcile_index(session, store=index)
        assert report.missing_enqueued >= 1
        session.commit()
        _sync(session, [version.public_id, document.public_id])
        assert index.query_version_ids(version.public_id)

        fake_chunk_id = str(new_uuid())
        env.fake_vectors.append(fake_chunk_id)
        index.upsert_knowledge(
            [
                KnowledgeVector(
                    chunk_id=fake_chunk_id,
                    knowledge_base_id=env.base_id,
                    document_id=document.public_id,
                    version_id=version.public_id,
                    version_number=version.version,
                    chunk_index=9999,
                    content_hash="0" * 64,
                    vector=embed_text("过期向量"),
                )
            ]
        )
        report = index_sync.reconcile_index(session, store=index)
        assert report.stale_deleted >= 1
        assert fake_chunk_id not in index.query_version_ids(version.public_id)
        assert report.changed
        session.commit()


# ------------------------------------------------------------------ 管理端接口


def test_admin_api_and_rbac(knowledge_env: KnowledgeEnv) -> None:
    env = knowledge_env
    with SessionLocal() as session:
        file, key, _ = _seed_file(session, SLEEP_DOC, filename="api.md")
        bad_file, bad_key, _ = _seed_file(
            session,
            "普通附件",
            filename="chat.txt",
            purpose=FilePurpose.CHAT_ATTACHMENT,
            content_type="text/plain",
        )
        session.commit()
        env.object_keys.extend([key, bad_key])
        env.file_ids.extend([file.id, bad_file.id])
        file_id = file.public_id
        bad_file_id = bad_file.public_id

    created = client.post(
        "/api/v1/admin/knowledge/documents",
        headers=env.headers,
        json={
            "knowledge_base_id": env.base_id,
            "file_id": file_id,
            "title": "API 测试文档",
        },
    )
    assert created.status_code == 201, created.text
    assert _data(created)["status"] in {"queued", "running", "succeeded"}

    listing = client.get("/api/v1/admin/knowledge/documents", headers=env.headers)
    assert listing.status_code == 200, listing.text
    assert any(item["title"] == "API 测试文档" for item in _data(listing)["items"])

    forbidden = client.post(
        "/api/v1/admin/knowledge/bases",
        headers=env.readonly_headers,
        json={"name": "只读管理员不应创建"},
    )
    assert forbidden.status_code == 403, forbidden.text

    rejected = client.post(
        "/api/v1/admin/knowledge/documents",
        headers=env.headers,
        json={
            "knowledge_base_id": env.base_id,
            "file_id": bad_file_id,
            "title": "用途错误",
        },
    )
    assert rejected.status_code == 422, rejected.text


# ------------------------------------------------------------------ 对话引用


def test_chat_emits_citation_and_records_source(knowledge_env: KnowledgeEnv) -> None:
    env = knowledge_env
    with SessionLocal() as session:
        file, key, _ = _seed_file(session, SLEEP_DOC, filename="chat.md")
        env.object_keys.append(key)
        env.file_ids.append(file.id)
        document, version = _ingest(env, session, file, title="对话引用测试")
        _sync(session, [version.public_id, document.public_id])
        session.commit()

    headers = _register_user(env)
    conversation = client.post(
        "/api/v1/conversations",
        headers={**headers, "Idempotency-Key": str(new_uuid())},
        json={"title": "引用测试会话"},
    )
    assert conversation.status_code == 201, conversation.text
    conversation_public_id = _data(conversation)["public_id"]

    sent = client.post(
        f"/api/v1/conversations/{conversation_public_id}/messages",
        headers={**headers, "Idempotency-Key": str(new_uuid())},
        json={"content": "睡前喝咖啡会影响入睡吗？", "response_mode": "sync"},
    )
    assert sent.status_code == 200, sent.text
    result = _data(sent)
    execution_id = result["execution"]["public_id"]

    events = _events(
        client.get(
            f"/api/v1/agent-executions/{execution_id}/events?follow=false", headers=headers
        ).text
    )
    citations = [item["data"] for item in events if item["event"] == "citation"]
    assert citations, events
    assert all(item["source_type"] == "knowledge" for item in citations)
    assert all(item["message_id"] == result["assistant_message"]["public_id"] for item in citations)
    assert citations[0]["title"] == "对话引用测试"

    with SessionLocal() as session:
        execution_conversation = session.scalar(
            select(Conversation).where(Conversation.public_id == conversation_public_id)
        )
        assistant = session.scalar(
            select(Message).where(
                Message.public_id == result["assistant_message"]["public_id"]
            )
        )
        sources = list(
            session.scalars(
                select(MessageSource).where(MessageSource.message_id == assistant.id)
            ).all()
        )
        assert sources
        assert sources[0].source_ref == citations[0]["source_id"]
        run = session.scalar(
            select(RetrievalRun).where(RetrievalRun.message_id == assistant.id)
        )
        assert run is not None
        assert run.quality in (RetrievalQuality.OK, RetrievalQuality.HIGH)
        assert run.conversation_id == execution_conversation.id

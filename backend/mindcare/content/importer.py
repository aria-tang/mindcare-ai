"""内容包导入器（阶段 6）。

职责：
  1. 把 `content/packs` 中的知识文章写入 MinIO（真实文件对象）并走完整摄取流程；
  2. 按内容审核流程提交并批准，只有批准后的内容才会进入检索范围；
  3. 把 12 个结构化工具按「创建 → 提交 → 审核 → 设版本 → 发布」流程发布；
  4. 幂等：知识按 (知识域, 标题) 去重，工具按 code 去重，可重复执行。

不伪造成功：摄取失败会记录错误并抛错，不会把文档标记为已发布。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from mindcare.core.config import get_settings
from mindcare.core.logging import get_logger
from mindcare.modules.files.infrastructure import storage
from mindcare.modules.files.infrastructure.models import (
    FileLifecycleStatus,
    FileObject,
    FilePurpose,
    FileScanStatus,
    FileVisibility,
)
from mindcare.modules.identity.domain.enums import AdminRole, AdminStatus
from mindcare.modules.identity.infrastructure.models import AdminUser
from mindcare.modules.knowledge.application import index_sync, ingestion
from mindcare.modules.knowledge.domain.enums import DocumentStatus
from mindcare.modules.knowledge.infrastructure.models import KnowledgeBase, KnowledgeDocument
from mindcare.modules.tools.application import catalog
from mindcare.modules.tools.infrastructure.models import Tool, ToolCategory

log = get_logger("content.importer")

KNOWLEDGE_BASE_NAME = "MindCare 心理健康知识库"
KNOWLEDGE_BASE_DESCRIPTION = "6 个主题的心理健康科普内容，来源可追溯、经内容审核后发布。"
DEFAULT_REVIEW_COMMENT = (
    "内容审核通过：已核对来源与适用范围，未包含诊断结论、药物或剂量建议；"
    "正式上线前仍需临床顾问复核。"
)


class ContentImportError(RuntimeError):
    """导入失败（摄取失败、审核不通过等）。"""


@dataclass
class KnowledgeImportReport:
    created: int = 0
    skipped: int = 0
    approved: int = 0
    failed: list[str] = field(default_factory=list)
    indexed_events: int = 0

    def as_dict(self) -> dict:
        return {
            "created": self.created,
            "skipped": self.skipped,
            "approved": self.approved,
            "failed": list(self.failed),
            "indexed_events": self.indexed_events,
        }


@dataclass
class ToolImportReport:
    created: int = 0
    skipped: int = 0
    published: int = 0
    failed: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "created": self.created,
            "skipped": self.skipped,
            "published": self.published,
            "failed": list(self.failed),
        }


def resolve_admin(session: Session, username: str | None = None) -> AdminUser:
    """定位执行导入/审核的管理员账号（必须是启用状态）。"""
    stmt = select(AdminUser).where(AdminUser.status == AdminStatus.ACTIVE)
    if username:
        admin = session.scalar(stmt.where(AdminUser.username == username))
        if admin is None:
            raise ContentImportError(f"管理员账号不存在或已停用：{username}")
        return admin
    for role in (AdminRole.SUPER_ADMIN, AdminRole.CONTENT_REVIEWER, AdminRole.OPS):
        admin = session.scalar(stmt.where(AdminUser.role == role).order_by(AdminUser.id.asc()))
        if admin is not None:
            return admin
    raise ContentImportError("未找到可用的管理员账号，请先初始化管理员")


def _ensure_knowledge_base(session: Session, admin: AdminUser) -> KnowledgeBase:
    base = session.scalar(
        select(KnowledgeBase).where(KnowledgeBase.name == KNOWLEDGE_BASE_NAME)
    )
    if base is not None:
        return base
    return ingestion.create_base(
        session, admin, name=KNOWLEDGE_BASE_NAME, description=KNOWLEDGE_BASE_DESCRIPTION
    )


def _find_document(session: Session, base: KnowledgeBase, title: str) -> KnowledgeDocument | None:
    return session.scalar(
        select(KnowledgeDocument).where(
            KnowledgeDocument.knowledge_base_id == base.id,
            KnowledgeDocument.title == title,
            KnowledgeDocument.status != DocumentStatus.DELETED,
        )
    )


def _store_source_file(session: Session, *, slug: str, body: bytes) -> FileObject:
    """把文章正文写入 MinIO 并登记文件对象（purpose=knowledge_upload）。"""
    settings = get_settings()
    bucket = settings.minio_bucket_uploads
    sha256 = hashlib.sha256(body).hexdigest()
    object_key = f"content-packs/knowledge/{slug}-{sha256[:12]}.md"
    filename = f"{slug}.md"
    record = session.scalar(
        select(FileObject).where(
            FileObject.bucket_name == bucket, FileObject.object_key == object_key
        )
    )
    if record is None:
        storage.put_bytes(bucket, object_key, body, "text/markdown")
        record = FileObject(
            owner_user_id=None,
            bucket_name=bucket,
            object_key=object_key,
            original_filename=filename,
            content_type="text/markdown",
            size_bytes=len(body),
            sha256=sha256,
            purpose=FilePurpose.KNOWLEDGE_UPLOAD,
            visibility=FileVisibility.INTERNAL,
            scan_status=FileScanStatus.CLEAN,
            lifecycle_status=FileLifecycleStatus.ACTIVE,
        )
        session.add(record)
        session.flush()
    return record


def import_knowledge_pack(
    session: Session,
    admin: AdminUser,
    *,
    pack: dict,
    approve: bool = True,
    review_comment: str = DEFAULT_REVIEW_COMMENT,
    sync_index: bool = True,
) -> KnowledgeImportReport:
    """导入知识内容包；已存在的文档按标题跳过（幂等）。"""
    report = KnowledgeImportReport()
    base = _ensure_knowledge_base(session, admin)
    session.commit()

    for topic in pack["topics"]:
        for article in topic["articles"]:
            title = article["title"]
            existing = _find_document(session, base, title)
            if existing is not None:
                report.skipped += 1
                if approve and existing.review_status.value != "approved":
                    ingestion.review_document(
                        session,
                        admin,
                        document_public_id=existing.public_id,
                        approved=True,
                        comment=review_comment,
                    )
                    report.approved += 1
                    session.commit()
                continue
            try:
                body = article["body"].encode("utf-8")
                file = _store_source_file(session, slug=article["slug"], body=body)
                document, _, job = ingestion.create_document(
                    session,
                    admin,
                    knowledge_base_public_id=base.public_id,
                    file_public_id=file.public_id,
                    title=title,
                    source_title=article["source_title"],
                    source_publisher=article["source_publisher"],
                    source_url=article["source_url"],
                    source_published_on=date.fromisoformat(article["source_published_on"]),
                    applicable_scope=article["applicable_scope"],
                    copyright_note=article["copyright_note"],
                    tags=list(article["tags"]),
                )
                session.commit()

                outcome = ingestion.run_ingestion_job(session, job.public_id)
                if outcome.status.value != "succeeded":
                    raise ContentImportError(
                        f"摄取失败：{title}（{outcome.error_code or outcome.status.value}）"
                    )
                report.created += 1
                if approve:
                    ingestion.review_document(
                        session,
                        admin,
                        document_public_id=document.public_id,
                        approved=True,
                        comment=review_comment,
                    )
                    report.approved += 1
                session.commit()
            except (ContentImportError, IntegrityError, ValueError) as exc:
                session.rollback()
                report.failed.append(f"{title}: {exc}")
                log.warning("content.knowledge.import_failed", title=title, error=str(exc))

    if sync_index:
        sync_report = index_sync.process_pending_events(session)
        report.indexed_events = int(getattr(sync_report, "published", 0) or 0)
        session.commit()
    log.info("content.knowledge.imported", **report.as_dict())
    return report


def _ensure_category(session: Session, admin: AdminUser, category: dict) -> ToolCategory:
    row = session.scalar(select(ToolCategory).where(ToolCategory.code == category["code"]))
    if row is not None:
        return row
    return catalog.create_category(
        session,
        admin,
        code=category["code"],
        name=category["name"],
        description=category.get("description"),
        sort_order=int(category.get("sort_order", 0)),
    )


def import_tool_pack(
    session: Session,
    admin: AdminUser,
    *,
    pack: dict,
    approve: bool = True,
    review_comment: str = DEFAULT_REVIEW_COMMENT,
) -> ToolImportReport:
    """导入工具内容包并完成发布流程；已存在的工具按 code 跳过。"""
    report = ToolImportReport()
    categories = {item["code"]: _ensure_category(session, admin, item) for item in pack["categories"]}
    session.commit()

    for item in pack["tools"]:
        code = item["code"]
        existing = session.scalar(select(Tool).where(Tool.code == code))
        if existing is not None:
            report.skipped += 1
            continue
        try:
            tool = catalog.create_tool(
                session,
                admin,
                category_public_id=categories[item["category"]].public_id,
                code=code,
                name=item["name"],
                summary=item["summary"],
                description=item.get("description"),
                goal=item["goal"],
                risk_level=item["risk_level"],
                evidence_level=item["evidence_level"],
                difficulty=item["difficulty"],
                applicable_conditions=list(item["applicable_conditions"]),
                contraindications=item["contraindications"],
                estimated_duration_minutes=int(item["estimated_duration_minutes"]),
                tags=list(item["tags"]),
            )
            version = catalog.create_version(
                session,
                admin,
                tool_public_id=tool.public_id,
                version=item["version"],
                content=item["content"],
                prompt_template=item.get("prompt_template"),
                safety_notes=list(item["safety_notes"]),
                evidence_sources=list(item["evidence_sources"]),
            )
            catalog.submit_version(
                session, tool_public_id=tool.public_id, version_public_id=version.public_id
            )
            if approve:
                catalog.review_version(
                    session,
                    admin,
                    tool_public_id=tool.public_id,
                    version_public_id=version.public_id,
                    approved=True,
                    comment=review_comment,
                )
                catalog.set_current_version(
                    session,
                    admin,
                    tool_public_id=tool.public_id,
                    version_public_id=version.public_id,
                )
                catalog.publish_tool(session, admin, tool_public_id=tool.public_id)
                report.published += 1
            report.created += 1
            session.commit()
        except (IntegrityError, ValueError) as exc:
            session.rollback()
            report.failed.append(f"{code}: {exc}")
            log.warning("content.tools.import_failed", code=code, error=str(exc))

    log.info("content.tools.imported", **report.as_dict())
    return report

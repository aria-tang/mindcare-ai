"""文件应用服务：上传意图、完成确认、内容扫描、归属校验、访问审计。

链路（V2.3 §13.7.1 / 第十五部分）：
  1. POST /files/upload-intents 创建 pending 记录 + 短时预签名 PUT
  2. 客户端直传 MinIO
  3. POST /files/{id}/complete 服务端 stat + 内容扫描 -> clean
  4. clean 之后才允许下载与 Agent 引用

限制（用户确认口径）：
  - 仅放行 pdf / md / jpg / png
  - 前端限制 < 10MB，后台硬上限 20MB

扫描器口径（ADR-007）：扩展名白名单 + MIME 一致性 + 魔数 + 大小 + Markdown UTF-8，
**不是病毒扫描**；本机无 ClamAV，接入后只需替换 `scan` 相关实现。
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from mindcare.core.config import get_settings
from mindcare.modules.files.infrastructure.models import (
    FileAccessLog,
    FileLifecycleStatus,
    FileObject,
    FilePurpose,
    FileScanStatus,
)
from mindcare.modules.files.infrastructure.storage import (
    ObjectNotFound,
    get_bytes,
    presigned_get_url,
    presigned_put_url,
    remove_object,
    stat_object,
)
from mindcare.modules.identity.infrastructure.models import User
from mindcare.modules.identity.infrastructure.repository import ForbiddenError, NotFoundError
from mindcare.shared.utils.ids import new_uuid

UPLOAD_INTENT_TTL_SECONDS = 900
DOWNLOAD_URL_TTL_SECONDS = 600
# 预签名过期后再留一段容错窗口，才把未完成确认的 pending 意图判为过期
UPLOAD_INTENT_GRACE_SECONDS = 3600

# 扩展名 -> (允许的 MIME 集合, 魔数前缀)
_RULES: dict[str, tuple[set[str], bytes | None]] = {
    "pdf": ({"application/pdf"}, b"%PDF-"),
    "png": ({"image/png"}, b"\x89PNG\r\n\x1a\n"),
    "jpg": ({"image/jpeg"}, b"\xff\xd8\xff"),
    "jpeg": ({"image/jpeg"}, b"\xff\xd8\xff"),
    "md": ({"text/markdown", "text/plain", "text/x-markdown", "application/octet-stream"}, None),
}


class UploadRejected(ValueError):
    """上传被拒绝（扩展名 / 类型 / 大小 / 内容不合法）。"""


class FileNotReady(LookupError):
    """文件尚未通过扫描，不可下载或被引用。"""


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _extension(filename: str) -> str:
    if "." not in filename:
        raise UploadRejected("文件缺少扩展名")
    return filename.rsplit(".", 1)[1].lower()


def _normalize_mime(content_type: str | None) -> str:
    return (content_type or "application/octet-stream").split(";")[0].strip().lower()


def validate_declared(filename: str, content_type: str | None, size_bytes: int) -> str:
    """上传意图阶段的声明校验（无文件内容）。"""
    settings = get_settings()
    ext = _extension(filename)

    if ext not in settings.allowed_extensions:
        raise UploadRejected(
            f"不支持的文件类型 .{ext}，仅允许 {sorted(settings.allowed_extensions)}"
        )
    if size_bytes <= 0:
        raise UploadRejected("文件大小必须大于 0")
    if size_bytes > settings.upload_max_bytes:
        raise UploadRejected(
            f"文件超过服务端上限 {settings.upload_max_bytes // (1024 * 1024)}MB"
        )

    allowed_mimes, _ = _RULES.get(ext, (set(), None))
    declared = _normalize_mime(content_type)
    if content_type and allowed_mimes and declared not in allowed_mimes:
        raise UploadRejected(f"文件类型与扩展名不符：{content_type}")
    return ext


def validate_content(ext: str, content_type: str | None, data: bytes) -> None:
    """完成确认阶段的内容校验（魔数 / 编码 / 大小）。"""
    settings = get_settings()
    if len(data) == 0:
        raise UploadRejected("文件内容为空")
    if len(data) > settings.upload_max_bytes:
        raise UploadRejected(
            f"文件超过服务端上限 {settings.upload_max_bytes // (1024 * 1024)}MB"
        )

    allowed_mimes, magic = _RULES.get(ext, (set(), None))
    if content_type:
        base = _normalize_mime(content_type)
        if allowed_mimes and base not in allowed_mimes:
            raise UploadRejected(f"文件类型与内容不符：{content_type}")
    if magic is not None and not data.startswith(magic):
        raise UploadRejected("文件内容与扩展名不匹配（魔数校验失败）")
    if ext == "md":
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise UploadRejected("markdown 文件必须为 UTF-8 编码") from exc
        if "\x00" in text:
            raise UploadRejected("文件内容包含非法空字节")


def validate_upload(filename: str, content_type: str | None, data: bytes) -> str:
    """声明 + 内容一站式校验（服务端直传场景与单元测试使用）。"""
    ext = validate_declared(filename, content_type, len(data))
    validate_content(ext, content_type, data)
    return ext


def _audit(
    session: Session,
    record: FileObject,
    user: User | None,
    *,
    action: str,
    result: str = "allowed",
    request_id: str | None = None,
) -> None:
    session.add(
        FileAccessLog(
            file_object_id=record.id,
            actor_user_id=user.id if user is not None else None,
            action=action,
            result=result,
            request_id=request_id,
        )
    )


def get_scoped_file(session: Session, user: User, public_id: str) -> FileObject:
    """按归属读取文件；不存在/已删除 404，越权 403。"""
    record = session.scalar(select(FileObject).where(FileObject.public_id == public_id))
    if record is None or record.lifecycle_status == FileLifecycleStatus.DELETED:
        raise NotFoundError("文件不存在")
    if record.owner_user_id != user.id:
        raise ForbiddenError("禁止访问其他用户的文件")
    return record


def create_upload_intent(
    session: Session,
    user: User,
    *,
    filename: str,
    content_type: str | None,
    size_bytes: int,
    purpose: FilePurpose = FilePurpose.CHAT_ATTACHMENT,
) -> tuple[FileObject, str, int]:
    """创建上传意图，返回 (记录, 预签名 PUT URL, 有效秒数)。"""
    settings = get_settings()
    ext = validate_declared(filename, content_type, size_bytes)
    bucket = settings.minio_bucket_uploads
    # 对象键不含任何个人信息，仅用公共 ID
    object_key = f"users/{user.public_id}/{new_uuid()}.{ext}"
    mime = _normalize_mime(content_type)
    if mime == "application/octet-stream":
        mime = {
            "pdf": "application/pdf",
            "png": "image/png",
            "jpg": "image/jpeg",
            "jpeg": "image/jpeg",
            "md": "text/markdown",
        }[ext]

    url = presigned_put_url(
        bucket, object_key, content_type=mime, expires_seconds=UPLOAD_INTENT_TTL_SECONDS
    )
    record = FileObject(
        owner_user_id=user.id,
        bucket_name=bucket,
        object_key=object_key,
        original_filename=filename,
        content_type=mime,
        size_bytes=size_bytes,
        purpose=purpose,
        scan_status=FileScanStatus.PENDING,
        lifecycle_status=FileLifecycleStatus.ACTIVE,
    )
    session.add(record)
    session.flush()
    _audit(session, record, user, action="upload_intent")
    return record, url, UPLOAD_INTENT_TTL_SECONDS


def resign_upload_target(record: FileObject) -> tuple[str, int]:
    """为既有上传意图重新签发预签名 PUT（幂等重放用，URL 不落库）。"""
    if (
        record.scan_status != FileScanStatus.PENDING
        or record.lifecycle_status != FileLifecycleStatus.ACTIVE
    ):
        raise UploadRejected("上传意图已失效，请用新的 Idempotency-Key 重新申请")
    url = presigned_put_url(
        record.bucket_name,
        record.object_key,
        content_type=record.content_type,
        expires_seconds=UPLOAD_INTENT_TTL_SECONDS,
    )
    return url, UPLOAD_INTENT_TTL_SECONDS


def _reject_object(session: Session, record: FileObject) -> None:
    record.scan_status = FileScanStatus.REJECTED
    record.lifecycle_status = FileLifecycleStatus.DELETED
    record.deleted_at = _utcnow()
    try:
        remove_object(record.bucket_name, record.object_key)
    except Exception:  # noqa: BLE001 - 清理失败不掩盖扫描结论
        pass
    session.flush()


def complete_upload(
    session: Session, user: User, public_id: str, *, request_id: str | None = None
) -> FileObject:
    """完成确认：校验对象存在/大小/类型 + 内容扫描，通过则标记 clean。"""
    settings = get_settings()
    record = get_scoped_file(session, user, public_id)

    if record.scan_status == FileScanStatus.CLEAN:
        return record  # 幂等：重复确认直接返回

    try:
        stat = stat_object(record.bucket_name, record.object_key)
    except ObjectNotFound as exc:
        raise UploadRejected("对象尚未上传到存储，无法完成确认") from exc

    size = int(stat.size)
    if size != record.size_bytes:
        _audit(session, record, user, action="complete", result="denied", request_id=request_id)
        _reject_object(session, record)
        raise UploadRejected("对象大小与上传意图不一致")

    mime = _normalize_mime(getattr(stat, "content_type", None) or record.content_type)
    data = get_bytes(record.bucket_name, record.object_key, max_bytes=settings.upload_max_bytes)
    ext = _extension(record.original_filename or record.object_key)
    try:
        validate_content(ext, mime, data)
    except UploadRejected:
        _audit(session, record, user, action="complete", result="denied", request_id=request_id)
        _reject_object(session, record)
        raise

    record.content_type = mime
    record.sha256 = hashlib.sha256(data).hexdigest()
    etag = getattr(stat, "etag", None)
    record.etag = str(etag).strip('"')[:128] if etag else None
    record.scan_status = FileScanStatus.CLEAN
    _audit(session, record, user, action="complete", request_id=request_id)
    session.flush()
    return record


def list_files(session: Session, user: User) -> list[FileObject]:
    """仅返回已通过扫描且未删除的文件。"""
    return list(
        session.scalars(
            select(FileObject)
            .where(
                FileObject.owner_user_id == user.id,
                FileObject.scan_status == FileScanStatus.CLEAN,
                FileObject.lifecycle_status == FileLifecycleStatus.ACTIVE,
            )
            .order_by(FileObject.created_at.desc())
        ).all()
    )


def create_download_url(
    session: Session,
    user: User,
    public_id: str,
    *,
    request_id: str | None = None,
    expires_seconds: int = DOWNLOAD_URL_TTL_SECONDS,
) -> str:
    record = get_scoped_file(session, user, public_id)
    if record.scan_status != FileScanStatus.CLEAN:
        _audit(session, record, user, action="download", result="denied", request_id=request_id)
        raise FileNotReady("文件尚未通过扫描，暂不可下载")
    url = presigned_get_url(record.bucket_name, record.object_key, expires_seconds=expires_seconds)
    _audit(session, record, user, action="download", request_id=request_id)
    return url


def delete_file(session: Session, user: User, public_id: str, *, request_id: str | None = None) -> None:
    """标记删除：active -> deleting -> deleted（对象先删，元数据后置删除态）。"""
    record = get_scoped_file(session, user, public_id)
    record.lifecycle_status = FileLifecycleStatus.DELETING
    session.flush()
    remove_object(record.bucket_name, record.object_key)
    record.lifecycle_status = FileLifecycleStatus.DELETED
    record.deleted_at = _utcnow()
    _audit(session, record, user, action="delete", request_id=request_id)
    session.flush()


def expire_stale_upload_intents(
    session: Session,
    *,
    older_than_seconds: int = UPLOAD_INTENT_TTL_SECONDS + UPLOAD_INTENT_GRACE_SECONDS,
    now: datetime | None = None,
    limit: int = 500,
) -> int:
    """把超过上传窗口仍停在 pending 的意图标记为 deleted，并清理残留对象。

    只处理 `scan_status=pending` 且 `lifecycle_status=active` 的记录（走
    `ix_file_objects_scan_created` 索引）：clean / rejected 属于正常业务数据，
    不在此处清理。调用方负责提交事务。
    """
    cutoff = (now or _utcnow()) - timedelta(seconds=older_than_seconds)
    records = list(
        session.scalars(
            select(FileObject)
            .where(
                FileObject.scan_status == FileScanStatus.PENDING,
                FileObject.lifecycle_status == FileLifecycleStatus.ACTIVE,
                FileObject.created_at < cutoff,
            )
            .order_by(FileObject.created_at)
            .limit(limit)
        ).all()
    )
    expired_at = _utcnow()
    for record in records:
        # 先置 deleting 再删对象，避免对象删除失败时记录仍显示可确认
        record.lifecycle_status = FileLifecycleStatus.DELETING
        session.flush()
        try:
            remove_object(record.bucket_name, record.object_key)
        except Exception:  # noqa: BLE001 - 对象通常尚未上传，失败不阻断清理
            pass
        record.lifecycle_status = FileLifecycleStatus.DELETED
        record.deleted_at = expired_at
        _audit(session, record, None, action="expire")
    session.flush()
    return len(records)

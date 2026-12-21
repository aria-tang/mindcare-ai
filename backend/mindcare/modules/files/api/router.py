"""文件模块 HTTP 接口（上传意图 -> 直传 -> 完成确认 -> 下载/删除）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from mindcare.core.config import get_settings
from mindcare.modules.files.application.service import (
    DOWNLOAD_URL_TTL_SECONDS,
    FileNotReady,
    UploadRejected,
    complete_upload,
    create_download_url,
    create_upload_intent,
    delete_file,
    get_scoped_file,
    list_files,
    resign_upload_target,
)
from mindcare.modules.files.infrastructure.models import FileObject, FilePurpose
from mindcare.modules.identity.api.deps import current_user, db_session
from mindcare.modules.identity.infrastructure.models import User
from mindcare.modules.identity.infrastructure.repository import ForbiddenError, NotFoundError
from mindcare.modules.platform.idempotency import (
    IdempotencyConflict,
    IdempotencyInProgress,
    IdempotencyKey,
    begin,
    request_digest,
)
from mindcare.modules.platform.idempotency import complete as complete_idempotency

router = APIRouter(prefix="/api/v1/files", tags=["files"])


class FileOut(BaseModel):
    public_id: str
    original_filename: str | None
    content_type: str
    size_bytes: int
    sha256: str | None
    purpose: str
    scan_status: str
    lifecycle_status: str


class UploadIntentIn(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    size_bytes: int = Field(gt=0)
    content_type: str | None = Field(default=None, max_length=127)
    purpose: FilePurpose = FilePurpose.CHAT_ATTACHMENT


class UploadTargetOut(BaseModel):
    url: str
    method: str = "PUT"
    headers: dict[str, str]
    expires_in_seconds: int


class UploadIntentOut(BaseModel):
    file: FileOut
    upload: UploadTargetOut


class DownloadOut(BaseModel):
    url: str
    expires_in_seconds: int


class LimitsOut(BaseModel):
    allowed_extensions: list[str]
    frontend_max_bytes: int
    server_max_bytes: int


def _out(record: FileObject) -> FileOut:
    return FileOut(
        public_id=record.public_id,
        original_filename=record.original_filename,
        content_type=record.content_type,
        size_bytes=record.size_bytes,
        sha256=record.sha256,
        purpose=record.purpose.value,
        scan_status=record.scan_status.value,
        lifecycle_status=record.lifecycle_status.value,
    )


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def _require_idempotency_key(value: str | None) -> str:
    key = (value or "").strip()
    if not key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "idempotency_key_required", "message": "该接口必须提供 Idempotency-Key"},
        )
    if len(key) > 128:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "invalid_idempotency_key", "message": "Idempotency-Key 过长"},
        )
    return key


def _idempotency_failure(exc: Exception) -> HTTPException:
    if isinstance(exc, IdempotencyConflict):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "idempotency_conflict", "message": str(exc)},
        )
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={"code": "idempotency_in_progress", "message": str(exc), "retryable": True},
    )


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, NotFoundError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "not_found", "message": str(exc)},
        )
    if isinstance(exc, ForbiddenError):
        return HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "forbidden", "message": str(exc)},
        )
    if isinstance(exc, FileNotReady):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "file_not_ready", "message": str(exc), "retryable": True},
        )
    if isinstance(exc, UploadRejected):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "upload_rejected", "message": str(exc)},
        )
    raise exc


@router.get("/limits", response_model=LimitsOut)
def limits() -> LimitsOut:
    settings = get_settings()
    return LimitsOut(
        allowed_extensions=sorted(settings.allowed_extensions),
        frontend_max_bytes=settings.upload_frontend_max_bytes,
        server_max_bytes=settings.upload_max_bytes,
    )


@router.post("/upload-intents", response_model=UploadIntentOut, status_code=status.HTTP_201_CREATED)
def upload_intent(
    payload: UploadIntentIn,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> UploadIntentOut:
    """创建上传意图（幂等：同一 Key + 同一请求体不会产生重复 pending 记录）。"""
    key = _require_idempotency_key(idempotency_key)
    scope = f"user:{user.public_id}:POST:/api/v1/files/upload-intents"
    digest = request_digest(payload.model_dump())
    try:
        outcome = begin(session, scope=scope, key=key, digest=digest)
    except (IdempotencyConflict, IdempotencyInProgress) as exc:
        raise _idempotency_failure(exc) from exc

    if outcome.replayed and outcome.payload:
        # 重放：复用同一 file_id，只重新签发预签名 URL（URL 不落库）
        try:
            record = get_scoped_file(session, user, outcome.payload["file_public_id"])
            url, expires = resign_upload_target(record)
        except UploadRejected as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"code": "upload_intent_expired", "message": str(exc)},
            ) from exc
        except (NotFoundError, ForbiddenError) as exc:
            raise _http_error(exc) from exc
        return UploadIntentOut(
            file=_out(record),
            upload=UploadTargetOut(
                url=url,
                headers={"Content-Type": record.content_type},
                expires_in_seconds=expires,
            ),
        )

    try:
        record, url, expires = create_upload_intent(
            session,
            user,
            filename=payload.filename,
            content_type=payload.content_type,
            size_bytes=payload.size_bytes,
            purpose=payload.purpose,
        )
    except UploadRejected as exc:
        # 失败补偿：不留下占用中的幂等键，客户端可修正请求体后重试
        session.rollback()
        row = session.get(IdempotencyKey, outcome.row.id)
        if row is not None:
            session.delete(row)
            session.commit()
        raise _http_error(exc) from exc
    body = UploadIntentOut(
        file=_out(record),
        upload=UploadTargetOut(
            url=url,
            headers={"Content-Type": record.content_type},
            expires_in_seconds=expires,
        ),
    )
    complete_idempotency(
        session,
        outcome.row,
        response_status=201,
        payload={"file_public_id": record.public_id},
    )
    return body


@router.post("/{public_id}/complete", response_model=FileOut)
def complete(
    public_id: str,
    request: Request,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> FileOut:
    try:
        record = complete_upload(
            session, user, public_id, request_id=_request_id(request)
        )
    except (NotFoundError, ForbiddenError, UploadRejected) as exc:
        session.commit()  # 保留拒绝结论与审计
        raise _http_error(exc) from exc
    session.commit()
    return _out(record)


@router.get("", response_model=list[FileOut])
def list_mine(
    user: User = Depends(current_user), session: Session = Depends(db_session)
) -> list[FileOut]:
    return [_out(item) for item in list_files(session, user)]


@router.get("/{public_id}/download-url", response_model=DownloadOut)
def download_url(
    public_id: str,
    request: Request,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> DownloadOut:
    try:
        url = create_download_url(session, user, public_id, request_id=_request_id(request))
    except (NotFoundError, ForbiddenError, FileNotReady) as exc:
        session.commit()  # 保留拒绝审计
        raise _http_error(exc) from exc
    session.commit()
    return DownloadOut(url=url, expires_in_seconds=DOWNLOAD_URL_TTL_SECONDS)


@router.delete("/{public_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove(
    public_id: str,
    request: Request,
    user: User = Depends(current_user),
    session: Session = Depends(db_session),
) -> None:
    try:
        delete_file(session, user, public_id, request_id=_request_id(request))
    except (NotFoundError, ForbiddenError) as exc:
        session.rollback()
        raise _http_error(exc) from exc
    session.commit()

"""MinIO 对象存储访问层。"""

from __future__ import annotations

import io
from datetime import timedelta

from minio import Minio
from minio.error import S3Error

from mindcare.core.config import get_settings

_client: Minio | None = None


class ObjectNotFound(LookupError):
    """对象在 Bucket 中不存在。"""


def get_client() -> Minio:
    global _client
    if _client is None:
        settings = get_settings()
        _client = Minio(
            settings.minio_endpoint,
            access_key=settings.minio_access_key_reference,
            secret_key=settings.minio_secret_key_reference,
            secure=False,
        )
    return _client


def ensure_buckets(*buckets: str) -> None:
    client = get_client()
    for bucket in buckets:
        if not client.bucket_exists(bucket):
            client.make_bucket(bucket)


def put_bytes(bucket: str, key: str, data: bytes, content_type: str) -> None:
    client = get_client()
    ensure_buckets(bucket)
    client.put_object(bucket, key, io.BytesIO(data), length=len(data), content_type=content_type)


def presigned_put_url(
    bucket: str, key: str, *, content_type: str, expires_seconds: int = 900
) -> str:
    """签发短时上传 URL（仅允许 PUT 指定对象键）。"""
    ensure_buckets(bucket)
    return get_client().presigned_put_object(
        bucket, key, expires=timedelta(seconds=expires_seconds)
    )


def presigned_get_url(bucket: str, key: str, *, expires_seconds: int = 600) -> str:
    return get_client().presigned_get_object(
        bucket, key, expires=timedelta(seconds=expires_seconds)
    )


def stat_object(bucket: str, key: str):
    """读取对象元信息；不存在抛 ObjectNotFound。"""
    try:
        return get_client().stat_object(bucket, key)
    except S3Error as exc:
        if exc.code in {"NoSuchKey", "NoSuchObject", "NoSuchBucket"}:
            raise ObjectNotFound(f"对象不存在: {bucket}/{key}") from exc
        raise


def get_bytes(bucket: str, key: str, *, max_bytes: int) -> bytes:
    """读取对象内容（用于完成确认时扫描），超过 max_bytes 抛 ValueError。"""
    response = get_client().get_object(bucket, key)
    try:
        data = response.read(max_bytes + 1)
    finally:
        response.close()
        response.release_conn()
    if len(data) > max_bytes:
        raise ValueError("对象超过服务端上限")
    return data


def remove_object(bucket: str, key: str) -> None:
    get_client().remove_object(bucket, key)

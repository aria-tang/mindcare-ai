"""Milvus 向量索引适配（V2.3 §5.3：Milvus 仅存向量与必要元数据）。

设计原则：
  - 只保存 `public_id` 与过滤字段（知识域/文档/版本/用户），不保存正文；
  - 所有写入都是幂等 upsert，删除按主键或版本/文档过滤表达式；
  - 索引失败抛 `VectorIndexError`，由 Outbox 发布器统一重试与死信；
  - 检索侧必须回 MySQL 校验版本与状态，Milvus 不承担事实判定。
"""

from __future__ import annotations

from dataclasses import dataclass

from pymilvus import MilvusClient

from mindcare.core.config import get_settings
from mindcare.core.logging import get_logger

log = get_logger("knowledge.vector_store")

BATCH_SIZE = 500
MAX_PAGE = 1000


class VectorIndexError(RuntimeError):
    """向量索引不可用/操作失败；`code` 供 Outbox 记录 last_error_code。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class KnowledgeVector:
    chunk_id: str
    knowledge_base_id: str
    document_id: str
    version_id: str
    version_number: int
    chunk_index: int
    content_hash: str
    vector: list[float]


@dataclass(frozen=True)
class MemoryVector:
    memory_id: str
    user_id: str
    version: int
    vector: list[float]


class MilvusKnowledgeIndex:
    """知识 Chunk 与记忆向量的 Milvus 客户端封装。"""

    def __init__(
        self,
        *,
        uri: str | None = None,
        knowledge_collection: str | None = None,
        memory_collection: str | None = None,
        dim: int | None = None,
        timeout: float | None = None,
    ) -> None:
        settings = get_settings()
        self.uri = uri or settings.milvus_uri
        self.knowledge_collection = knowledge_collection or settings.milvus_collection_knowledge
        self.memory_collection = memory_collection or settings.milvus_collection_memory
        self.dim = dim or settings.embedding_dim
        self.timeout = timeout or settings.milvus_timeout_seconds
        self._client: MilvusClient | None = None

    # ------------------------------------------------------------ 连接与集合

    def client(self) -> MilvusClient:
        if self._client is None:
            try:
                self._client = MilvusClient(uri=self.uri, timeout=self.timeout)
            except Exception as exc:  # noqa: BLE001 - 连接失败统一归类为不可用
                raise VectorIndexError("milvus_unavailable", "向量索引连接失败") from exc
        return self._client

    def _ensure(self, collection: str, primary_field: str, max_length: int) -> None:
        client = self.client()
        try:
            if client.has_collection(collection):
                return
            client.create_collection(
                collection_name=collection,
                dimension=self.dim,
                primary_field_name=primary_field,
                id_type="string",
                max_length=max_length,
                vector_field_name="embedding",
                metric_type="COSINE",
                auto_id=False,
                consistency_level="Strong",
            )
        except Exception as exc:  # noqa: BLE001
            raise VectorIndexError("milvus_collection_error", "向量集合创建失败") from exc

    def ensure_collections(self) -> None:
        self._ensure(self.knowledge_collection, "chunk_id", 36)
        self._ensure(self.memory_collection, "memory_id", 36)

    def _has(self, collection: str) -> bool:
        try:
            return bool(self.client().has_collection(collection))
        except Exception as exc:  # noqa: BLE001
            raise VectorIndexError("milvus_unavailable", "向量索引不可用") from exc

    # ------------------------------------------------------------ 写入/删除

    def upsert_knowledge(self, records: list[KnowledgeVector]) -> int:
        if not records:
            return 0
        self._ensure(self.knowledge_collection, "chunk_id", 36)
        rows = [
            {
                "chunk_id": record.chunk_id,
                "embedding": record.vector,
                "knowledge_base_id": record.knowledge_base_id,
                "document_id": record.document_id,
                "version_id": record.version_id,
                "version_number": record.version_number,
                "chunk_index": record.chunk_index,
                "content_hash": record.content_hash,
            }
            for record in records
        ]
        for start in range(0, len(rows), BATCH_SIZE):
            batch = rows[start : start + BATCH_SIZE]
            try:
                self.client().upsert(self.knowledge_collection, data=batch)
            except Exception as exc:  # noqa: BLE001
                raise VectorIndexError("milvus_upsert_failed", "向量写入失败") from exc
        return len(rows)

    def upsert_memories(self, records: list[MemoryVector]) -> int:
        if not records:
            return 0
        self._ensure(self.memory_collection, "memory_id", 36)
        rows = [
            {
                "memory_id": record.memory_id,
                "embedding": record.vector,
                "user_id": record.user_id,
                "version": record.version,
            }
            for record in records
        ]
        for start in range(0, len(rows), BATCH_SIZE):
            batch = rows[start : start + BATCH_SIZE]
            try:
                self.client().upsert(self.memory_collection, data=batch)
            except Exception as exc:  # noqa: BLE001
                raise VectorIndexError("milvus_upsert_failed", "记忆向量写入失败") from exc
        return len(rows)

    def delete_ids(self, collection: str, ids: list[str]) -> int:
        if not ids:
            return 0
        if not self._has(collection):
            return 0
        for start in range(0, len(ids), BATCH_SIZE):
            batch = ids[start : start + BATCH_SIZE]
            try:
                self.client().delete(collection, ids=batch)
            except Exception as exc:  # noqa: BLE001
                raise VectorIndexError("milvus_delete_failed", "向量删除失败") from exc
        return len(ids)

    def delete_by(self, collection: str, expression: str) -> None:
        if not self._has(collection):
            return
        try:
            self.client().delete(collection, filter=expression)
        except Exception as exc:  # noqa: BLE001
            raise VectorIndexError("milvus_delete_failed", "向量删除失败") from exc

    def delete_version(self, version_public_id: str) -> None:
        self.delete_by(self.knowledge_collection, f'version_id == "{version_public_id}"')

    def delete_document(self, document_public_id: str) -> None:
        self.delete_by(self.knowledge_collection, f'document_id == "{document_public_id}"')

    def delete_memory(self, memory_public_id: str) -> None:
        self.delete_ids(self.memory_collection, [memory_public_id])

    # ------------------------------------------------------------ 查询

    def search(
        self,
        vector: list[float],
        *,
        expression: str | None = None,
        limit: int = 20,
    ) -> list[tuple[str, float]]:
        if not self._has(self.knowledge_collection):
            return []
        kwargs: dict = {
            "data": [vector],
            "limit": max(1, limit),
            "output_fields": ["chunk_id"],
            "search_params": {"metric_type": "COSINE"},
        }
        if expression:
            kwargs["filter"] = expression
        try:
            result = self.client().search(self.knowledge_collection, **kwargs)
        except Exception as exc:  # noqa: BLE001
            raise VectorIndexError("milvus_search_failed", "向量检索失败") from exc
        hits = result[0] if result else []
        return [
            (
                str(hit.get("id") or (hit.get("entity") or {}).get("chunk_id")),
                float(hit.get("distance", 0.0)),
            )
            for hit in hits
        ]

    def search_memories(
        self, vector: list[float], *, user_id: str, limit: int = 20
    ) -> list[tuple[str, float]]:
        if not self._has(self.memory_collection):
            return []
        try:
            result = self.client().search(
                self.memory_collection,
                data=[vector],
                limit=max(1, limit),
                filter=f'user_id == "{user_id}"',
                output_fields=["memory_id"],
                search_params={"metric_type": "COSINE"},
            )
        except Exception as exc:  # noqa: BLE001
            raise VectorIndexError("milvus_search_failed", "记忆向量检索失败") from exc
        hits = result[0] if result else []
        return [(str(hit.get("id")), float(hit.get("distance", 0.0))) for hit in hits]

    def query_ids(
        self, collection: str, expression: str | None = None, *, primary_field: str = "chunk_id"
    ) -> list[str]:
        """列出集合内主键（对账/重建用），按页拉取。"""
        if not self._has(collection):
            return []
        ids: list[str] = []
        offset = 0
        while True:
            try:
                page = self.client().query(
                    collection,
                    filter=expression or f'{primary_field} != ""',
                    output_fields=[primary_field],
                    limit=MAX_PAGE,
                    offset=offset,
                )
            except Exception as exc:  # noqa: BLE001
                raise VectorIndexError("milvus_query_failed", "向量索引查询失败") from exc
            rows = list(page)
            ids.extend(str(row[primary_field]) for row in rows if primary_field in row)
            if len(rows) < MAX_PAGE:
                return ids
            offset += MAX_PAGE

    def query_version_ids(self, version_public_id: str) -> list[str]:
        return self.query_ids(
            self.knowledge_collection, f'version_id == "{version_public_id}"'
        )

    def drop_knowledge_collection(self) -> None:
        """仅测试/重建使用：删除整个知识集合（随后可全量重建）。"""
        if self._has(self.knowledge_collection):
            try:
                self.client().drop_collection(self.knowledge_collection)
            except Exception as exc:  # noqa: BLE001
                raise VectorIndexError("milvus_drop_failed", "向量集合删除失败") from exc


def default_index() -> MilvusKnowledgeIndex:
    return MilvusKnowledgeIndex()

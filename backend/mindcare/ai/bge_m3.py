"""本地 BGE-M3 dense Embedding 适配器（Phase 2）。

约束：
  - 只做本地推理，不调用外部 Embedding API（数据不出本机）；
  - 模型按 (路径, 设备) 做进程内单例加载，避免每个请求重复初始化；
  - 向量维度必须与配置 `EMBEDDING_DIM` 一致，不一致视为不可用（禁止混用维度）；
  - 加载失败抛 `EmbeddingUnavailableError`，由检索层降级为 unavailable，
    不伪造引用、不阻断普通情绪对话。

首期只启用 dense 向量（1024 维）；sparse/ColBERT 需要另行设计 Milvus 字段与融合检索。
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from mindcare.core.config import Settings, get_settings
from mindcare.core.logging import get_logger

log = get_logger("ai.bge_m3")


class EmbeddingUnavailableError(RuntimeError):
    """本地模型不可用（缺路径、缺依赖、加载失败、维度不符）。"""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


_lock = threading.Lock()
_runtime: Any | None = None
_runtime_signature: tuple[str, str] | None = None


def _resolve_path(raw: str) -> Path:
    path = Path(raw)
    return path if path.is_absolute() else (Path.cwd() / path)


def get_model(settings: Settings | None = None) -> Any:
    """按配置返回进程内单例模型；失败抛 EmbeddingUnavailableError。"""
    global _runtime, _runtime_signature

    current = settings or get_settings()
    raw_path = current.embedding_model_path.strip()
    signature = (raw_path, current.embedding_device)
    if _runtime is not None and _runtime_signature == signature:
        return _runtime

    with _lock:
        if _runtime is not None and _runtime_signature == signature:
            return _runtime
        if not raw_path:
            raise EmbeddingUnavailableError("embedding_model_path_missing")
        model_path = _resolve_path(raw_path)
        if not model_path.exists():
            raise EmbeddingUnavailableError("embedding_model_path_not_found")
        try:
            from FlagEmbedding import BGEM3FlagModel
        except Exception as exc:  # noqa: BLE001 - 依赖缺失统一视为不可用
            raise EmbeddingUnavailableError("embedding_runtime_unavailable") from exc
        try:
            model = BGEM3FlagModel(
                str(model_path),
                use_fp16=current.embedding_use_fp16,
                device=current.embedding_device,
            )
        except Exception as exc:  # noqa: BLE001 - 加载失败统一视为不可用
            raise EmbeddingUnavailableError("embedding_model_load_failed") from exc
        _runtime = model
        _runtime_signature = signature
        log.info(
            "ai.embedding.loaded",
            model=current.embedding_model,
            model_version=current.embedding_model_version,
            device=current.embedding_device,
            dim=current.embedding_dim,
        )
        return model


def encode_dense(
    texts: list[str], *, expected_dim: int | None = None, settings: Settings | None = None
) -> list[list[float]]:
    """批量编码 dense 向量；空输入直接返回空列表。"""
    if not texts:
        return []
    current = settings or get_settings()
    model = get_model(current)
    try:
        output = model.encode(
            list(texts),
            batch_size=current.embedding_batch_size,
            max_length=current.embedding_max_length,
            return_dense=True,
            return_sparse=False,
            return_colbert_vecs=False,
        )
    except Exception as exc:  # noqa: BLE001 - 推理失败统一视为不可用
        raise EmbeddingUnavailableError("embedding_inference_failed") from exc

    dense = output.get("dense_vecs") if isinstance(output, dict) else None
    if dense is None:
        raise EmbeddingUnavailableError("embedding_output_invalid")
    vectors = [[float(value) for value in row] for row in dense]
    dim = expected_dim or current.embedding_dim
    for vector in vectors:
        if len(vector) != dim:
            raise EmbeddingUnavailableError("embedding_dim_mismatch")
    return vectors


def reset_runtime() -> None:
    """仅供测试：清空单例，便于切换配置重新加载。"""
    global _runtime, _runtime_signature
    with _lock:
        _runtime = None
        _runtime_signature = None

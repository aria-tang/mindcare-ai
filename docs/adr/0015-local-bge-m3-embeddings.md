# ADR 记录：本地 BGE-M3 Embedding 与版本化 Milvus 集合（Phase 2）

依据实施文档 `MindCare_AI_PRD_Tech_Implementation_V1.0.md` §4.2 与 Phase 2。

## ADR-0015 本地 BGE-M3 dense 向量替换 `local-hash-v1`，索引集合按版本命名

- 状态：Accepted
- 日期：2026-12-22
- 背景：
  - 原 `ai/embeddings.py` 只有确定性哈希词袋（`local-hash-v1`，256 维），
    对中文近义表达几乎无召回能力，检索质量不足以支撑 RAG。
  - 本地已就绪 BGE-M3 模型目录（`models/embedding/bge-m3`，2.27GB pytorch 权重）；
    产品要求 Embedding 不出本机。
  - `EMBEDDING_DIM=256` 与 BGE-M3 dense 输出的 1024 维不一致，Milvus 集合维度
    在建表时固化，只改配置不改集合会导致维度冲突。
- 决策：
  - 新增 `ai/bge_m3.py`：FlagEmbedding `BGEM3FlagModel` 本地推理，
    按 (模型路径, 设备) 做进程内单例加载；批量编码、`max_length`、`batch_size` 可配。
  - 维度强校验：输出向量长度必须等于 `EMBEDDING_DIM`（默认 1024），
    否则抛 `EmbeddingUnavailableError`，检索层转为 `embedding_unavailable` 降级，
    不伪造引用、不阻断普通情绪对话。
  - `ai/embeddings.py` 改为按 `EMBEDDING_MODEL` 分派：
    `bge-m3` → 本地模型；`local-hash-v1` → 原哈希实现（保留给离线单测/回退）。
    `EMBEDDING_MODEL` 动态读取，不再使用模块级常量。
  - Milvus 集合版本化：`MILVUS_COLLECTION_KNOWLEDGE=mindcare_knowledge_chunks_bge_m3_v1`、
    `MILVUS_COLLECTION_MEMORY=mindcare_memory_vectors_bge_m3_v1`。
    旧集合（256 维）保留不写入，作为回滚路径；确认新索引稳定后再手工下线。
  - 索引同步统一按 `settings.embedding_dim` 编码；历史 Chunk 的旧维度记录
    由 `/api/v1/admin/knowledge/index/rebuild` 全量重建刷新。
  - `BGE_M3_MODEL_PATH` 通过 `AliasChoices` 映射到 `embedding_model_path`，
    沿用本地既有变量名，不让用户重复配置。
  - 测试侧 `tests/conftest.py` 强制 `EMBEDDING_MODEL=local-hash-v1`、`EMBEDDING_DIM=256`
    并使用独立集合名（`*_testhash`），单测不加载 2.27GB 模型、不污染真实索引。
- 影响：
  - 单次编码在 CPU 上明显慢于哈希实现（启动加载约 6s，批量编码按 batch=8 生效）；
    检索链路只在需要 RAG 时触发，需关注对话 P95（Phase 7 性能测试）。
  - venv 依赖：`torch 2.7.0+cpu`、`FlagEmbedding 1.4.0`、`transformers 4.57.6` 等，
    当前由本地 `F:\EduAgent\.venv` 复制而来，**`uv.lock` 尚未登记**，
    下一阶段必须把依赖写入 `pyproject.toml`/锁文件，避免环境不可复现。
  - 未实现：sparse/ColBERT 混合检索与融合重排；检索评测集（需 Phase 6 内容就绪）。
  - 回滚：`EMBEDDING_MODEL=local-hash-v1`、`EMBEDDING_DIM=256`、
    集合名切回旧值即可恢复，无需数据迁移（向量可重建）。

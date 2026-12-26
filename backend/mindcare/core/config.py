"""统一应用配置（pydantic-settings）。

所有环境变量集中在此读取，禁止业务模块直接使用 os.environ。
变量名与默认值对齐总文档 §7.7。
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application
    app_env: str = "development"
    app_public_url: str = "http://localhost:8000"
    app_secret_reference: str = "local-dev-secret-reference"
    app_log_level: str = "INFO"
    app_log_json: bool = False

    # Database（MySQL 8.x，utf8mb4）
    database_url: str = (
        "mysql+pymysql://mindcare_app:CHANGE_ME@127.0.0.1:3306/mindcare?charset=utf8mb4"
    )

    # Redis / Celery
    redis_cache_url: str = "redis://127.0.0.1:6379/0"
    celery_broker_url: str = "redis://127.0.0.1:6379/1"
    celery_result_backend: str = "redis://127.0.0.1:6379/2"
    # 测试环境置 true：任务在调用进程内同步执行，不依赖独立 Worker
    celery_task_always_eager: bool = False
    chat_task_soft_time_limit_seconds: int = 120
    chat_task_hard_time_limit_seconds: int = 180
    chat_sync_wait_seconds: int = 30

    # LangGraph Checkpointer（ADR-030）
    # backend=redis 需要 Redis Stack / Redis 8（RedisJSON + RediSearch）；
    # 开发机若不可用则降级为进程内内存实现（生产环境禁止降级）。
    checkpoint_backend: str = "redis"
    checkpoint_redis_url: str = "redis://127.0.0.1:6390/0"
    checkpoint_ttl_minutes: int = 1440

    # 阶段 5：受控能力 / HITL / 节点级预算
    # 待确认动作的有效期：超时后一律不执行，必须由用户重新发起
    agent_hitl_timeout_minutes: int = 30
    # 单个受控节点的执行预算（秒）：超出即中止，不提交副作用
    agent_node_timeout_seconds: float = 5.0
    # 可重试故障的节点级最大尝试次数与退避间隔（秒）
    agent_node_max_attempts: int = 2
    agent_node_retry_backoff_seconds: float = 0.2

    # MinIO
    minio_endpoint: str = "127.0.0.1:9000"
    minio_access_key_reference: str = "CHANGE_ME"
    minio_secret_key_reference: str = "CHANGE_ME"
    minio_bucket_uploads: str = "mindcare-uploads"
    minio_bucket_processed: str = "mindcare-processed"

    # Milvus（仅存向量与必要元数据，可从 MySQL 重建）
    milvus_uri: str = "http://127.0.0.1:19530"
    milvus_timeout_seconds: float = 10.0
    # 版本化集合：模型/维度变更必须换集合名，禁止新旧维度混用（Phase 2）
    milvus_collection_knowledge: str = "mindcare_knowledge_chunks_bge_m3_v1"
    milvus_collection_memory: str = "mindcare_memory_vectors_bge_m3_v1"

    # Knowledge / RAG（Phase 2：本地 BGE-M3 dense 向量 + 本地 rerank，不调用外部模型）
    embedding_model: str = "bge-m3"
    embedding_model_version: str = "1.0"
    # 本地模型目录（沿用 .env 现有变量名 BGE_M3_MODEL_PATH）；留空视为不可用
    embedding_model_path: str = Field(
        default="", validation_alias=AliasChoices("BGE_M3_MODEL_PATH", "EMBEDDING_MODEL_PATH")
    )
    embedding_device: str = "cpu"
    embedding_batch_size: int = 8
    embedding_max_length: int = 512
    embedding_use_fp16: bool = False
    embedding_dim: int = 1024
    knowledge_chunk_size: int = 400
    knowledge_chunk_overlap: int = 60
    knowledge_retrieval_top_k: int = 8
    knowledge_context_max_chunks: int = 3
    knowledge_min_relevance: float = 0.25
    knowledge_high_relevance: float = 0.65
    knowledge_rerank_vector_weight: float = 0.6
    # Outbox 发布器：退避重试与死信上限（§5.3）
    outbox_publish_batch_size: int = 50
    outbox_max_attempts: int = 5
    outbox_backoff_base_seconds: float = 5.0

    # Model Gateway（ADR-0014：默认使用真实模型，stub 仅用于单元测试）
    model_provider: str = "deepseek"
    model_profile: str = "conversation_default"
    # 留空表示使用 Provider 自身的默认模型名（deepseek → `deepseek_model`）
    model_name: str = ""
    model_version: str = "2026.12"
    model_timeout_seconds: float = 60.0
    model_max_attempts: int = 2
    model_retry_backoff_seconds: float = 0.5
    model_credential_reference: str = "DEEPSEEK_API_KEY"

    # 真实模型接入（DeepSeek OpenAI-compatible）
    # 密钥只从环境/Secret 注入；禁止写入代码、日志、测试输出或仓库
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-chat"

    # 多轮上下文：仅注入最近若干条历史，控制 Token 与隐私暴露面
    conversation_history_max_messages: int = 10
    conversation_history_max_chars: int = 4000

    # Conversation Memory（MySQL 关键词 + Milvus 向量混合检索）
    memory_auto_save_normal: bool = True
    memory_retrieval_limit: int = 5
    memory_context_max_items: int = 3
    memory_summary_min_messages: int = 6
    # 混合召回：关键词候选 × 倍率、向量 Top-K；Milvus/Embedding 不可用时自动降级为关键词
    memory_hybrid_enabled: bool = True
    memory_keyword_candidate_multiplier: int = 4
    memory_vector_top_k: int = 20
    # 相关性评分（初始实验参数，评估集就绪后继续校准）：
    # score = 0.35 × keyword + 0.50 × vector + 0.10 × type + 0.05 × freshness
    memory_score_weight_keyword: float = 0.35
    memory_score_weight_vector: float = 0.50
    memory_score_weight_type: float = 0.10
    memory_score_weight_freshness: float = 0.05
    # 注入门限：>= high 高相关注入；>= cautious 谨慎注入；< cautious 丢弃。
    # 说明：keyword 权重仅 0.35，关键词单路候选理论上限 0.50；向量不可用时
    # reranker 会按剩余信号归一化权重，避免「Milvus 降级仍可召回」失效。
    # 证据门槛的关键词阈值取 0.45：记忆正文是模板化改写（"用户喜欢…"），
    # 真实表述（"最近…感到…"）词面覆盖率天然偏低，0.50 会漏掉正常改写。
    memory_inject_high_threshold: float = 0.60
    memory_inject_cautious_threshold: float = 0.40
    # 证据门槛：至少一路信号足够强才允许进入注入，避免仅靠 type/freshness 基线
    # 把无关记忆强行召回
    memory_strong_keyword_threshold: float = 0.45
    memory_strong_vector_threshold: float = 0.75
    # 时效性半衰期（天）：越久未确认的记忆 freshness 越低
    memory_freshness_half_life_days: int = 180

    # Tool Library / Recommendation（阶段 8：本地规则排序，不调用外部模型）
    tool_recommendation_limit: int = 3
    # 用户拒绝后的抑制期（天）：期内不再推荐同一工具（不反复施压）
    tool_recommendation_suppression_days: int = 30

    # Proactive Care（阶段 10：站内通知；频控默认值不是已验证的产品 SLA）
    care_default_timezone: str = "Asia/Shanghai"
    care_quiet_hours_start: str = "22:00"
    care_quiet_hours_end: str = "08:00"
    care_daily_limit: int = 2
    care_weekly_limit: int = 7
    care_min_interval_hours: int = 4
    # 调度：单批认领上限、定时计划展开窗口、补跑宽限与对账阈值
    care_dispatch_batch_size: int = 50
    care_plan_horizon_hours: int = 24
    care_catchup_minutes: int = 15
    care_stale_running_minutes: int = 15
    care_task_max_attempts: int = 3
    care_retry_backoff_seconds: int = 60
    # 投递前 Safety 复核的回看窗口（小时）
    care_safety_lookback_hours: int = 24

    # Observability
    otel_exporter_otlp_endpoint: str = "http://127.0.0.1:4317"

    # JWT（密钥仅通过环境变量/Secret 注入，不写入代码与仓库）
    jwt_secret: str = "CHANGE_ME"
    jwt_issuer: str = "mindcare-ai"
    jwt_algorithm: str = "HS256"
    access_token_ttl_minutes: int = 30
    refresh_token_ttl_days: int = 7
    admin_access_token_ttl_minutes: int = 15
    admin_refresh_token_ttl_hours: int = 8

    # 文件上传：前台限制 10MB，后台硬上限 20MB；扩展名白名单
    upload_frontend_max_bytes: int = 10 * 1024 * 1024
    upload_max_bytes: int = 20 * 1024 * 1024
    upload_allowed_extensions: str = "pdf,md,jpg,png"

    @property
    def allowed_extensions(self) -> set[str]:
        return {item.strip().lower() for item in self.upload_allowed_extensions.split(",") if item.strip()}

    @property
    def effective_model_name(self) -> str:
        """实际生效的模型名：显式配置优先，否则回落到 Provider 默认模型名。"""
        if self.model_name.strip():
            return self.model_name.strip()
        if self.model_provider == "deepseek":
            return self.deepseek_model
        return "mindcare-stub-v0"

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """进程内单例配置。"""
    return Settings()

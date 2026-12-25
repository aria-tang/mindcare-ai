"""Celery 应用（对话回合生成走 `ai` 队列，见 V2.3 §4.8 / §7.6）。

队列划分沿用文档建议：`safety` / `critical` / `default` / `ai` / `file` /
`indexing` / `notification` / `maintenance`。当前启用 `ai`、`indexing`、
`notification`（主动关怀调度）与 `maintenance`（过期数据清理，见 §19.2）。
"""

from __future__ import annotations

from celery import Celery

from mindcare.core.config import get_settings

settings = get_settings()

celery_app = Celery(
    "mindcare",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=[
        "mindcare.modules.care.tasks",
        "mindcare.modules.conversation.tasks",
        "mindcare.modules.knowledge.tasks",
        "mindcare.modules.maintenance.tasks",
        "mindcare.modules.memory.tasks",
    ],
)

celery_app.conf.update(
    task_default_queue="ai",
    task_routes={
        "mindcare.chat.execute_turn": {"queue": "ai"},
        "mindcare.knowledge.ingest_version": {"queue": "indexing"},
        "mindcare.knowledge.publish_outbox": {"queue": "indexing"},
        "mindcare.knowledge.reconcile_index": {"queue": "indexing"},
        "mindcare.memory.publish_outbox": {"queue": "indexing"},
        "mindcare.maintenance.purge_expired": {"queue": "maintenance"},
        "mindcare.care.dispatch_due": {"queue": "notification"},
    },
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    # 长任务：晚确认 + 单预取，避免 Worker 崩溃丢任务、避免长任务占满预取
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_soft_time_limit=settings.chat_task_soft_time_limit_seconds,
    task_time_limit=settings.chat_task_hard_time_limit_seconds,
    broker_connection_retry_on_startup=True,
    # 测试环境可置 true：任务在调用进程内同步执行
    task_always_eager=settings.celery_task_always_eager,
    task_eager_propagates=False,
    result_expires=3600,
    # 过期数据清理：每小时一次，投递到 maintenance 队列（低优先级、限速）；
    # expires 略小于调度间隔，避免 Worker 积压后补跑已无意义的旧任务
    beat_schedule={
        "maintenance.purge-expired": {
            "task": "mindcare.maintenance.purge_expired",
            "schedule": 3600.0,
            "options": {"queue": "maintenance", "expires": 3000},
        },
        # Outbox 发布器：30s 一次，消费知识/记忆索引事件（§5.3）
        "knowledge.publish-outbox": {
            "task": "mindcare.knowledge.publish_outbox",
            "schedule": 30.0,
            "options": {"queue": "indexing", "expires": 25},
        },
        # 索引对账：每小时一次（缺失补索引、多余删除、状态回写）
        "knowledge.reconcile-index": {
            "task": "mindcare.knowledge.reconcile_index",
            "schedule": 3600.0,
            "options": {"queue": "indexing", "expires": 3000},
        },
        # 记忆索引 Outbox 消费者：30s 一次，只处理 memory.index.* 事件
        "memory.publish-outbox": {
            "task": "mindcare.memory.publish_outbox",
            "schedule": 30.0,
            "options": {"queue": "indexing", "expires": 25},
        },
        # 主动关怀调度：每分钟一次（展开定时计划、对账卡住任务、投递到期任务）；
        # expires 略小于间隔，避免积压后补跑一堆已过期调度
        "care.dispatch-due": {
            "task": "mindcare.care.dispatch_due",
            "schedule": 60.0,
            "options": {"queue": "notification", "expires": 50},
        },
    },
)

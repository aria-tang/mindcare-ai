"""对话回合 Celery 任务（V2.3 §4.8 / §7.6）。

任务只做「消费 + 转交」：真正的生成逻辑在 executor.py，便于不经队列直接测试。
路由由 `celery_app.conf.task_routes` 固定到 `ai` 队列；不自动重试（ADR-015）：
生成失败已由执行器写入终态与 error 事件，重试会与幂等/事件序号冲突。
"""

from __future__ import annotations

from mindcare.core.celery_app import celery_app
from mindcare.modules.conversation.application.executor import execute_turn


@celery_app.task(name="mindcare.chat.execute_turn")
def execute_turn_task(execution_public_id: str) -> str:
    """执行一轮对话回复生成，返回最终执行状态。"""
    return execute_turn(execution_public_id)

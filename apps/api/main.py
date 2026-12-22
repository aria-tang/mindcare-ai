"""FastAPI 应用入口。

Step 1：仅提供 /health 冒烟端点与配置 / 日志装配，后续阶段逐步挂载模块路由。
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI

from mindcare.core.config import get_settings
from mindcare.core.http import RequestIdMiddleware, ResponseEnvelopeMiddleware
from mindcare.core.logging import configure_logging, get_logger
from mindcare.modules.admin.api.router import router as admin_console_router
from mindcare.modules.care.api.router import router as care_router
from mindcare.modules.consent.api.router import router as consent_router
from mindcare.modules.conversation.api.router import router as conversation_router
from mindcare.modules.emotion.api.router import router as emotion_router
from mindcare.modules.files.api.router import router as files_router
from mindcare.modules.growth.api.router import router as growth_router
from mindcare.modules.identity.api.router import admin_router, me_router, user_router
from mindcare.modules.knowledge.api.router import router as knowledge_router
from mindcare.modules.memory.api.router import router as memory_router
from mindcare.modules.notification.api.router import router as notification_router
from mindcare.modules.practice.api.router import router as practice_router
from mindcare.modules.tools.api.router import admin_router as tools_admin_router
from mindcare.modules.tools.api.router import user_router as tools_user_router

settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging(log_level=settings.app_log_level, as_json=settings.app_log_json)
    log = get_logger("api")
    log.info("api.startup", app_env=settings.app_env)
    yield
    log.info("api.shutdown")


app = FastAPI(title="MindCare AI", version="0.1.0", lifespan=lifespan)
# 顺序：先加封装（内层），再加 request_id（外层），保证封装能读到 request_id
app.add_middleware(ResponseEnvelopeMiddleware)
app.add_middleware(RequestIdMiddleware)
app.include_router(user_router)
app.include_router(admin_router)
app.include_router(me_router)
app.include_router(files_router)
app.include_router(conversation_router)
app.include_router(consent_router)
app.include_router(memory_router)
app.include_router(emotion_router)
app.include_router(growth_router)
app.include_router(knowledge_router)
app.include_router(tools_admin_router)
app.include_router(tools_user_router)
app.include_router(practice_router)
app.include_router(care_router)
app.include_router(notification_router)
app.include_router(admin_console_router)


@app.get("/health", tags=["system"])
async def health() -> dict:
    return {"status": "ok", "app_env": settings.app_env}

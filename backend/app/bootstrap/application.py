from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.router import api_router
from app.config import Settings
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware, UnhandledErrorMiddleware
from app.infrastructure.database.session import create_database


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """标记本阶段应用基础设施的可用窗口。"""
    settings = app.state.settings
    database = create_database(settings) if settings.database_url is not None else None
    app.state.database = database
    app.state.ready = True
    try:
        yield
    finally:
        app.state.ready = False
        app.state.database = None
        if database is not None:
            await database.close()


def create_app(settings: Settings | None = None) -> FastAPI:
    """装配 FastAPI 应用，允许测试显式注入独立配置。"""
    settings = settings if settings is not None else Settings()
    configure_logging(settings)

    app = FastAPI(
        title=settings.app_name,
        description="企业差旅智能平台 API",
        version="0.1.0",
        debug=settings.debug,
        lifespan=lifespan,
        docs_url="/docs" if settings.show_docs else None,
        redoc_url="/redoc" if settings.show_docs else None,
    )
    app.state.settings = settings
    app.state.ready = False
    app.state.database = None

    register_exception_handlers(app)
    app.include_router(api_router, prefix=settings.api_v1_prefix)

    # 最后添加的中间件位于最外层，请求 ID 覆盖 CORS 预检与错误响应。
    app.add_middleware(UnhandledErrorMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allowed_origins,
        allow_credentials=settings.cors_allow_credentials,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
        expose_headers=["X-Request-ID"],
    )
    app.add_middleware(RequestContextMiddleware)
    return app

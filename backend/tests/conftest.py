from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient

from app.bootstrap.application import create_app
from app.config import Settings
from app.core.errors import BusinessError

ALLOWED_ORIGIN = "http://localhost:5173"


@pytest.fixture
def settings() -> Settings:
    """采用本地测试配置，开启一个明确的 CORS 来源。"""
    return Settings(
        _env_file=None,
        app_env="test",
        debug=False,
        api_v1_prefix="/api/v1",
        docs_enabled=True,
        log_level="INFO",
        log_format="json",
        cors_allowed_origins=[ALLOWED_ORIGIN],
        cors_allow_credentials=False,
        database_url=None,
        database_migration_url=None,
        redis_url=None,
    )


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    """将异常触发端点限制在测试实例内。"""
    application = create_app(settings)

    @application.get("/test/validate")
    async def validate(quantity: int) -> int:
        return quantity

    @application.get("/test/business")
    async def business() -> None:
        raise BusinessError(40901, "Request conflicts with current state", status_code=409)

    @application.get("/test/http")
    async def http_error() -> None:
        raise HTTPException(401, detail="internal-token", headers={"WWW-Authenticate": "Bearer"})

    @application.get("/test/unexpected")
    async def unexpected() -> None:
        raise RuntimeError("private SQL and secret-token")

    return application


@pytest.fixture
def anyio_backend() -> str:
    """通过 asyncio 执行 HTTPX 异步测试。"""
    return "asyncio"


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    """运行应用 Lifespan，用 HTTPX 在进程内调用真实 ASGI 应用。"""
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as test_client,
    ):
        yield test_client

import json
import logging
from io import StringIO
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from app.bootstrap.application import create_app
from app.config import Settings
from app.core.logging import request_id_context

pytestmark = pytest.mark.anyio


async def test_factory_and_openapi(app: FastAPI, client: AsyncClient) -> None:
    assert app.state.ready is True
    response = await client.get("/openapi.json")
    assert response.status_code == 200
    assert "/api/v1/health/live" in response.json()["paths"]
    assert (await client.get("/docs")).status_code == 200


async def test_liveness_and_envelope(client: AsyncClient) -> None:
    response = await client.get("/api/v1/health/live")
    assert response.status_code == 200
    assert response.json() == {
        "code": 0,
        "message": "success",
        "data": {"status": "alive"},
        "request_id": response.headers["X-Request-ID"],
    }


async def test_readiness_reports_unconfigured_database(client: AsyncClient) -> None:
    response = await client.get("/api/v1/health/ready")
    assert response.status_code == 503
    assert response.json() == {
        "code": 50302,
        "message": "PostgreSQL not configured",
        "data": None,
        "request_id": response.headers["X-Request-ID"],
    }


async def test_readiness_requires_lifespan(app: FastAPI) -> None:
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        assert (await client.get("/api/v1/health/ready")).status_code == 503
        async with app.router.lifespan_context(app):
            assert (await client.get("/api/v1/health/ready")).json()["code"] == 50302
        assert app.state.ready is False


async def test_readiness_queries_configured_database(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.database_url = SecretStr("postgresql://app_runtime@127.0.0.1/test")
    settings.redis_url = SecretStr("redis://127.0.0.1:6379/0")
    database = AsyncMock()
    database.ping.side_effect = [False, True, True]
    redis = AsyncMock()
    redis.ping.side_effect = [True, False]
    allocations = []

    def allocate(config: Settings) -> AsyncMock:
        allocations.append(config)
        return database

    monkeypatch.setattr("app.bootstrap.application.create_database", allocate)
    monkeypatch.setattr("app.bootstrap.application.create_async_redis", lambda _: redis)
    app = create_app(settings)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client,
    ):
        assert (await client.get("/api/v1/health/ready")).json()["code"] == 50303
        healthy = await client.get("/api/v1/health/ready")
        assert healthy.status_code == 200
        assert healthy.json()["data"]["checks"]["postgresql"] == "available"
        assert healthy.json()["data"]["checks"]["redis"] == "available"
        assert (await client.get("/api/v1/health/ready")).json()["code"] == 50305
        assert (await client.get("/api/v1/health/live")).status_code == 200
    assert database.ping.await_count == 3
    database.close.assert_awaited_once()
    redis.aclose.assert_awaited_once()
    assert allocations == [settings]


async def test_redis_probe_distinguishes_missing_config(client: AsyncClient) -> None:
    response = await client.get("/api/v1/health/redis")
    assert response.status_code == 503
    assert response.json()["code"] == 50304


async def test_request_id_is_unique_and_ignores_client_value(client: AsyncClient) -> None:
    first = await client.get("/api/v1/health/live", headers={"X-Request-ID": "untrusted"})
    second = await client.get("/api/v1/health/live")
    identifiers = [response.headers["X-Request-ID"] for response in (first, second)]
    assert len(set(identifiers)) == 2
    assert all(UUID(value).version == 4 for value in identifiers)
    assert request_id_context.get() == "-"


async def test_validation_error_discards_input(client: AsyncClient) -> None:
    response = await client.get("/test/validate", params={"quantity": "private-input"})
    assert response.status_code == 422
    assert response.json() == {
        "code": 40001,
        "message": "Invalid request",
        "data": None,
        "request_id": response.headers["X-Request-ID"],
    }


async def test_business_error_and_http_error(client: AsyncClient) -> None:
    business = await client.get("/test/business")
    assert business.status_code == 409
    assert business.json()["code"] == 40901
    denied = await client.get("/test/http")
    assert denied.status_code == 401
    assert denied.headers["WWW-Authenticate"] == "Bearer"
    assert denied.json()["message"] == "Unauthorized"
    assert "internal-token" not in denied.text
    missing = await client.get("/no-such-route")
    assert missing.status_code == 404
    assert missing.json()["request_id"] == missing.headers["X-Request-ID"]


async def test_unknown_exception_is_safe_and_correlated(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stream = StringIO()
    handler = next(
        handler
        for handler in logging.getLogger("app").handlers
        if handler.name == "travel-app-stream"
    )
    monkeypatch.setattr(handler, "stream", stream)
    origin = "http://localhost:5173"
    response = await client.get(
        "/test/unexpected",
        params={"token": "query-secret"},
        headers={"Origin": origin, "Cookie": "sid=cookie-secret"},
    )
    request_id = response.headers["X-Request-ID"]
    assert response.status_code == 500
    assert response.headers["Access-Control-Allow-Origin"] == origin
    assert response.json() == {
        "code": 50000,
        "message": "Internal server error",
        "data": None,
        "request_id": request_id,
    }

    output = stream.getvalue()
    assert all(
        value not in output
        for value in ("secret-token", "private SQL", "query-secret", "cookie-secret")
    )
    records = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    error, access = records
    assert error["request_id"] == access["request_id"] == request_id
    assert error["exception_type"] == "RuntimeError"
    assert any("unexpected" in frame for frame in error["stack"])
    assert access["status_code"] == 500
    assert access["duration_ms"] >= 0


async def test_cors_only_accepts_configured_origins(client: AsyncClient) -> None:
    path = "/api/v1/health/live"
    headers = {"Access-Control-Request-Method": "GET"}
    allowed = await client.options(path, headers={**headers, "Origin": "http://localhost:5173"})
    assert allowed.status_code == 200
    assert allowed.headers["Access-Control-Allow-Origin"] == "http://localhost:5173"
    assert UUID(allowed.headers["X-Request-ID"]).version == 4
    denied = await client.options(
        path, headers={**headers, "Origin": "https://denied.example.test"}
    )
    assert denied.status_code == 400
    assert "Access-Control-Allow-Origin" not in denied.headers
    assert "X-Request-ID" in denied.headers


def test_app_factory_does_not_duplicate_log_handler(settings: Settings) -> None:
    create_app(settings)
    create_app(settings)
    handlers = [
        handler
        for handler in logging.getLogger("app").handlers
        if handler.name == "travel-app-stream"
    ]
    assert len(handlers) == 1

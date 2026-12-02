from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from app.bootstrap.application import create_app
from app.config import Settings


def test_settings_environment_and_dotenv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dot_env = tmp_path / ".env"
    dot_env.write_text("APP_NAME=Dotenv app\nPORT=8123\n", encoding="utf-8")
    monkeypatch.delenv("APP_NAME", raising=False)
    monkeypatch.setenv("PORT", "8124")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", '["https://travel.example.test"]')

    settings = Settings(_env_file=dot_env)
    assert settings.app_name == "Dotenv app"
    assert settings.port == 8124
    assert settings.cors_allowed_origins == ["https://travel.example.test"]


def test_production_requires_safe_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SECRET_KEY", raising=False)
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        Settings(_env_file=None, app_env="production", debug=False)
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        Settings(_env_file=None, app_env="production", debug=False, secret_key="x" * 32)


def test_cors_rejects_credentials_with_wildcard() -> None:
    with pytest.raises(ValidationError, match="CORS_ALLOW_CREDENTIALS"):
        Settings(
            _env_file=None,
            app_env="test",
            cors_allow_credentials=True,
            cors_allowed_origins=["*"],
        )


@pytest.mark.anyio
async def test_production_defaults_hide_docs() -> None:
    # 仅作为测试夹具使用，生产环境禁止复用。
    test_secret = "test-only-fixture-not-for-any-deployment-123"
    app = create_app(
        Settings(
            _env_file=None,
            app_env="production",
            debug=False,
            docs_enabled=None,
            secret_key=test_secret,
        )
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client,
    ):
        assert (await client.get("/docs")).status_code == 404
        assert (await client.get("/redoc")).status_code == 404
        assert (await client.get("/openapi.json")).status_code == 200

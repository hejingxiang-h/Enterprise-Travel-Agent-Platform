"""验证普通 Celery 启动拒绝数据库凭据，避免误读取共享配置。"""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import SecretStr

from app.config import Settings
from app.workers.celery_app import create_celery_app

_ENTRYPOINT = Path(__file__).resolve().parents[2] / "docker-entrypoint.py"


@pytest.mark.parametrize(
    "name",
    [
        "COMPOSE_APP_RUNTIME_PASSWORD",
        "COMPOSE_APP_MIGRATOR_PASSWORD",
        "DATABASE_URL",
        "DATABASE_MIGRATION_URL",
        "WORKER_ENTRY_DATABASE_URL",
        "POSTGRES_PASSWORD_FILE",
        "PGPASSFILE",
    ],
)
def test_redis_only_entrypoint_rejects_forwarded_database_config(name):
    value = "synthetic-baseline-sensitive-value"
    result = subprocess.run(
        [sys.executable, str(_ENTRYPOINT), "python", "-m", "app.workers", "worker"],
        env={**os.environ, name: value},
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 1
    assert "Database credentials are forbidden in the Redis-only service" in result.stderr
    assert value not in result.stdout + result.stderr


def test_celery_settings_ignore_dotenv(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_MIGRATION_URL", raising=False)
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:6379/0")
    monkeypatch.setenv("CELERY_BROKER_URL", "redis://127.0.0.1:6379/1")
    monkeypatch.setenv("CELERY_RESULT_BACKEND", "redis://127.0.0.1:6379/2")
    (tmp_path / ".env").write_text(
        "DATABASE_URL=postgresql+asyncpg://app_runtime@127.0.0.1/synthetic\n",
        encoding="utf-8",
    )
    with create_celery_app() as app:
        assert app.platform_settings.database_url is None
        assert app.platform_settings.database_migration_url is None


@pytest.mark.parametrize("name", ["database_url", "database_migration_url"])
def test_celery_rejects_explicit_database_settings(name):
    settings = Settings(
        _env_file=None,
        **{name: SecretStr("postgresql+asyncpg://example@127.0.0.1/synthetic")},
    )
    with pytest.raises(ValueError, match="requires no PostgreSQL credentials"):
        create_celery_app(settings)

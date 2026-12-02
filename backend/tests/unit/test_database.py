from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from asyncpg import InvalidPasswordError
from pydantic import SecretStr, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.pool import AsyncAdaptedQueuePool

from app.config import Settings
from app.infrastructure.database.session import (
    DatabaseUnavailable,
    _check_role,
    _reset_connection,
    create_database,
)
from app.infrastructure.database.tenant_context import AuthenticatedTenant, tenant_transaction
from app.infrastructure.database.vectors import inspect_vector_extension

pytestmark = pytest.mark.anyio


def test_settings_validate_and_separate_postgres_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://app_runtime@127.0.0.1/runtime")
    monkeypatch.setenv("DATABASE_MIGRATION_URL", "postgresql+asyncpg://migrator@127.0.0.1/runtime")
    settings = Settings(_env_file=None, app_env="test")
    runtime = settings.postgres_url()
    migration = settings.postgres_url(migration=True)
    assert runtime is not None and runtime.drivername == "postgresql+asyncpg"
    assert migration is not None and migration.username == "migrator"
    assert runtime.username == "app_runtime"
    with pytest.raises(ValidationError) as invalid:
        Settings(_env_file=None, database_url=SecretStr("mysql://user:private@host/db"))
    assert "private" not in str(invalid.value)


async def test_engine_pool_and_request_session_lifetime(settings: Settings) -> None:
    settings.database_url = SecretStr("postgresql://app_runtime@127.0.0.1/test")
    settings.database_pool_size = 2
    database = create_database(settings)
    closed = []

    class RecordingSession(AsyncSession):
        async def close(self) -> None:
            closed.append(self)
            await super().close()

    database.session_factory = async_sessionmaker(database.engine, class_=RecordingSession)
    try:
        assert database.engine.url.drivername == "postgresql+asyncpg"
        assert isinstance(database.engine.pool, AsyncAdaptedQueuePool)
        assert database.engine.pool.size() == 2
        with pytest.raises(ValueError, match="test failure"):
            async with database.session() as first:
                await first.begin()
                async with database.session() as second:
                    assert first is not second
                raise ValueError("test failure")
        assert closed == [second, first]
        assert not first.in_transaction()
        assert database.engine.pool.checkedout() == 0
    finally:
        await database.close()


@pytest.mark.parametrize("failure", [OSError, InvalidPasswordError])
async def test_connection_failure_is_safe(
    settings: Settings, caplog: pytest.LogCaptureFixture, failure: type[Exception]
) -> None:
    settings.database_url = SecretStr("postgresql://app_runtime@127.0.0.1/test")
    database = create_database(settings)
    try:
        with pytest.raises(DatabaseUnavailable, match="PostgreSQL connection failed") as error:
            async with database.session():
                raise failure("private connection details")
        assert database.session_factory.kw["bind"] is database.engine
        assert error.value.__suppress_context__
        assert "private connection details" not in caplog.text
        connect = Mock(side_effect=failure("private connection details"))
        database.engine = Mock(connect=connect)
        assert await database.ping() is False
        connect.assert_called_once()
        assert "private connection details" not in caplog.text
    finally:
        await database.session_factory.kw["bind"].dispose()


async def test_tenant_transaction_uses_bound_transaction_local_value() -> None:
    events = []

    @asynccontextmanager
    async def transaction():
        events.append("begin")
        try:
            yield
        except RuntimeError:
            events.append("rollback")
            raise

    session = Mock()
    session.begin.side_effect = transaction
    session.execute = AsyncMock()
    tenant_id = uuid4()
    with pytest.raises(RuntimeError, match="abort request"):
        async with tenant_transaction(session, AuthenticatedTenant(tenant_id)) as active:
            assert active is session
            events.append("body")
            raise RuntimeError("abort request")
    sql, parameters = session.execute.await_args.args
    assert str(sql) == "SELECT pg_catalog.set_config('app.tenant_id', :tenant_id, true)"
    assert parameters == {"tenant_id": str(tenant_id)}
    assert events == ["begin", "body", "rollback"]


def test_pool_resets_tenant_and_rejects_privileged_roles() -> None:
    elevated = Mock()
    elevated.run_async.return_value = False
    with pytest.raises(DatabaseUnavailable, match="runtime role"):
        _check_role(elevated, Mock())
    elevated.close.assert_called_once()
    elevated.run_async.return_value = True
    _check_role(elevated, Mock())

    connection = Mock()
    state = SimpleNamespace(terminate_only=False, asyncio_safe=True)
    _reset_connection(connection, Mock(), state)
    assert [call[0] for call in connection.method_calls] == ["rollback", "run_async"]
    callback = connection.run_async.call_args.args[0]
    raw = Mock()
    callback(raw)
    sql = raw.execute.call_args.args[0]
    assert "RESET ROLE" in sql
    assert "set_config('app.tenant_id', '', false)" in sql


async def test_extension_inspection_distinguishes_installed_and_unavailable() -> None:
    connection = Mock()
    result = Mock()
    connection.execute = AsyncMock(return_value=result)
    result.one_or_none.return_value = SimpleNamespace(
        default_version="0.8.6", installed_version=None
    )
    status = await inspect_vector_extension(connection)
    assert status.available_version == "0.8.6"
    assert status.installed_version is None
    result.one_or_none.return_value = None
    assert (await inspect_vector_extension(connection)).available_version is None

import logging
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from celery import Celery
from celery.exceptions import SoftTimeLimitExceeded
from pydantic import SecretStr, ValidationError
from redis.exceptions import (
    AuthenticationError,
    BusyLoadingError,
    ConnectionError,
    NoPermissionError,
)
from redis.exceptions import TimeoutError as RedisTimeout

from app.config import Settings
from app.core.logging import AppLogFormatter
from app.infrastructure.redis_client import create_async_redis, redis_is_available
from app.workers.celery_app import HEALTH_TASK, SYSTEM_QUEUE, create_celery_app
from app.workers.task_base import PlatformTask, TaskErrorCode, UnknownOutcome


@pytest.fixture
def worker_app() -> Celery:
    """使用真实注册与 Celery eager tracer，结果留在测试进程。"""
    app = create_celery_app(
        Settings(
            _env_file=None,
            app_env="test",
            database_url=None,
            database_migration_url=None,
            redis_url=SecretStr("redis://:test-password@127.0.0.1:56379/0"),
            celery_broker_url=SecretStr("redis://127.0.0.1:56379/1"),
            celery_result_backend=SecretStr("redis://127.0.0.1:56379/2"),
        )
    )
    app.conf.task_always_eager = True
    app.conf.task_store_eager_result = False
    return app


@pytest.fixture
def redis_ping(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """提供可控的 Redis 响应，同时检验 Worker 关闭连接的契约。"""
    client = MagicMock()
    client.__enter__.return_value = client
    client.ping.return_value = True
    monkeypatch.setattr("app.workers.tasks.create_sync_redis", lambda _: client)
    return client


def test_celery_registry_backend_and_schedule(worker_app: Celery) -> None:
    assert isinstance(worker_app.tasks[HEALTH_TASK], PlatformTask)
    assert worker_app.conf.task_routes[HEALTH_TASK]["queue"] == SYSTEM_QUEUE
    assert worker_app.conf.beat_schedule["system-redis-health"]["task"] == HEALTH_TASK
    assert worker_app.conf.result_expires == 3600
    assert worker_app.conf.task_soft_time_limit == 10
    assert worker_app.conf.task_time_limit == 15


def test_health_success_tracking_and_read_only_replay(
    worker_app: Celery, redis_ping: MagicMock
) -> None:
    task = worker_app.tasks[HEALTH_TASK]
    result = task.apply()
    assert result.state == "SUCCESS"
    assert UUID(result.id).version == 4
    assert result.result["task_id"] == result.id
    assert result.result["started_at"] <= result.result["finished_at"]
    assert result.result["data"] == {"probe": "redis", "redis": "available"}

    replay = task.apply(task_id=result.id)
    assert replay.result["data"] == result.result["data"]
    assert redis_ping.ping.call_count == redis_ping.__exit__.call_count == 2


@pytest.mark.parametrize("temporary_error", [ConnectionError, RedisTimeout, BusyLoadingError])
def test_transient_failure_retries_with_same_id(
    worker_app: Celery, redis_ping: MagicMock, temporary_error: type[Exception]
) -> None:
    redis_ping.ping.side_effect = [temporary_error("private context"), True]
    task_id = str(uuid4())
    result = worker_app.tasks[HEALTH_TASK].apply(task_id=task_id)
    assert result.state == "SUCCESS"
    assert result.result["attempt"] == 2
    assert result.result["task_id"] == task_id


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (AuthenticationError, TaskErrorCode.PERMISSION_DENIED),
        (NoPermissionError, TaskErrorCode.PERMISSION_DENIED),
        (SoftTimeLimitExceeded, TaskErrorCode.EXECUTION_TIMEOUT),
        (UnknownOutcome, TaskErrorCode.UNKNOWN_OUTCOME),
    ],
)
def test_terminal_failure_does_not_retry(
    worker_app: Celery, redis_ping: MagicMock, failure: type[Exception], code: TaskErrorCode
) -> None:
    redis_ping.ping.side_effect = failure("private details")
    result = worker_app.tasks[HEALTH_TASK].apply()
    assert result.state == "FAILURE"
    assert str(result.result) == code.value
    assert redis_ping.ping.call_count == 1
    assert "private details" not in result.traceback


def test_invalid_arguments_do_not_connect(worker_app: Celery, redis_ping: MagicMock) -> None:
    result = worker_app.tasks[HEALTH_TASK].apply(kwargs={"tenant_id": "untrusted"})
    assert result.state == "FAILURE"
    assert str(result.result) == "INVALID_ARGUMENT"
    redis_ping.ping.assert_not_called()


def test_retry_stops_after_two_retries(worker_app: Celery, redis_ping: MagicMock) -> None:
    redis_ping.ping.side_effect = ConnectionError("private endpoint")
    result = worker_app.tasks[HEALTH_TASK].apply()
    assert result.state == "FAILURE"
    assert str(result.result) == "NETWORK_TEMPORARY"
    assert redis_ping.ping.call_count == 3
    assert "private endpoint" not in result.traceback


@pytest.mark.anyio
async def test_redis_pool_validation_and_probe(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None, redis_url=SecretStr("http://private:secret@localhost"))
    assert "secret@" not in str(error.value)
    settings.redis_url = SecretStr("rediss://127.0.0.1:56379/0")
    client = create_async_redis(settings)
    try:
        options = client.connection_pool.connection_kwargs
        assert options["socket_connect_timeout"] == settings.redis_connect_timeout
        assert options["ssl_check_hostname"] is True
        assert client.connection_pool.max_connections == settings.redis_max_connections
    finally:
        await client.aclose()

    monkeypatch.setattr("app.infrastructure.redis_client.sleep", AsyncMock())
    probe = AsyncMock()
    probe.ping.side_effect = [ConnectionError(), True]
    assert await redis_is_available(probe)
    assert probe.ping.await_count == 2
    probe.reset_mock()
    probe.ping.side_effect = AuthenticationError()
    assert not await redis_is_available(probe)
    assert probe.ping.await_count == 1
    probe.ping.side_effect = ConnectionError()
    assert not await redis_is_available(probe)


def test_formatter_redacts_broker_url() -> None:
    record = logging.LogRecord(
        "celery.consumer",
        logging.ERROR,
        __file__,
        1,
        "Cannot connect to %s or %s",
        (
            "redis://:my-private-password@127.0.0.1:56379/1",
            "postgresql+asyncpg://app_runtime:private-db-password@postgres/travel",
        ),
        None,
    )
    text = AppLogFormatter("json").format(record)
    assert "[redis-url]" in text
    assert "redis://" not in text and "my-private-password" not in text
    assert "[postgres-url]" in text and "private-db-password" not in text

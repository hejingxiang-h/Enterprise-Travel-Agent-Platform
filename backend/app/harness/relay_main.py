"""3.3-B Relay 独立进程。默认拒绝启动正式业务派发。"""

import asyncio
import logging
import signal
from contextlib import nullcontext
from uuid import uuid4

import uvicorn
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from redis.asyncio import Redis
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.logging import AppLogFormatter
from app.harness.relay_observability import RelayMetrics, create_diagnostic_app
from app.harness.relay_publisher import Publisher
from app.harness.relay_repository import RelayRepository
from app.harness.relay_runner import RelayRunner


class RelaySettings(BaseSettings):
    """仅读取派发专用凭据和隔离验证开关，不回退到运行或迁移身份。"""

    model_config = SettingsConfigDict(env_ignore_empty=True)

    relay_database_url: SecretStr
    relay_broker_url: SecretStr
    relay_isolated_test: bool = False
    relay_concurrency: int = Field(default=4, ge=1, le=4)
    relay_backlog_rows: int | None = Field(default=None, ge=1)
    relay_backlog_seconds: float | None = Field(default=None, gt=0)


class DiagnosticServer(uvicorn.Server):
    """由 Relay 主进程统一管理停止信号。"""

    def capture_signals(self) -> nullcontext[None]:
        """让主循环先停止领取，再关闭内部诊断服务器。"""
        return nullcontext()


async def main(settings: RelaySettings) -> None:
    """独立运行并在停止时回收 PostgreSQL 和 Redis 连接池。"""
    if not settings.relay_isolated_test:
        raise ValueError("Only isolated Relay verification is enabled")
    db_url = make_url(settings.relay_database_url.get_secret_value())
    if db_url.drivername != "postgresql+asyncpg" or db_url.username != "relay_service":
        raise ValueError("Relay requires its dedicated PostgreSQL login")
    if not db_url.database or not db_url.database.startswith("relay_test_"):
        raise ValueError("Relay test profile requires a disposable relay_test_ database")
    broker = settings.relay_broker_url.get_secret_value()
    if not broker.startswith(("redis://", "rediss://")):
        raise ValueError("Relay requires a Redis broker")
    engine = create_async_engine(
        db_url,
        hide_parameters=True,
        pool_size=settings.relay_concurrency,
        max_overflow=0,
        pool_timeout=1,
        connect_args={"timeout": 2, "command_timeout": 2},
    )
    redis = Redis.from_url(broker, socket_connect_timeout=1, socket_timeout=1, max_connections=2)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            signal.signal(sig, lambda _signum, _frame: loop.call_soon_threadsafe(stop.set))
    try:
        repository = RelayRepository(engine)
        runner = RelayRunner(
            repository,
            Publisher(settings.relay_broker_url),
            redis,
            str(uuid4()),
            settings.relay_concurrency,
        )
        runner.metrics = RelayMetrics(
            backlog_rows=settings.relay_backlog_rows,
            backlog_seconds=settings.relay_backlog_seconds,
        )
        server = DiagnosticServer(
            uvicorn.Config(
                create_diagnostic_app(runner.metrics, repository, runner.breaker),
                host="0.0.0.0",
                port=9091,
                access_log=False,
                log_config=None,
                timeout_graceful_shutdown=3,
            )
        )
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(server.serve())
            try:
                await runner.run(stop)
            finally:
                server.should_exit = True
    finally:
        await redis.aclose()
        await engine.dispose()


if __name__ == "__main__":
    handler = logging.StreamHandler()
    handler.setFormatter(AppLogFormatter("json"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    try:
        asyncio.run(main(RelaySettings()))
    except (ValueError, OSError):
        # Settings 校验错误的原文可能带输入值，避免经 trace 输出凭据。
        logging.getLogger(__name__).error("relay_startup_rejected")
        raise SystemExit(2) from None

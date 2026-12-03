import logging
from asyncio import timeout
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Protocol

from asyncpg import InternalClientError, PostgresError
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import ConnectionPoolEntry, PoolResetState

from app.config import Settings

logger = logging.getLogger(__name__)

_ROLE_ALLOWED = """
SELECT pg_catalog.bool_and(NOT (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb))
FROM pg_catalog.pg_roles
WHERE rolname IN (current_user, session_user)
"""
_CLEAR_TENANT = "RESET ROLE; SELECT pg_catalog.set_config('app.tenant_id', '', false)"


class _AsyncpgConnection(Protocol):
    def fetchval(self, query: str) -> Awaitable[object]: ...

    def execute(self, query: str) -> Awaitable[str]: ...


class _AdaptedConnection(Protocol):
    def run_async[T](self, fn: Callable[[_AsyncpgConnection], Awaitable[T]]) -> T: ...

    def rollback(self) -> None: ...

    def close(self) -> None: ...


class DatabaseUnavailable(RuntimeError):
    """数据库连接或运行角色不可用，不携带连接 URL 或原始异常。"""


@dataclass(slots=True)
class Database:
    """应用级异步引擎与工厂。每次调用 session 都生成独立会话。"""

    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    readiness_timeout: float

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """结束时关闭会话并回滚未完成事务，业务层显式管理提交。"""
        try:
            async with self.session_factory() as session:
                try:
                    yield session
                except InternalClientError as exc:
                    # 断开竞态可令 asyncpg 协议状态失效，先丢弃连接再结束会话。
                    await session.invalidate()
                    logger.warning("PostgreSQL session protocol failed: %s", type(exc).__name__)
                    raise DatabaseUnavailable("PostgreSQL connection failed") from None
        except (DBAPIError, PoolTimeout, OSError, PostgresError) as exc:
            sqlstate = getattr(getattr(exc, "orig", None), "sqlstate", "") or ""
            if isinstance(
                exc, (OperationalError, InterfaceError, PoolTimeout, OSError, PostgresError)
            ) or (
                isinstance(exc, DBAPIError)
                and (
                    exc.connection_invalidated
                    or sqlstate.startswith(("08", "28"))
                    or sqlstate in {"3D000", "53300", "57P01", "57P02", "57P03"}
                )
            ):
                logger.warning("PostgreSQL session connection failed: %s", type(exc).__name__)
                raise DatabaseUnavailable("PostgreSQL connection failed") from None
            raise

    async def ping(self) -> bool:
        """只有成功借用连接且实际执行 SELECT 1 时才返回可用。"""
        try:
            async with timeout(self.readiness_timeout), self.engine.connect() as connection:
                return await connection.scalar(text("SELECT 1")) == 1
        except (DBAPIError, PoolTimeout, OSError, DatabaseUnavailable, PostgresError) as exc:
            # 类名可协助区分认证、池耗尽和网络问题，原始消息可能包含凭据。
            logger.warning("PostgreSQL readiness probe failed: %s", type(exc).__name__)
            return False

    async def close(self) -> None:
        """在应用关闭时释放连接池。"""
        await self.engine.dispose()


def create_database(settings: Settings) -> Database:
    """按配置创建一个惰性连接的运行时数据库，连接时校验普通角色。"""
    url = settings.postgres_url()
    if url is None:
        raise DatabaseUnavailable("DATABASE_URL is not configured")

    engine = create_async_engine(
        url,
        pool_size=settings.database_pool_size,
        max_overflow=settings.database_max_overflow,
        pool_timeout=settings.database_pool_timeout,
        pool_pre_ping=True,
        pool_reset_on_return=None,
        connect_args={"timeout": settings.database_connect_timeout},
        hide_parameters=True,
    )
    event.listen(engine.sync_engine, "connect", _check_role)
    event.listen(engine.sync_engine, "reset", _reset_connection)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    return Database(engine, session_factory, settings.database_readiness_timeout)


def _check_role(connection: _AdaptedConnection, _record: ConnectionPoolEntry) -> None:
    allowed = connection.run_async(lambda raw: raw.fetchval(_ROLE_ALLOWED))
    if allowed is not True:
        connection.close()
        logger.warning("PostgreSQL runtime role has administrative privileges or is unknown")
        raise DatabaseUnavailable("PostgreSQL runtime role is not allowed")


def _reset_connection(
    connection: _AdaptedConnection, _record: ConnectionPoolEntry, state: PoolResetState
) -> None:
    if state.terminate_only or not state.asyncio_safe:
        return
    # 先回滚事务，再在驱动层清除残留的会话级租户值，避免连接复用时越权。
    # 清理失败时让 Pool 丢弃连接。
    connection.rollback()
    connection.run_async(lambda raw: raw.execute(_CLEAR_TENANT))

import logging
from asyncio import sleep
from typing import Any

from redis import Redis as SyncRedis
from redis.asyncio import Redis as AsyncRedis
from redis.asyncio.retry import Retry as AsyncRetry
from redis.backoff import NoBackoff
from redis.exceptions import AuthenticationError, ConnectionError, RedisError, TimeoutError
from redis.retry import Retry

from app.config import Settings

logger = logging.getLogger(__name__)


def _connection_options(settings: Settings) -> dict[str, Any]:
    if settings.redis_url is None:
        raise ValueError("REDIS_URL is not configured")
    options: dict[str, Any] = {
        "socket_connect_timeout": settings.redis_connect_timeout,
        "socket_timeout": settings.redis_socket_timeout,
        "max_connections": settings.redis_max_connections,
    }
    if settings.redis_url.get_secret_value().startswith("rediss://"):
        options.update(ssl_cert_reqs="required", ssl_check_hostname=True)
    return options


def create_async_redis(settings: Settings) -> AsyncRedis:
    """建立由 FastAPI Lifespan 管理的异步 Redis 连接池。"""
    options = _connection_options(settings)
    assert settings.redis_url is not None
    return AsyncRedis.from_url(
        settings.redis_url.get_secret_value(), retry=AsyncRetry(NoBackoff(), 0), **options
    )


def create_sync_redis(settings: Settings) -> SyncRedis:
    """为同步 Worker 操作建立连接，重试由任务层集中决策。"""
    options = _connection_options(settings)
    assert settings.redis_url is not None
    return SyncRedis.from_url(
        settings.redis_url.get_secret_value(), retry=Retry(NoBackoff(), 0), **options
    )


async def redis_is_available(client: AsyncRedis) -> bool:
    """执行真实 PING，连接暂时断开时仅重试一次，认证失败直接停止。"""
    for attempt in range(2):
        try:
            return await client.ping() is True
        except AuthenticationError:
            logger.warning("Redis probe failed: AUTHENTICATION_FAILED")
            return False
        except (ConnectionError, TimeoutError):
            if attempt == 0:
                await sleep(0.1)
                continue
        except RedisError:
            logger.warning("Redis probe failed: REDIS_ERROR")
            return False
    logger.warning("Redis probe failed: CONNECTION_UNAVAILABLE")
    return False

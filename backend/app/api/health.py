from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.core.errors import BusinessError
from app.core.responses import ApiResponse
from app.infrastructure.redis_client import redis_is_available

router = APIRouter(prefix="/health", tags=["health"])


class Liveness(BaseModel):
    """进程存活探针的数据模型。"""

    status: Literal["alive"] = "alive"


class Readiness(BaseModel):
    """就绪探针反映应用、PostgreSQL 与 Redis 的状态。"""

    status: Literal["ready"] = "ready"
    checks: dict[str, str]


class RedisHealth(BaseModel):
    """Redis 依赖探针的数据模型。"""

    status: Literal["available"] = "available"


async def _check_redis(request: Request) -> None:
    client = request.app.state.redis
    if client is None:
        raise BusinessError(50304, "Redis not configured", status_code=503)
    if not await redis_is_available(client):
        raise BusinessError(50305, "Redis unavailable", status_code=503)


@router.get("/live")
async def live(request: Request) -> ApiResponse[Liveness]:
    """确认应用进程能够处理 HTTP 请求。"""
    return ApiResponse(
        code=0, message="success", data=Liveness(), request_id=request.state.request_id
    )


@router.get("/ready", responses={503: {"model": ApiResponse[None]}})
async def ready(request: Request) -> ApiResponse[Readiness]:
    """只有 PostgreSQL 和 Redis 均实际响应时才报告就绪。"""
    if not request.app.state.ready:
        raise BusinessError(50301, "Application not ready", status_code=503)

    database = request.app.state.database
    if database is None:
        raise BusinessError(50302, "PostgreSQL not configured", status_code=503)
    if not await database.ping():
        raise BusinessError(50303, "PostgreSQL unavailable", status_code=503)
    await _check_redis(request)

    return ApiResponse(
        code=0,
        message="success",
        data=Readiness(
            checks={"application": "initialized", "postgresql": "available", "redis": "available"}
        ),
        request_id=request.state.request_id,
    )


@router.get("/redis", responses={503: {"model": ApiResponse[None]}})
async def redis_health(request: Request) -> ApiResponse[RedisHealth]:
    """通过实际 PING 独立检查 Redis，便于区分依赖故障。"""
    await _check_redis(request)
    return ApiResponse(
        code=0, message="success", data=RedisHealth(), request_id=request.state.request_id
    )

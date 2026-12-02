from typing import Literal

from celery import shared_task
from pydantic import BaseModel, ConfigDict

from app.config import Settings
from app.infrastructure.redis_client import create_sync_redis
from app.workers.task_base import PlatformTask, ServiceUnavailable


class HealthCheckInput(BaseModel):
    """系统任务只接受固定探针类型，不使用客户端租户或业务数据。"""

    model_config = ConfigDict(extra="forbid")
    probe: Literal["redis"] = "redis"


def check_redis(settings: Settings, payload: dict[str, object]) -> dict[str, str]:
    """校验参数后执行只读 Redis 探测，完成后关闭任务自己的连接池。"""
    parameters = HealthCheckInput.model_validate(payload)
    with create_sync_redis(settings) as client:
        if client.ping() is not True:
            raise ServiceUnavailable()
    return {"probe": parameters.probe, "redis": "available"}


@shared_task(bind=True, name="system.health_check")
def health_check(self: PlatformTask, **payload: object) -> dict[str, object]:
    """返回带唯一 Celery ID 与时间戳的系统探测结果。"""
    return self.execute_tracked(
        lambda: check_redis(self.app.platform_settings, payload), read_only=True
    )

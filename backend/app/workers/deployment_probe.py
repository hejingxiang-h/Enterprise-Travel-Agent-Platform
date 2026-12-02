"""仅供隔离部署验收的任务，记录非业务执行次数。"""

from os import getpid, getppid
from time import sleep
from uuid import UUID

from celery.exceptions import SoftTimeLimitExceeded
from pydantic import BaseModel, ConfigDict, Field

from app.infrastructure.redis_client import create_sync_redis
from app.workers.task_base import PlatformTask


class ProbeInput(BaseModel):
    """限制探针长度和标识，禁止访问业务数据。"""

    model_config = ConfigDict(extra="forbid")
    business_id: UUID
    seconds: int = Field(ge=0, le=30)
    ignore_soft_timeout: bool = False


def recovery_probe(self: PlatformTask, **payload: object) -> dict[str, object]:
    """记录尝试后等待，以便测试终止、重投和超时。"""

    def run() -> dict[str, object]:
        probe = ProbeInput.model_validate(payload)
        key = f"deployment:probe:{probe.business_id}"
        with (
            create_sync_redis(self.app.platform_settings) as client,
            client.pipeline() as pipeline,
        ):
            attempts, _, _ = (
                pipeline.incr(key)
                .expire(key, 600)
                .set(f"{key}:process", f"{getpid()}:{getppid()}", ex=600)
                .execute()
            )
        try:
            sleep(probe.seconds)
        except SoftTimeLimitExceeded:
            if not probe.ignore_soft_timeout:
                raise
            # 仅验收时模拟任务未响应软超时，以观察 Prefork 的硬终止。
            sleep(probe.seconds)
        return {"business_id": str(probe.business_id), "attempts": attempts}

    return self.execute_tracked(run)

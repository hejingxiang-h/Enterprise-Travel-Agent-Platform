"""使用可终止的独立进程为单次 Celery 发布设置全程截止。"""

import asyncio
import json
import os
import ssl
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from celery import Celery
from kombu import Exchange, Queue
from pydantic import BaseModel, ConfigDict, SecretStr, field_validator
from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import AuthenticationError
from redis.exceptions import TimeoutError as RedisTimeout
from redis.retry import Retry


class PublishResult(StrEnum):
    """对发起和完成状态保守分类，超时不能推定消息未入队。"""

    NOT_ATTEMPTED = "NOT_ATTEMPTED"
    FAILED_CONFIRMED = "FAILED_CONFIRMED"
    PUBLISH_UNKNOWN = "PUBLISH_UNKNOWN"
    PUBLISHED = "PUBLISHED"


class EventMessage(BaseModel):
    """跨进程传递的受限定位字段，不携带业务或鉴权上下文。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    event_id: str
    event_type: Literal["task.created"]
    aggregate_type: Literal["TASK"]
    aggregate_id: str
    schema_version: Literal[1]

    @field_validator("schema_version", mode="before")
    @classmethod
    def integer_schema_version(cls, value: object) -> object:
        """JSON 布尔值不属于版本号，即使在 Python 中可与整数比较。"""
        if type(value) is not int:
            raise ValueError("Expected an integer schema version")
        return value

    @field_validator("event_id", "aggregate_id")
    @classmethod
    def canonical_uuid(cls, value: str) -> str:
        """拒绝非规范标识，保持消息与 Celery ID 一致。"""
        if str(UUID(value)) != value:
            raise ValueError("Expected a canonical UUID")
        return value


class PreparedPublish:
    """One-shot child already initialised before a database authorisation."""

    def __init__(self, process: asyncio.subprocess.Process, message: bytes) -> None:
        self._process = process
        self._message = message
        self._sent = False

    async def send(self, deadline_seconds: float = 5.0) -> tuple[PublishResult, str | None]:
        """从写入子进程命令开始限制网络执行，超时立即停止子进程。"""
        if self._sent or not 0 < deadline_seconds <= 5:
            raise ValueError("Expected unused publisher and deadline within five seconds")
        self._sent = True
        try:
            async with asyncio.timeout(deadline_seconds):
                stdout, _ = await self._process.communicate(self._message)
            if self._process.returncode == 0:
                if stdout == b"PUBLISHED":
                    return PublishResult.PUBLISHED, None
                if stdout == b"BROKER_AUTH_FAILED":
                    return PublishResult.FAILED_CONFIRMED, "BROKER_AUTH_FAILED"
                if stdout == b"BROKER_NOT_REACHED":
                    return PublishResult.NOT_ATTEMPTED, "BROKER_NOT_REACHED"
                if stdout == b"PUBLISH_TIMEOUT":
                    return PublishResult.PUBLISH_UNKNOWN, "PUBLISH_TIMEOUT"
        except TimeoutError:
            return PublishResult.PUBLISH_UNKNOWN, "PUBLISH_TIMEOUT"
        except OSError:
            return PublishResult.PUBLISH_UNKNOWN, "PUBLISH_UNCONFIRMED"
        return PublishResult.PUBLISH_UNKNOWN, "PUBLISH_UNCONFIRMED"


class Publisher:
    """构建 3.3-B 隔离发布端，正式路由由消费验收后接入。"""

    def __init__(self, broker_url: SecretStr) -> None:
        self._broker_url = broker_url

    @asynccontextmanager
    async def prepare(self, message: EventMessage) -> AsyncIterator[PreparedPublish | None]:
        """先完成本地启动，避免 Python 冷启动占用数据库发送许可的窗口。"""
        request = json.dumps(
            {"broker": self._broker_url.get_secret_value(), "payload": message.model_dump()}
        ).encode()
        # 凭据经匿名 stdin 传入，不进入进程参数或日志。子进程不继承其他应用密钥。
        child_env = {
            key: os.environ[key]
            for key in ("PATH", "SYSTEMROOT", "WINDIR", "LD_LIBRARY_PATH", "LANG")
            if key in os.environ
        }
        process = None
        prepared = None
        try:
            try:
                async with asyncio.timeout(20):
                    process = await asyncio.create_subprocess_exec(
                        sys.executable,
                        "-m",
                        "app.harness.relay_publisher",
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.DEVNULL,
                        env=child_env,
                    )
                    assert process.stdout is not None
                    if (await process.stdout.readline()).rstrip(b"\r\n") == b"READY":
                        prepared = PreparedPublish(process, request)
            except (OSError, TimeoutError):
                pass
            yield prepared
        finally:
            if process is not None and process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.communicate()

    async def publish(
        self, message: EventMessage, deadline_seconds: float = 5.0
    ) -> tuple[PublishResult, str | None]:
        """独立验证入口。调用方可先 prepare、校验 DB 令牌，再调用 send。"""
        async with self.prepare(message) as prepared:
            if prepared is None:
                return PublishResult.NOT_ATTEMPTED, "PUBLISH_PROCESS_UNAVAILABLE"
            return await prepared.send(deadline_seconds)


def _broker_error_code(error: BaseException) -> str:
    """只依据调用链中的具体 Redis 异常做确定性分类。"""
    current: BaseException | None = error
    while current is not None:
        if isinstance(current, AuthenticationError):
            return "BROKER_AUTH_FAILED"
        if isinstance(current, RedisTimeout):
            return "PUBLISH_TIMEOUT"
        current = current.__cause__
    return "PUBLISH_UNCONFIRMED"


def _publish_probe(request: dict[str, Any]) -> str:
    """只允许固定隔离队列，失败后不由 Kombu 自动重试或切换路由。"""
    message = EventMessage.model_validate(request["payload"])
    broker = request["broker"]
    queue = "travel.harness.relay_test"
    app = Celery("relay-publisher", broker=broker, set_as_current=False)
    app.conf.update(
        task_serializer="json",
        task_ignore_result=True,
        task_create_missing_queues=False,
        task_default_queue=queue,
        task_default_exchange=queue,
        task_default_routing_key=queue,
        task_queues=(Queue(queue, Exchange(queue, type="direct"), routing_key=queue),),
        broker_pool_limit=0,
        broker_transport_options={"socket_connect_timeout": 2, "socket_timeout": 2},
    )
    if broker.startswith("rediss://"):
        app.conf.broker_use_ssl = {"ssl_cert_reqs": ssl.CERT_REQUIRED, "ssl_check_hostname": True}
    try:
        # 先独立验证认证。禁止 Redis 客户端内部重试掩盖明确认证拒绝。
        try:
            with Redis.from_url(
                broker, socket_connect_timeout=2, socket_timeout=2, retry=Retry(NoBackoff(), 0)
            ) as redis:
                redis.ping()
        except AuthenticationError:
            return "BROKER_AUTH_FAILED"
        except Exception:
            return "BROKER_NOT_REACHED"
        app.send_task(
            "harness.relay_test",
            kwargs={"event": message.model_dump()},
            task_id=message.event_id,
            queue=queue,
            retry=False,
            ignore_result=True,
        )
    except Exception as error:
        return _broker_error_code(error)
    finally:
        app.close()
    return "PUBLISHED"


if __name__ == "__main__":
    print("READY", flush=True)
    sys.stdout.write(_publish_probe(json.load(sys.stdin)))

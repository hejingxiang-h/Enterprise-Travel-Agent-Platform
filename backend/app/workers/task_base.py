import logging
from collections.abc import Callable
from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID

from celery import Task
from celery.exceptions import SoftTimeLimitExceeded
from pydantic import ValidationError
from redis.exceptions import (
    AuthenticationError,
    AuthorizationError,
    BusyLoadingError,
    NoPermissionError,
)
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeout

logger = logging.getLogger(__name__)


class TaskErrorCode(StrEnum):
    """这些码可写入 Celery 结果或日志，原始错误详情保留在执行边界。"""

    INVALID_ARGUMENT = "INVALID_ARGUMENT"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    NETWORK_TEMPORARY = "NETWORK_TEMPORARY"
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"
    EXECUTION_TIMEOUT = "EXECUTION_TIMEOUT"
    UNKNOWN_OUTCOME = "UNKNOWN_OUTCOME"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class TaskExecutionError(Exception):
    """可跨进程序列化的失败，只携带固定错误码。"""


class UnknownOutcome(Exception):
    """外部动作可能已经生效，调用方必须先查验执行结果。"""


class ServiceUnavailable(Exception):
    """受控依赖暂时无法提供服务。"""


def classify_task_error(error: Exception) -> TaskErrorCode:
    """按辨识度排序，认证异常优先于其父类连接异常。"""
    if isinstance(
        error, (AuthenticationError, AuthorizationError, NoPermissionError, PermissionError)
    ):
        return TaskErrorCode.PERMISSION_DENIED
    if isinstance(error, ValidationError):
        return TaskErrorCode.INVALID_ARGUMENT
    if isinstance(error, UnknownOutcome):
        return TaskErrorCode.UNKNOWN_OUTCOME
    if isinstance(error, (SoftTimeLimitExceeded, TimeoutError)):
        return TaskErrorCode.EXECUTION_TIMEOUT
    if isinstance(error, (BusyLoadingError, ServiceUnavailable)):
        return TaskErrorCode.SERVICE_UNAVAILABLE
    if isinstance(error, (RedisConnectionError, RedisTimeout, ConnectionError)):
        return TaskErrorCode.NETWORK_TEMPORARY
    return TaskErrorCode.INTERNAL_ERROR


class PlatformTask(Task):
    """任务追踪、固定错误码与有界重试的公共实现。"""

    abstract = True
    max_retries = 2

    def execute_tracked[T](
        self, action: Callable[[], T], *, read_only: bool = False
    ) -> dict[str, object]:
        """执行一次尝试；只读任务可对已知短暂故障执行退避重试。"""
        request = self.request
        # 正常的发布 ID 由 Celery 生成，日志拒绝记录任意客户端字符串。
        try:
            task_id = str(UUID(request.id))
        except (ValueError, AttributeError, TypeError):
            raise TaskExecutionError(TaskErrorCode.INVALID_ARGUMENT.value) from None
        retries = request.retries
        started_at = datetime.now(UTC).isoformat()
        trace = {
            "task_id": task_id,
            "task_name": self.name,
            "attempt": retries + 1,
            "started_at": started_at,
        }
        logger.info("Task started", extra={**trace, "task_status": "STARTED"})
        try:
            result = action()
        except Exception as error:
            code = classify_task_error(error)
            transient = code in {
                TaskErrorCode.NETWORK_TEMPORARY,
                TaskErrorCode.SERVICE_UNAVAILABLE,
            }
            # 写入型任务必须先核对 PostgreSQL 凭证，基础类不自动重放副作用。
            will_retry = read_only and transient and retries < self.max_retries
            logger.warning(
                "Task attempt finished",
                extra={
                    **trace,
                    "task_status": "RETRY" if will_retry else "FAILURE",
                    "finished_at": datetime.now(UTC).isoformat(),
                    "error_code": code.value,
                },
            )
            safe_error = TaskExecutionError(code.value)
            if will_retry:
                raise self.retry(exc=safe_error, countdown=2**retries) from None
            raise safe_error from None

        finished_at = datetime.now(UTC).isoformat()
        logger.info(
            "Task attempt finished",
            extra={**trace, "task_status": "SUCCESS", "finished_at": finished_at},
        )
        return {**trace, "status": "SUCCESS", "finished_at": finished_at, "data": result}

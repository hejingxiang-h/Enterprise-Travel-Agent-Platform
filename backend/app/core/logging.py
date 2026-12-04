import json
import logging
import re
import traceback
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import PurePath
from typing import Literal

from app.config import Settings

request_id_context: ContextVar[str] = ContextVar("request_id", default="-")
_REDIS_URL = re.compile(r"""rediss?://[^\s<>'"]+""", re.IGNORECASE)
_POSTGRES_URL = re.compile(r"""postgres(?:ql)?(?:\+\w+)?://[^\s<>'"]+""", re.IGNORECASE)


class AppLogFormatter(logging.Formatter):
    """格式化应用日志，对异常只输出类型及调用栈位置。"""

    def __init__(self, output_format: Literal["text", "json"]) -> None:
        super().__init__()
        self.output_format = output_format

    def format(self, record: logging.LogRecord) -> str:
        """输出稳定字段，便于开发阅读和后续结构化采集。"""
        entry: dict[str, object] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "module": record.name,
            "request_id": request_id_context.get(),
            "message": _POSTGRES_URL.sub(
                "[postgres-url]", _REDIS_URL.sub("[redis-url]", record.getMessage())
            ),
        }

        for key in (
            "method",
            "route",
            "status_code",
            "duration_ms",
            "task_id",
            "task_name",
            "task_status",
            "attempt",
            "error_code",
            "started_at",
            "finished_at",
            "event_id",
            "publish_result",
            "trace_id",
            "operation_type",
            "operation_scope",
            "registry_result",
            "fingerprint_version",
            "recorded",
        ):
            if hasattr(record, key):
                entry[key] = getattr(record, key)

        if record.exc_info and record.exc_info[1] is not None:
            _, error, stack = record.exc_info
            entry["exception_type"] = type(error).__name__
            # 不记录异常消息、源码行或局部变量，防止异常携带 SQL 和密钥。
            entry["stack"] = [
                f"{PurePath(frame.f_code.co_filename).name}:{line} in {frame.f_code.co_name}"
                for frame, line in traceback.walk_tb(stack)
            ]

        if self.output_format == "json":
            return json.dumps(entry, ensure_ascii=False)

        return " ".join(f"{key}={value}" for key, value in entry.items())


def configure_logging(settings: Settings) -> None:
    """装配应用命名空间的 Handler，应用工厂重复调用时复用它。"""
    logger = logging.getLogger("app")
    handler_name = "travel-app-stream"
    handler = next((item for item in logger.handlers if item.name == handler_name), None)

    if handler is None:
        handler = logging.StreamHandler()
        handler.name = handler_name
        logger.addHandler(handler)

    output_format = settings.log_format or ("json" if settings.app_env == "production" else "text")
    handler.setFormatter(AppLogFormatter(output_format))
    logger.setLevel(settings.log_level)
    logger.propagate = False

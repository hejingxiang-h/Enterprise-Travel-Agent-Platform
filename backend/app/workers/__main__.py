import logging
import sys
from pathlib import Path

from celery.signals import setup_logging

from app.config import Settings
from app.core.logging import configure_logging
from app.workers.celery_app import create_celery_app


def main() -> None:
    """启动一个独立 Worker 或 Beat，并复用项目脱敏日志格式。"""
    arguments = sys.argv[1:]
    if not arguments or arguments[0] not in {"worker", "beat"}:
        raise SystemExit("Usage: python -m app.workers {worker|beat} [options]")
    if arguments[0] == "beat":
        Path(".celery").mkdir(exist_ok=True)
    # 普通 Worker 与 Beat 只接受进程的 Redis 配置，不自动加载共享 .env。
    settings = Settings(_env_file=None)

    @setup_logging.connect(weak=False)
    def setup_worker_logging(**_: object) -> None:
        configure_logging(settings)
        application_logger = logging.getLogger("app")
        root = logging.getLogger()
        root.handlers[:] = application_logger.handlers
        root.setLevel(application_logger.level)

    app = create_celery_app(settings)
    # Celery 的默认 banner 会展示 Broker 地址，独立入口明确关闭它。
    exit_code = app.start(argv=["--quiet", *arguments])
    if isinstance(exit_code, int) and exit_code:
        raise SystemExit(exit_code)


if __name__ == "__main__":
    main()

"""显式启动 3.3-C.1 隔离 Celery 探针，独立于正式 Worker 配置。"""

import asyncio
import logging
import ssl
from pathlib import Path
from uuid import UUID, uuid4

from celery import Celery
from celery.exceptions import Ignore
from celery.worker.consumer import Consumer
from kombu import Exchange, Queue
from pydantic import SecretStr
from pydantic_settings import BaseSettings
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.workers.consumer import EntryMetrics, WorkerConsumer
from app.workers.entry_broker import verify_isolated_broker
from app.workers.entry_errors import EntryError, WorkerRuntimeNotReady
from app.workers.entry_identity import WorkerLocator
from app.workers.event_envelope import ENTRY_QUEUE, ENTRY_TASK


class ProbeSettings(BaseSettings):
    """部署侧注入专用身份与单租户绑定。"""

    worker_entry_isolated: bool = False
    worker_entry_database_url: SecretStr
    worker_entry_broker_url: SecretStr
    worker_entry_broker_allowlist: tuple[str, ...] = ()
    worker_entry_broker_run_id: SecretStr = SecretStr("")
    worker_entry_tenant_id: UUID
    worker_entry_metrics_path: Path


class IsolatedBrokerConsumer(Consumer):
    """屏蔽 Celery 默认拒绝日志中的原始消息正文及头部。"""

    def _reject_entry(self, message) -> None:
        metrics = self.app.entry_metrics
        metrics.counts["worker_message_received_total"] += 1
        metrics.counts["worker_message_validation_failed_total"] += 1
        metrics.flush()
        logger = logging.getLogger(__name__)
        logger.warning("worker_broker_message_rejected")
        message.reject_log_error(logger, self.connection_errors)

    def on_unknown_message(self, body, message) -> None:
        self._reject_entry(message)

    def on_unknown_task(self, body, message, exc) -> None:
        self._reject_entry(message)

    def on_invalid_task(self, body, message, exc) -> None:
        self._reject_entry(message)

    def on_decode_error(self, message, exc) -> None:
        self._reject_entry(message)


def create_entry_app(settings: ProbeSettings) -> Celery:
    """仅绑定已验收的 Redis 隔离路由和 JSON 契约。"""
    broker_url = settings.worker_entry_broker_url.get_secret_value()
    try:
        db = make_url(settings.worker_entry_database_url.get_secret_value())
    except (ArgumentError, ValueError):
        raise WorkerRuntimeNotReady from None
    if (
        not settings.worker_entry_isolated
        or db.drivername != "postgresql+asyncpg"
        or db.username != "worker_dispatch_service"
        or not (db.database or "").startswith("relay_test_")
        or settings.worker_entry_tenant_id.int == 0
    ):
        raise WorkerRuntimeNotReady
    tls = verify_isolated_broker(
        broker_url,
        settings.worker_entry_broker_allowlist,
        settings.worker_entry_broker_run_id.get_secret_value(),
    )
    app = Celery("worker-entry-probe", broker=broker_url, set_as_current=False)
    app.conf.update(
        accept_content=["json"],
        task_serializer="json",
        task_ignore_result=True,
        task_create_missing_queues=False,
        task_default_queue=ENTRY_QUEUE,
        task_default_exchange=ENTRY_QUEUE,
        task_default_routing_key=ENTRY_QUEUE,
        task_queues=(
            Queue(ENTRY_QUEUE, Exchange(ENTRY_QUEUE, type="direct"), routing_key=ENTRY_QUEUE),
        ),
        task_acks_late=True,
        task_acks_on_failure_or_timeout=True,
        task_reject_on_worker_lost=False,
        worker_prefetch_multiplier=1,
        worker_hijack_root_logger=False,
        worker_consumer=IsolatedBrokerConsumer,
        worker_enable_remote_control=False,
        broker_transport_options={"visibility_timeout": 120},
    )
    if tls:
        app.conf.broker_use_ssl = {"ssl_cert_reqs": ssl.CERT_REQUIRED, "ssl_check_hostname": True}
    metrics = EntryMetrics(settings.worker_entry_metrics_path)
    app.entry_metrics = metrics
    metrics.flush()
    instance = uuid4().hex

    async def inspect(event: object, task_id: object, routing_key: object) -> None:
        # solo Celery 每条消息创建独立事件循环，不跨循环复用 asyncpg 连接。
        engine = create_async_engine(db, poolclass=NullPool, hide_parameters=True)
        try:
            locator = WorkerLocator(engine, settings.worker_entry_tenant_id)
            await WorkerConsumer(locator, metrics, instance).validate_delivery(
                event, task_id, routing_key
            )
        finally:
            await engine.dispose()

    @app.task(name=ENTRY_TASK, bind=True, typing=False, ignore_result=True)
    def receive(task, *args, **kwargs) -> None:
        """隔离探针没有业务完成结果。传输确认仅适用于测试队列。"""
        event = kwargs.get("event") if not args and kwargs.keys() == {"event"} else None
        try:
            asyncio.run(
                inspect(
                    event, task.request.id, (task.request.delivery_info or {}).get("routing_key")
                )
            )
        except EntryError:
            pass
        raise Ignore

    return app


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    # Celery 的 INFO 投递日志先于入口验证，可能含未校验的 Broker 任务 ID。
    for name in ("celery.worker.strategy", "celery.app.trace"):
        logging.getLogger(name).setLevel(logging.WARNING)
    try:
        worker_app = create_entry_app(ProbeSettings())
    except (ValueError, WorkerRuntimeNotReady):
        logging.getLogger(__name__).error("WorkerRuntimeNotReady")
        raise SystemExit(2) from None
    worker_app.worker_main(
        [
            "worker",
            "--pool=solo",
            "--concurrency=1",
            "-Q",
            ENTRY_QUEUE,
            "--without-gossip",
            "--without-mingle",
            "--without-heartbeat",
            "--loglevel=INFO",
        ]
    )

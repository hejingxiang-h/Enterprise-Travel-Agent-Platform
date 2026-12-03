"""Relay 内网诊断和无高基数标签的 Prometheus 指标。"""

import asyncio
import logging
from collections import Counter
from time import monotonic

from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from sqlalchemy.exc import SQLAlchemyError

from app.harness.relay_breaker import RelayBreaker
from app.harness.relay_repository import RelayRepository

logger = logging.getLogger(__name__)

_COUNTER_NAMES = (
    "relay_claim_total",
    "relay_lease_expired_total",
    "relay_stale_claim_rejected_total",
    "relay_publish_total",
    "relay_publish_failure_total",
    "relay_republish_attempt_total",
)
_BUCKETS = (0.1, 0.25, 0.5, 1, 2, 5)


class RelayMetrics:
    """只在单实例事件循环中记录计数和时延。"""

    def __init__(
        self, *, backlog_rows: int | None = None, backlog_seconds: float | None = None
    ) -> None:
        self.counters: Counter[str] = Counter()
        self.latency: Counter[float] = Counter()
        self.samples = 0
        self.elapsed_sum = 0.0
        self.last_progress = monotonic()
        self.database_ok = False
        self.backlog_rows = backlog_rows
        self.backlog_seconds = backlog_seconds
        self.backlog_alert = False

    def observe_publish(self, seconds: float) -> None:
        """以全程调用时延更新累计直方图桶。"""
        self.samples += 1
        self.elapsed_sum += seconds
        for bound in _BUCKETS:
            if seconds <= bound:
                self.latency[bound] += 1

    def render(self, rows: list[tuple[str, int, float | None]]) -> str:
        """生成低基数时序。消费者重复指标由 3.3-C 消费者负责产生。"""
        lines = [
            line
            for name in _COUNTER_NAMES
            for line in (f"# TYPE {name} counter", f"{name} {self.counters[name]}")
        ]
        lines.append("# TYPE relay_publish_latency_seconds histogram")
        for bound in _BUCKETS:
            lines.append(
                f'relay_publish_latency_seconds_bucket{{le="{bound}"}} {self.latency[bound]}'
            )
        lines.extend(
            (
                f'relay_publish_latency_seconds_bucket{{le="+Inf"}} {self.samples}',
                f"relay_publish_latency_seconds_count {self.samples}",
                f"relay_publish_latency_seconds_sum {self.elapsed_sum}",
            )
        )
        counts = {status: total for status, total, _ in rows}
        for status in ("PENDING", "PUBLISHING", "PUBLISHED", "FAILED"):
            lines.append(f"outbox_{status.lower()}_count {counts.get(status, 0)}")
        oldest = next((age for status, _, age in rows if status == "PENDING"), 0)
        lines.append(f"outbox_oldest_pending_age {oldest or 0}")
        if self.backlog_rows is not None and self.backlog_seconds is not None:
            active = (
                counts.get("PENDING", 0) >= self.backlog_rows
                and (oldest or 0) >= self.backlog_seconds
            )
            if active != self.backlog_alert:
                logger.log(
                    logging.WARNING if active else logging.INFO,
                    "relay_backlog_opened" if active else "relay_backlog_cleared",
                )
                self.backlog_alert = active
            lines.append(f"relay_backlog_alert {int(active)}")
        return "\n".join(lines) + "\n"


def create_diagnostic_app(
    metrics: RelayMetrics, repository: RelayRepository, breaker: RelayBreaker
) -> FastAPI:
    """暴露内网只读探针，不开放任务控制或生产路由。"""
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)

    @app.get("/live")
    async def live() -> PlainTextResponse:
        healthy = monotonic() - metrics.last_progress < 35
        return PlainTextResponse("live" if healthy else "stalled", 200 if healthy else 503)

    @app.get("/ready")
    async def ready() -> PlainTextResponse:
        healthy = metrics.database_ok and not breaker.is_open
        return PlainTextResponse("ready" if healthy else "unavailable", 200 if healthy else 503)

    @app.get("/metrics")
    async def scrape() -> PlainTextResponse:
        try:
            async with asyncio.timeout(2):
                rows = await repository.stats()
                manual_requeues = await repository.manual_requeue_total()
        except (SQLAlchemyError, TimeoutError, OSError):
            return PlainTextResponse("metrics source unavailable", 503)
        return PlainTextResponse(
            metrics.render(rows)
            + "# TYPE relay_manual_requeue_total counter\n"
            + f"relay_manual_requeue_total {manual_requeues}\n"
        )

    return app

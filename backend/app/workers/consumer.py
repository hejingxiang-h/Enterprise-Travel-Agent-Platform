"""隔离消费端。身份验证止于入口，不调用 Harness 执行任何业务。"""

import json
import logging
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from uuid import uuid4

from app.workers.entry_context import worker_tenant
from app.workers.entry_errors import EntryError, InvalidEventEnvelope, WorkerRuntimeNotReady
from app.workers.entry_identity import LocatedEvent, WorkerLocator
from app.workers.event_envelope import ENTRY_QUEUE, validate_envelope

_COUNTERS = (
    "worker_message_received_total",
    "worker_message_validation_failed_total",
    "worker_identity_rejected_total",
    "worker_locator_failure_total",
)
logger = logging.getLogger(__name__)


class EntryMetrics:
    """单进程 Prometheus 文本输出，避免以租户或事件为维度。"""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.counts: Counter[str] = Counter()
        self.locator_count = 0
        self.locator_sum = 0.0

    def render(self) -> str:
        """序列化固定四个计数和定位耗时摘要。"""
        lines = [f"# TYPE {key} counter\n{key} {self.counts[key]}" for key in _COUNTERS]
        lines.extend(
            (
                "# TYPE worker_locator_duration_seconds summary",
                f"worker_locator_duration_seconds_count {self.locator_count}",
                f"worker_locator_duration_seconds_sum {self.locator_sum:.9f}",
            )
        )
        return "\n".join(lines) + "\n"

    def flush(self) -> None:
        """原子更新隔离进程的指标快照。"""
        if self.path is not None:
            temporary = self.path.with_suffix(".tmp")
            try:
                temporary.write_text(self.render(), encoding="utf-8")
                temporary.replace(self.path)
            except OSError:
                logger.warning("worker_metrics_write_failed")


class WorkerConsumer:
    """消费数据仅用于定位和初始化上下文。"""

    def __init__(self, locator: WorkerLocator, metrics: EntryMetrics, worker_id: str) -> None:
        self.locator = locator
        self.metrics = metrics
        self.worker_id = worker_id

    async def validate_delivery(
        self, event: object, task_id: object, routing_key: object
    ) -> LocatedEvent:
        """校验隔离投递，退出时重置租户上下文。"""
        self.metrics.counts["worker_message_received_total"] += 1
        record: dict[str, object] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "trace_id": uuid4().hex,
            "worker_id": self.worker_id,
            "worker_instance": self.worker_id,
            "validation_result": "rejected",
            "identity_result": "not_checked",
        }
        try:
            try:
                if type(routing_key) is not str or routing_key != ENTRY_QUEUE:
                    raise InvalidEventEnvelope
                parsed = validate_envelope(event, task_id)
            except EntryError:
                self.metrics.counts["worker_message_validation_failed_total"] += 1
                raise
            record.update(
                validation_result="validated",
                event_id=parsed.event_id,
                event_type=parsed.event_type,
            )
            started = monotonic()
            try:
                located = await self.locator.resolve(parsed)
                with worker_tenant(located):
                    record["identity_result"] = "verified"
                    record["outcome"] = "validated_only"
                    return located
            except EntryError as error:
                self.metrics.counts["worker_locator_failure_total"] += 1
                if error.category == "identity":
                    self.metrics.counts["worker_identity_rejected_total"] += 1
                record["identity_result"] = "rejected"
                raise
            finally:
                elapsed = monotonic() - started
                self.metrics.locator_count += 1
                self.metrics.locator_sum += elapsed
                record["locator_latency_ms"] = round(elapsed * 1000, 3)
        except EntryError as error:
            record.update(error_code=type(error).__name__, category=error.category)
            raise
        finally:
            self.metrics.flush()
            logger.info("%s", json.dumps(record))

    def execute_business(self) -> None:
        """正式执行路径必须等待真实 Receipt 与 Runtime 接入。"""
        raise WorkerRuntimeNotReady

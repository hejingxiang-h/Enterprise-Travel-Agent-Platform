"""独立 Relay 循环。每个数据库事务结束后才进入 Broker 发布。"""

import asyncio
import logging
from time import monotonic
from uuid import UUID

from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.harness.relay_breaker import RelayBreaker
from app.harness.relay_observability import RelayMetrics
from app.harness.relay_publisher import EventMessage, Publisher, PublishResult
from app.harness.relay_repository import RelayClaim, RelayRepository

logger = logging.getLogger(__name__)


class RelayRunner:
    """有界批次、独立结果确认和不掩盖未确认结果的独立调度器。"""

    def __init__(
        self,
        repository: RelayRepository,
        publisher: Publisher,
        redis: Redis,
        instance_id: str,
        concurrency: int = 4,
    ) -> None:
        self.repository = repository
        self.publisher = publisher
        self.redis = redis
        self.instance_id = instance_id
        self.concurrency = concurrency
        self.breaker = RelayBreaker()
        self.breaker.trip()
        self.metrics = RelayMetrics()
        self._last_broker_probe: float | None = None

    async def broker_probe(self) -> bool:
        """半开健康探测不会产生业务消息。"""
        self._last_broker_probe = monotonic()
        try:
            async with asyncio.timeout(2):
                return bool(await self.redis.ping())
        except (RedisError, OSError, TimeoutError):
            logger.warning("relay_probe_failed", extra={"error_code": "BROKER_PROBE_FAILED"})
            return False

    async def tick(self) -> int:
        """领取空闲槽位并等待该批次完成，返回领取条数。"""
        self.metrics.last_progress = monotonic()
        if not await self.breaker.allows_claim(self.broker_probe):
            return 0
        if self._last_broker_probe is None or monotonic() - self._last_broker_probe >= 5:
            if not await self.broker_probe():
                self.breaker.trip()
                return 0
        try:
            async with asyncio.timeout(3):
                claims = await self.repository.claim(self.instance_id, self.concurrency)
        except (SQLAlchemyError, OSError, TimeoutError):
            self.metrics.database_ok = False
            logger.warning("relay_claim_failed", extra={"error_code": "DATABASE_UNAVAILABLE"})
            return 0
        self.metrics.database_ok = True
        self.metrics.counters["relay_claim_total"] += len(claims)
        self.metrics.counters["relay_lease_expired_total"] += sum(c.recovered for c in claims)
        async with asyncio.TaskGroup() as tasks:
            for claim in claims:
                tasks.create_task(self._process(claim))
        return len(claims)

    async def _process(self, claim: RelayClaim) -> None:
        try:
            async with asyncio.timeout(3):
                attempt = await self.repository.reserve(claim, self.instance_id)
            if attempt is None:
                return
            try:
                message = EventMessage.model_validate(claim.payload)
                if message.event_id != str(claim.event_id):
                    raise ValueError("Outbox and payload event IDs differ")
            except (ValidationError, ValueError):
                await self._confirm(claim, attempt, PublishResult.NOT_ATTEMPTED, "PAYLOAD_INVALID")
                return

            async with self.publisher.prepare(message) as prepared:
                if prepared is None or self.breaker.is_open:
                    error = (
                        "PUBLISH_PROCESS_UNAVAILABLE"
                        if prepared is None
                        else "DISPATCH_WINDOW_CLOSED"
                    )
                    await self._confirm(claim, attempt, PublishResult.NOT_ATTEMPTED, error)
                    return

                async with asyncio.timeout(3):
                    republish = await self.repository.is_republish(claim, self.instance_id)
                before_start = monotonic()
                async with asyncio.timeout(3):
                    allowed = await self.repository.start(claim, self.instance_id, attempt)
                remaining = 5 - (monotonic() - before_start)
                if not allowed or remaining <= 0 or self.breaker.is_open:
                    await self._confirm(
                        claim, attempt, PublishResult.NOT_ATTEMPTED, "DISPATCH_WINDOW_CLOSED"
                    )
                    return
                self.metrics.counters["relay_publish_total"] += 1
                self.metrics.counters["relay_republish_attempt_total"] += int(republish)
                started_at = monotonic()
                result, error = await prepared.send(remaining)
                self.metrics.observe_publish(monotonic() - started_at)
            if (
                result
                in (
                    PublishResult.PUBLISH_UNKNOWN,
                    PublishResult.FAILED_CONFIRMED,
                )
                or error == "BROKER_NOT_REACHED"
            ):
                self.metrics.counters["relay_publish_failure_total"] += 1
                self.breaker.trip()
            await self._confirm(claim, attempt, result, error)
        except (SQLAlchemyError, OSError, TimeoutError):
            # 持久预约留给接管流程，当前内存状态不能证明数据库或 Broker 结果。
            logger.warning(
                "relay_operation_waits_recovery", extra={"event_id": str(claim.event_id)}
            )

    async def _confirm(
        self, claim: RelayClaim, attempt: UUID, result: PublishResult, error: str | None
    ) -> None:
        try:
            async with asyncio.timeout(3):
                for retry in range(3):
                    try:
                        async with asyncio.timeout(1):
                            written = await self.repository.finalize(
                                claim, self.instance_id, attempt, result, error, retry=bool(retry)
                            )
                        logger.info(
                            "relay_outcome",
                            extra={
                                "event_id": str(claim.event_id),
                                "publish_result": result.value,
                                "error_code": error,
                                "recorded": written,
                            },
                        )
                        if not written:
                            self.metrics.counters["relay_stale_claim_rejected_total"] += 1
                        return
                    except (SQLAlchemyError, OSError, TimeoutError):
                        # 重试只针对原结果确认，不重新调用发布端。
                        await asyncio.sleep(0.06)
        except TimeoutError:
            pass
        logger.warning("relay_confirmation_unknown", extra={"event_id": str(claim.event_id)})

    async def run(self, stop: asyncio.Event) -> None:
        """收到停止信号后停止新批次，在途任务由部署宽限期收尾。"""
        while not stop.is_set():
            if not await self.tick():
                try:
                    await asyncio.wait_for(stop.wait(), timeout=1)
                except TimeoutError:
                    pass

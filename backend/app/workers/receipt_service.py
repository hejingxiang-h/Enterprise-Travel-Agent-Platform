"""C.1 可信定位与 C.2 受控回执事务之间的交接。"""

import asyncio
import json
import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from time import monotonic
from uuid import UUID, uuid4

from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.infrastructure.database.tenant_context import tenant_transaction
from app.workers.consumer import WorkerConsumer
from app.workers.entry_context import worker_tenant
from app.workers.entry_errors import DatabaseLocatorUnavailable, EntryError
from app.workers.entry_identity import LocatedEvent
from app.workers.receipt_models import ReceiptStatus
from app.workers.receipt_repository import (
    CompletionEvidence,
    InvalidReceiptTransition,
    Receipt,
    ReceiptDatabaseError,
    ReceiptDatabaseUnavailable,
    ReceiptError,
    ReceiptIdentityMismatch,
    ReceiptNotFound,
    ReceiptPermissionDenied,
    ReceiptRepository,
    ReceiptTransactionConflict,
    ReceiptTransition,
    ReceiptUniqueConstraintConflict,
)

logger = logging.getLogger(__name__)
_ERROR_TYPES = {
    "P3201": ReceiptIdentityMismatch,
    "P3202": InvalidReceiptTransition,
    "P3203": ReceiptNotFound,
    "P3204": ReceiptUniqueConstraintConflict,
    "23505": ReceiptUniqueConstraintConflict,
    "40001": ReceiptTransactionConflict,
    "40P01": ReceiptTransactionConflict,
    "55P03": ReceiptTransactionConflict,
    "42501": ReceiptPermissionDenied,
}


def database_error(error: DBAPIError) -> ReceiptError:
    """只使用 SQLSTATE 分类，数据库故障不会写成业务拒绝。"""
    code = getattr(error.orig, "sqlstate", "") or ""
    if code.startswith("28"):
        return ReceiptPermissionDenied()
    if error.connection_invalidated or code.startswith("08") or code in {"57014", "57P01"}:
        return ReceiptDatabaseUnavailable()
    return _ERROR_TYPES.get(code, ReceiptDatabaseError)()


class ReceiptService:
    """只从 WorkerConsumer 获取可信定位，并控制事务及 ContextVar 生命周期。"""

    def __init__(
        self,
        consumer: WorkerConsumer,
        sessions: async_sessionmaker[AsyncSession],
        worker_id: UUID,
        verify_completion: Callable[[LocatedEvent, CompletionEvidence], Awaitable[bool]]
        | None = None,
    ) -> None:
        self._consumer = consumer
        self._sessions = sessions
        # 由可信 Runtime 在装配时绑定实例标识，消息与状态命令均不能覆盖。
        self._worker_id = worker_id
        self._verify_completion = verify_completion
        self._counts: Counter[str] = Counter()
        self._duration = 0.0
        self._transactions = 0

    def render_metrics(self) -> str:
        """输出单实例 Prometheus 文本，采集装配由 C.3 Worker Runtime 提供。"""
        counters = ("created", "duplicate", "transition", "rejected", "db_error")
        metrics = [f"worker_receipt_{name}_total {self._counts[name]}" for name in counters]
        metrics.extend(
            (
                "# TYPE worker_receipt_transaction_duration_seconds summary",
                f"worker_receipt_transaction_duration_seconds_count {self._transactions}",
                f"worker_receipt_transaction_duration_seconds_sum {self._duration:.9f}",
            )
        )
        return "\n".join(metrics) + "\n"

    async def _transaction(
        self,
        located: LocatedEvent,
        action: str,
        operation: Callable[[ReceiptRepository], Awaitable[tuple[Receipt, bool]]],
    ) -> tuple[Receipt, bool]:
        started = monotonic()
        trace_id = uuid4().hex
        try:
            # 先提交或回滚，再清理 ContextVar。SET LOCAL 随事务结束自动撤销。
            async with asyncio.timeout(8), self._sessions() as session:
                with worker_tenant(located) as tenant:
                    async with tenant_transaction(session, tenant):
                        result = await operation(
                            ReceiptRepository(session, located, self._worker_id)
                        )
            receipt, created = result
            self._log(located, trace_id, started, receipt, "CREATED" if created else action)
            return result
        except DBAPIError as error:
            self._counts["db_error"] += 1
            failure = database_error(error)
            self._log(located, trace_id, started, None, action, failure.code)
            raise failure from None
        except (TimeoutError, PoolTimeout, OSError):
            self._counts["db_error"] += 1
            failure = ReceiptDatabaseUnavailable()
            self._log(located, trace_id, started, None, action, failure.code)
            raise failure from None
        finally:
            self._transactions += 1
            self._duration += monotonic() - started

    async def receive(
        self, envelope: object, task_id: object, routing_key: object
    ) -> tuple[str, Receipt | None]:
        """登记回执并返回消费分类，正式队列由后续阶段装配。"""
        try:
            located = await self._consumer.validate_delivery(envelope, task_id, routing_key)
        except EntryError as error:
            if error.category == "identity" or error.category == "message":
                return "INVALID_EVENT", None
            if isinstance(error, DatabaseLocatorUnavailable):
                return "RETRYABLE_ERROR", None
            raise
        try:
            receipt, created = await self._transaction(
                located, "DUPLICATE", lambda repository: repository.apply()
            )
        except ReceiptIdentityMismatch:
            return "INVALID_EVENT", None
        except (ReceiptDatabaseUnavailable, ReceiptTransactionConflict):
            return "RETRYABLE_ERROR", None
        self._counts["created" if created else "duplicate"] += 1
        return ("CREATED" if created else f"ALREADY_{receipt.status}"), receipt

    async def transition(
        self, envelope: object, task_id: object, routing_key: object, change: ReceiptTransition
    ) -> Receipt:
        """再次核验消息及完成证据，状态 CAS 才能提交。"""
        located = await self._consumer.validate_delivery(envelope, task_id, routing_key)
        if change.evidence is not None:
            if self._verify_completion is None or not await self._verify_completion(
                located, change.evidence
            ):
                raise InvalidReceiptTransition
        receipt, _ = await self._transaction(
            located,
            f"{change.expected}->{change.target}",
            lambda repository: repository.apply(change),
        )
        self._counts["transition"] += 1
        if receipt.status == ReceiptStatus.TERMINAL_REJECTED:
            self._counts["rejected"] += 1
        return receipt

    def _log(
        self,
        located: LocatedEvent,
        trace_id: str,
        started: float,
        receipt: Receipt | None,
        transition: str,
        error_code: str | None = None,
    ) -> None:
        record = {
            "event_id": str(located.event_id),
            "worker_id": str(self._worker_id),
            "receipt_id": str(receipt.id) if receipt else None,
            "trace_id": trace_id,
            "transition": transition,
            "error_code": error_code,
            "duration_ms": round((monotonic() - started) * 1000, 3),
        }
        logger.info("receipt %s", json.dumps(record))

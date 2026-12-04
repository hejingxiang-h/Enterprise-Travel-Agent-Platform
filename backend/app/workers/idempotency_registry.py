"""注册中心持久化与应用事务。无外部副作用或正式队列接线。"""

import asyncio
import hmac
import logging
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from time import monotonic
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.infrastructure.database.tenant_context import AuthenticatedTenant, tenant_transaction
from app.workers.idempotency_contracts import (
    IdempotencyConflict,
    IdempotencyError,
    IdempotencyKeyExpired,
    IdempotencyKeyProvider,
    IdempotencyKeyRetired,
    IdempotencyPermissionDenied,
    IdempotencyRegistryFailure,
    IdempotencyRegistryUnavailable,
    IdempotencyTenantMismatch,
    IdempotencyTransactionConflict,
    OperationContract,
    OperationIdentity,
    RequestFingerprinter,
)

logger = logging.getLogger(__name__)
_REGISTER = text("""
    SELECT (result.key_row).*, result.created,
           (result.key_row).expires_at <= now() AS expired
    FROM idempotency_api.register_key(
        :tenant, :kind, :scope, :digest, :fingerprint,
        CAST(:key_version AS smallint), CAST(:algorithm AS smallint),
        CAST(:secret_version AS smallint), :task, :event
    ) result
""")
_LOOKUP = text("""
    SELECT k.*, k.expires_at <= now() AS expired
    FROM idempotency_api.lookup_key(:tenant, :kind, :scope, :digest, :task, :retire) k
""")


@dataclass(frozen=True, slots=True)
class RegistryEntry:
    """持久化快照，仅含摘要和受控归属。"""

    tenant_id: UUID
    id: UUID
    operation_type: str
    operation_scope: str
    key_digest: bytes
    request_fingerprint: bytes
    key_version: int
    fingerprint_version: int
    fingerprint_key_version: int
    owner_task_id: UUID
    owner_event_id: UUID | None
    created_at: datetime
    expires_at: datetime
    retired_at: datetime | None
    expired: bool


@dataclass(frozen=True, slots=True)
class Registration:
    """返回 CREATED 或数据库中已存在的原记录。"""

    entry: RegistryEntry
    created: bool


class IdempotencyRegistryRepository:
    """仅通过受限 SQL 函数访问。不提交外层事务。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def register_key(
        self,
        identity: OperationIdentity,
        contract: OperationContract,
        fingerprint: bytes,
        algorithm_version: int,
        secret_version: int,
    ) -> Registration:
        """唯一冲突由数据库读取获胜记录。指纹判定由应用服务完成。"""
        result = await self._session.execute(
            _REGISTER,
            {
                "tenant": identity.tenant_id,
                "kind": contract.operation_type,
                "scope": contract.operation_scope,
                "digest": IdempotencyKeyProvider.digest(identity, contract),
                "fingerprint": fingerprint,
                "key_version": identity.key_version,
                "algorithm": algorithm_version,
                "secret_version": secret_version,
                "task": identity.owner_task_id,
                "event": identity.owner_event_id,
            },
        )
        row = dict(result.mappings().one())
        created = row.pop("created")
        return Registration(RegistryEntry(**row), created)

    async def get_key_by_operation(
        self, identity: OperationIdentity, contract: OperationContract, *, retire: bool = False
    ) -> RegistryEntry | None:
        """按原操作身份查询，或原子退休该登记。"""
        result = await self._session.execute(
            _LOOKUP,
            {
                "tenant": identity.tenant_id,
                "kind": contract.operation_type,
                "scope": contract.operation_scope,
                "digest": IdempotencyKeyProvider.digest(identity, contract),
                "task": identity.owner_task_id,
                "retire": retire,
            },
        )
        row = result.mappings().one_or_none()
        return RegistryEntry(**row) if row is not None else None


def _classify(error: DBAPIError) -> IdempotencyError:
    code = getattr(error.orig, "sqlstate", "") or ""
    if code == "42501" or code.startswith("28"):
        return IdempotencyPermissionDenied()
    if code in {"40001", "40P01", "55P03"}:
        return IdempotencyTransactionConflict()
    if error.connection_invalidated or code.startswith("08") or code in {"57P01", "57014"}:
        return IdempotencyRegistryUnavailable()
    return IdempotencyRegistryFailure()


class IdempotencyRegistry:
    """可信 Worker 装配受限会话和指纹密钥。"""

    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], fingerprinter: RequestFingerprinter
    ) -> None:
        self._sessions = sessions
        self._fingerprinter = fingerprinter
        self._counts: Counter[str] = Counter()
        self._duration = 0.0

    async def register_key(
        self,
        tenant: AuthenticatedTenant,
        identity: OperationIdentity,
        contract: OperationContract,
        params: Mapping[str, object],
        *,
        trace_id: UUID | None = None,
    ) -> Registration:
        """根据调用者可信租户和原操作完成登记或校验，提交后再报告成功。"""
        start = monotonic()
        outcome = "error"
        error_code = None
        try:
            if tenant.tenant_id != identity.tenant_id:
                raise IdempotencyTenantMismatch
            active = self._fingerprinter.active_key_version
            algorithm = self._fingerprinter.algorithm_version
            digest = self._fingerprinter.fingerprint(contract, params, key_version=active)
            async with asyncio.timeout(15), self._sessions() as session:
                async with tenant_transaction(session, tenant):
                    registration = await IdempotencyRegistryRepository(session).register_key(
                        identity, contract, digest, algorithm, active
                    )
                    if not registration.created:
                        self._verify(registration.entry, identity, contract, params)
            outcome = "created" if registration.created else "duplicate"
            return registration
        except IdempotencyError as error:
            error_code = error.code
            if isinstance(error, IdempotencyConflict):
                outcome = "conflict"
            raise
        except DBAPIError as error:
            failure = _classify(error)
            error_code = failure.code
            raise failure from None
        except (OSError, TimeoutError, PoolTimeout):
            error_code = IdempotencyRegistryUnavailable.code
            raise IdempotencyRegistryUnavailable from None
        finally:
            elapsed = monotonic() - start
            self._duration += elapsed
            self._counts[outcome] += 1
            logger.info(
                "idempotency_registry",
                extra={
                    "trace_id": str(trace_id or uuid4()),
                    "task_id": str(identity.owner_task_id),
                    "event_id": str(identity.owner_event_id) if identity.owner_event_id else None,
                    "operation_type": contract.operation_type,
                    "operation_scope": contract.operation_scope,
                    "registry_result": outcome,
                    "fingerprint_version": self._fingerprinter.algorithm_version,
                    "error_code": error_code,
                    "duration_ms": round(elapsed * 1000, 3),
                },
            )

    def _verify(
        self,
        entry: RegistryEntry,
        identity: OperationIdentity,
        contract: OperationContract,
        params: Mapping[str, object],
    ) -> None:
        if entry.retired_at is not None:
            raise IdempotencyKeyRetired
        if entry.expired:
            raise IdempotencyKeyExpired
        if entry.owner_task_id != identity.owner_task_id:
            raise IdempotencyConflict
        digest = self._fingerprinter.fingerprint(
            contract,
            params,
            algorithm_version=entry.fingerprint_version,
            key_version=entry.fingerprint_key_version,
        )
        if not hmac.compare_digest(entry.request_fingerprint, digest):
            raise IdempotencyConflict

    def render_metrics(self) -> str:
        """返回单实例登记统计。实际抓取留待 Worker Runtime 装配。"""
        lines = [
            f"# TYPE idempotency_registry_{key}_total counter\n"
            f"idempotency_registry_{key}_total {self._counts[key]}"
            for key in ("created", "duplicate", "conflict", "error")
        ]
        lines.extend(
            (
                "# TYPE idempotency_registry_duration_seconds summary",
                f"idempotency_registry_duration_seconds_count {self._counts.total()}",
                f"idempotency_registry_duration_seconds_sum {self._duration:.9f}",
            )
        )
        return "\n".join(lines) + "\n"

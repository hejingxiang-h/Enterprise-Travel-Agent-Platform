"""仅使用专用身份和现有 SECURITY DEFINER Locator 验证归属。"""

import asyncio
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.harness.relay_publisher import EventMessage
from app.workers.entry_errors import (
    DatabaseLocatorUnavailable,
    EventIdentityMismatch,
    EventNotFound,
    TenantResolutionFailed,
    WorkerIdentityUnauthorized,
    WorkerRuntimeNotReady,
)

_IDENTITY = text("""
    SELECT session_user = 'worker_dispatch_service'
       AND current_user = 'worker_dispatch_service'
       AND NOT (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole
                OR r.rolcreatedb OR r.rolreplication)
       AND NOT EXISTS (
           SELECT 1 FROM pg_catalog.pg_auth_members m WHERE m.member = r.oid
       ) AND left(current_database(), 11) = 'relay_test_'
    FROM pg_catalog.pg_roles r WHERE r.rolname = session_user
""")
_LOCATOR = text("""
    SELECT tenant_id, aggregate_id, event_type, aggregate_type, schema_version, eligible
    FROM dispatch_api.resolve_outbox(:event_id)
""")


@dataclass(frozen=True, slots=True)
class LocatedEvent:
    """可信 Locator 结果。event_id 为唯一键查询参数，任务 ID 来自数据库。"""

    event_id: UUID
    tenant_id: UUID
    aggregate_id: UUID


class WorkerLocator:
    """不获得表访问权限，在独立只读事务核验服务身份。"""

    def __init__(self, engine: AsyncEngine, bound_tenant: UUID) -> None:
        if not isinstance(bound_tenant, UUID) or bound_tenant.int == 0:
            raise TenantResolutionFailed
        self._engine = engine
        self._bound_tenant = bound_tenant

    async def resolve(self, event: EventMessage) -> LocatedEvent:
        """按全局事件 ID 定位，再校验本进程的可信租户绑定。"""
        try:
            async with asyncio.timeout(4), self._engine.begin() as connection:
                await connection.execute(text("SET TRANSACTION READ ONLY"))
                if await connection.scalar(_IDENTITY) is not True:
                    raise WorkerIdentityUnauthorized
                result = await connection.execute(_LOCATOR, {"event_id": UUID(event.event_id)})
                row = result.mappings().one_or_none()
        except DBAPIError as error:
            code = getattr(error.orig, "sqlstate", "") or ""
            if code.startswith("28") or code == "42501":
                raise WorkerIdentityUnauthorized from None
            if code in {"42883", "3D000", "3F000", "42703"}:
                raise WorkerRuntimeNotReady from None
            raise DatabaseLocatorUnavailable from None
        except (TimeoutError, OSError):
            raise DatabaseLocatorUnavailable from None
        if row is None or row["eligible"] is not True:
            raise EventNotFound
        tenant = row["tenant_id"]
        if not isinstance(tenant, UUID) or tenant != self._bound_tenant:
            raise TenantResolutionFailed
        if (
            row["aggregate_id"],
            row["event_type"],
            row["aggregate_type"],
            row["schema_version"],
        ) != (
            UUID(event.aggregate_id),
            event.event_type,
            event.aggregate_type,
            event.schema_version,
        ):
            raise EventIdentityMismatch
        return LocatedEvent(UUID(event.event_id), tenant, row["aggregate_id"])

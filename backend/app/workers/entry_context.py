"""单次消费方调用的租户隔离上下文。"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import UUID

from app.infrastructure.database.tenant_context import AuthenticatedTenant
from app.workers.entry_errors import TenantResolutionFailed
from app.workers.entry_identity import LocatedEvent

_tenant: ContextVar[AuthenticatedTenant | None] = ContextVar("worker_entry_tenant", default=None)


def current_tenant() -> AuthenticatedTenant | None:
    """读取当前消费入口的租户。"""
    return _tenant.get()


@contextmanager
def worker_tenant(located: LocatedEvent) -> Iterator[AuthenticatedTenant]:
    """只接受内部可信定位结果，不允许在一次调用中切换租户。"""
    if (
        type(located) is not LocatedEvent
        or not isinstance(located.tenant_id, UUID)
        or located.tenant_id.int == 0
        or current_tenant() is not None
    ):
        raise TenantResolutionFailed
    authenticated = AuthenticatedTenant(located.tenant_id)
    token = _tenant.set(authenticated)
    try:
        yield authenticated
    finally:
        _tenant.reset(token)

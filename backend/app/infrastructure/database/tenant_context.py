from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True, slots=True)
class AuthenticatedTenant:
    """鉴权适配层确认成员关系后产生的可信租户上下文。"""

    tenant_id: UUID


@asynccontextmanager
async def tenant_transaction(
    session: AsyncSession, context: AuthenticatedTenant
) -> AsyncIterator[AsyncSession]:
    """开启工作单元，并在查询任何租户数据前绑定服务端鉴权确认的租户。"""
    if not isinstance(context.tenant_id, UUID):
        raise ValueError("Authenticated tenant must use a UUID")
    # begin 拒绝当前已开启的事务，避免在同一事务内切换租户。
    async with session.begin():
        await session.execute(
            text("SELECT pg_catalog.set_config('app.tenant_id', :tenant_id, true)"),
            {"tenant_id": str(context.tenant_id)},
        )
        yield session

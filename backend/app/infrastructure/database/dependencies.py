from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BusinessError
from app.infrastructure.database.session import DatabaseUnavailable


async def get_database_session(request: Request) -> AsyncIterator[AsyncSession]:
    """为单个 HTTP 请求提供非共享会话，连接失败时返回安全的 503。"""
    database = request.app.state.database
    if database is None:
        raise BusinessError(50302, "PostgreSQL not configured", status_code=503)
    try:
        async with database.session() as session:
            yield session
    except DatabaseUnavailable:
        raise BusinessError(50302, "PostgreSQL unavailable", status_code=503) from None


DatabaseSession = Annotated[AsyncSession, Depends(get_database_session, scope="function")]

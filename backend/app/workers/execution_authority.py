"""只读权威事实端口。生产运行时需要独立可信实现。"""

from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

FactKind = Literal["IDENTITY", "ROLE", "BUDGET", "QUOTE", "APPROVAL", "POLICY"]


class AuthorityFact(BaseModel):
    """来自权威存储的一个特定版本，不含调用方自报的授权结果。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: UUID
    task_id: UUID
    fact_kind: FactKind
    subject_id: UUID
    fact_version: int
    source_id: UUID
    not_before: datetime
    expires_at: datetime
    body: dict[str, object]
    content_digest: bytes


class ExecutionAuthority(Protocol):
    """运行时端口按租户、任务、主体和版本读取当前授权事实。"""

    async def read_fact(
        self, tenant: UUID, task: UUID, kind: FactKind, subject: UUID, version: int
    ) -> AuthorityFact:
        """事实缺失、撤销或身份不匹配时拒绝。"""


class IsolatedPostgresAuthority:
    """通过受限登录读取隔离数据，调用方持有受控事务。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def read_fact(
        self, tenant: UUID, task: UUID, kind: FactKind, subject: UUID, version: int
    ) -> AuthorityFact:
        """读取当前版本。数据库使用真实 LOGIN 和 Task 授权拒绝越权。"""
        rows = await self._session.execute(
            text(
                "SELECT * FROM execution_authority_api.read_fact("
                ":tenant,:task,:kind,:subject,:version)"
            ),
            dict(tenant=tenant, task=task, kind=kind, subject=subject, version=version),
        )
        values = dict(rows.mappings().one())
        return AuthorityFact.model_validate(
            values | dict(tenant_id=tenant, task_id=task, fact_kind=kind, subject_id=subject)
        )

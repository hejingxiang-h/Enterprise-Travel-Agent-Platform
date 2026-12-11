"""提交隔离权威事实，发布者身份与授权只由数据库会话确定。"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

_PublishableKind = Literal["IDENTITY", "ROLE", "BUDGET", "QUOTE", "POLICY"]


class PublicationTarget(BaseModel):
    """事实身份及预期旧版本。审批使用独立审批端口。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant: UUID
    task: UUID
    kind: _PublishableKind
    subject: UUID
    expected: int


class IsolatedAuthorityPublisher:
    """调用者拥有事务，数据库 CAS 决定获准事实版本。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def publish(
        self,
        target: PublicationTarget,
        *,
        not_before: datetime,
        expires_at: datetime,
        body: dict[str, object],
    ) -> int:
        """提交不可变事实，并在同一事务切换当前版本。"""
        result = await self._session.execute(
            text(
                "SELECT authority_publication_api.publish_fact("
                ":tenant,:task,:kind,:subject,:expected,:not_before,:expires_at,:body)"
            ).bindparams(bindparam("body", type_=JSONB)),
            target.model_dump() | dict(not_before=not_before, expires_at=expires_at, body=body),
        )
        return result.scalar_one()

    async def revoke(self, target: PublicationTarget) -> None:
        """只撤销指定版本的锚，保留历史。"""
        await self._session.execute(
            text(
                "SELECT authority_publication_api.revoke_fact("
                ":tenant,:task,:kind,:subject,:expected)"
            ),
            target.model_dump(),
        )

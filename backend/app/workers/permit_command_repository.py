"""调用 Permit Command 受限 SQL，提交和重试由 Harness 事务控制。"""

from datetime import UTC, datetime
from hashlib import sha256
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, PositiveInt
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class PermitCommandRequest(BaseModel):
    """锁内校验使用的版本来自已读业务快照。"""

    tenant_id: UUID
    task_id: UUID
    ledger_id: UUID
    intent_id: UUID
    registry_id: UUID
    gateway_id: UUID
    task_version: PositiveInt
    expected_version: PositiveInt
    expires_at: AwareDatetime

    def digest(self) -> bytes:
        """生成数据库可独立重算的 v1 摘要，时区统一为 UTC 微秒。"""
        age = self.expires_at.astimezone(UTC) - datetime(1970, 1, 1, tzinfo=UTC)
        micros = (age.days * 86400 + age.seconds) * 1000000 + age.microseconds
        fields = (
            "permit:v1",
            self.tenant_id,
            self.task_id,
            self.ledger_id,
            self.intent_id,
            self.registry_id,
            self.gateway_id,
            self.task_version,
            self.expected_version,
            micros,
        )
        return sha256("|".join(map(str, fields)).encode()).digest()


class PermitCommand(BaseModel):
    """持久化命令结果。ISSUED 本身不给予执行授权。"""

    permit_id: UUID
    tenant_id: UUID
    task_id: UUID
    ledger_id: UUID
    issued_by: UUID
    expected_version: int
    issued_at: datetime
    expires_at: datetime
    status: Literal["ISSUED", "APPLIED", "SUPERSEDED"]
    applied_generation: int | None
    applied_sequence: int | None
    resolved_at: datetime | None


class PermitCommandRepository:
    """仅供受信 Harness SQL 会话调用，不自行开启或提交事务。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def issue(self, request: PermitCommandRequest) -> PermitCommand:
        """签发或返回同一摘要已提交的命令。"""
        rows = await self._session.execute(
            text(
                "SELECT * FROM permit_api.issue(:tenant_id,:task_id,:ledger_id,:intent_id,"
                ":registry_id,:gateway_id,:task_version,:expected_version,:expires_at,:digest)"
            ),
            {**request.model_dump(), "digest": request.digest()},
        )
        return PermitCommand.model_validate(dict(rows.mappings().one()))

    async def read(
        self, tenant_id: UUID, task_id: UUID, ledger_id: UUID, expected_version: int
    ) -> PermitCommand | None:
        """在新事务查询原版本，用于恢复客户端未知的提交结果。"""
        rows = await self._session.execute(
            text("SELECT * FROM permit_api.read(:tenant,:task,:ledger,:version)"),
            {
                "tenant": tenant_id,
                "task": task_id,
                "ledger": ledger_id,
                "version": expected_version,
            },
        )
        row = rows.mappings().one_or_none()
        return PermitCommand.model_validate(dict(row)) if row else None

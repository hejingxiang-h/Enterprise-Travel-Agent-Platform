"""网关原子消费与历史回执查询。"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class ExecutionConsumptionReceipt(BaseModel):
    """确认审计事务的回执，不作为发送凭据。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event_sequence: int
    consumed_at: datetime


class ExecutionConsumptionRepository:
    """只能以 Gateway 专用会话调用，外层负责事务与提交未知处理。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def consume(self, tenant: UUID, task: UUID, proof: UUID) -> ExecutionConsumptionReceipt:
        """首次调用提交前取得回执，提交结果未知时改为查询回执。"""
        rows = await self._session.execute(
            text("SELECT * FROM execution_consumption_api.consume_permit(:tenant,:task,:proof)"),
            dict(tenant=tenant, task=task, proof=proof),
        )
        return ExecutionConsumptionReceipt.model_validate(dict(rows.mappings().one()))

    async def read_receipt(
        self, tenant: UUID, task: UUID, proof: UUID
    ) -> ExecutionConsumptionReceipt | None:
        """按原 Gateway 凭据代读取已提交历史。"""
        rows = await self._session.execute(
            text("SELECT * FROM execution_consumption_api.read_receipt(:tenant,:task,:proof)"),
            dict(tenant=tenant, task=task, proof=proof),
        )
        row = rows.mappings().one_or_none()
        return None if row is None else ExecutionConsumptionReceipt.model_validate(dict(row))

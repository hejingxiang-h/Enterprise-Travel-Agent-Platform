"""Gateway 租约和预约的受限数据库端口。"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class GatewayLease(BaseModel):
    """实际数据库 Lease 的最小投影。"""

    gateway_id: UUID
    gateway_fence: int
    lease_until: datetime


class ReservationTarget(BaseModel):
    """可信命令定位和先前观察到的 Task Fence。"""

    tenant_id: UUID
    task_id: UUID
    ledger_id: UUID
    permit_id: UUID
    task_fence: int


class ReservedAttempt(BaseModel):
    """持久预约记录；只表示数据库已提交过预约。"""

    permit_id: UUID
    generation: int
    gateway_fence: int
    task_fence: int
    permit_state: str
    lease_until: datetime


class GatewayReservationRepository:
    """Gateway 专用会话中的事务端口，事务提交由调用层负责。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def claim(self, target: ReservationTarget) -> GatewayLease:
        """对同一已验证命令领取权威 Lease。"""
        rows = await self._session.execute(
            text(
                "SELECT gateway_id,gateway_fence,lease_until FROM reservation_api."
                "claim_gateway_lease(:tenant_id,:task_id,:ledger_id,:permit_id,:task_fence)"
            ),
            target.model_dump(),
        )
        return GatewayLease.model_validate(dict(rows.mappings().one()))

    async def renew(self, tenant_id: UUID, ledger_id: UUID, fence: int) -> GatewayLease:
        """当前持有者在原 Fence 下续租。"""
        rows = await self._session.execute(
            text(
                "SELECT gateway_id,gateway_fence,lease_until FROM reservation_api."
                "renew_gateway_lease(:tenant,:ledger,:fence)"
            ),
            {"tenant": tenant_id, "ledger": ledger_id, "fence": fence},
        )
        return GatewayLease.model_validate(dict(rows.mappings().one()))

    async def reserve(
        self, target: ReservationTarget, gateway_fence: int, trace_id: UUID | None = None
    ) -> ReservedAttempt:
        """原子预约，或按相同可信命令及原 Fence 读回已提交记录。"""
        rows = await self._session.execute(
            text(
                "SELECT permit_id,generation,gateway_fence,task_fence,permit_state,lease_until "
                "FROM reservation_api.reserve_attempt(:tenant_id,:task_id,:ledger_id,"
                ":permit_id,:task_fence,:gateway_fence,:trace)"
            ),
            {**target.model_dump(), "gateway_fence": gateway_fence, "trace": trace_id},
        )
        return ReservedAttempt.model_validate(dict(rows.mappings().one()))

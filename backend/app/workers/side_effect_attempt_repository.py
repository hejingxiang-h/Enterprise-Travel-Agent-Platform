"""通过受限函数读取执行尝试，外层工作单元负责事务。"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.tenant_context import AuthenticatedTenant

PermitState = Literal["RESERVED", "AUTHORIZED", "CLOSED"]

_READ = text("""
    SELECT * FROM attempt_api.read_attempt(:tenant,:task,:ledger,:permit,:generation)
""")
_LIST = text("""
    SELECT * FROM attempt_api.list_attempts(:tenant,:task,:ledger,:before,:state,:limit)
""")
_CURRENT = text("SELECT * FROM attempt_api.read_current_attempt(:tenant,:task,:ledger)")


class AttemptSnapshot(BaseModel):
    """执行许可及 Fence 快照，仅用于查询和恢复判断。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ledger_id: UUID
    generation: int
    permit_id: UUID
    gateway_id: UUID
    task_fence: int
    gateway_fence: int
    permit_state: PermitState
    reserved_at: datetime
    lease_until: datetime
    dispatch_authorized_at: datetime | None
    closed_at: datetime | None
    close_reason: str | None


class SideEffectAttemptRepository:
    """Ledger 记录业务副作用，Attempt 记录其各代执行许可。"""

    def __init__(self, session: AsyncSession, tenant: AuthenticatedTenant, task_id: UUID) -> None:
        self._session = session
        self._tenant = tenant
        self._task = task_id

    def _scope(self, ledger_id: UUID) -> dict[str, UUID]:
        if not self._session.in_transaction():
            raise RuntimeError("Attempt queries require a tenant transaction")
        return {"tenant": self._tenant.tenant_id, "task": self._task, "ledger": ledger_id}

    async def read(
        self, ledger_id: UUID, *, permit_id: UUID | None = None, generation: int | None = None
    ) -> AttemptSnapshot | None:
        """按许可 ID 或 Ledger 内的代次查找，数据库校验租户与 Task。"""
        if (permit_id is None) == (generation is None):
            raise ValueError("Provide exactly one of permit_id or generation")
        row = await self._session.scalar(
            _READ, {**self._scope(ledger_id), "permit": permit_id, "generation": generation}
        )
        return None if row is None else AttemptSnapshot.model_validate(row)

    async def list(
        self,
        ledger_id: UUID,
        *,
        state: PermitState | None = None,
        before_generation: int | None = None,
        limit: int = 100,
    ) -> list[AttemptSnapshot]:
        """按代次倒序分页，包含过期和关闭的历史许可。"""
        rows = await self._session.scalars(
            _LIST,
            {**self._scope(ledger_id), "before": before_generation, "state": state, "limit": limit},
        )
        return [AttemptSnapshot.model_validate(row) for row in rows]

    async def read_current(self, ledger_id: UUID) -> AttemptSnapshot | None:
        """读取当前代次未过期的许可快照，查询结果不构成外发授权。"""
        row = await self._session.scalar(_CURRENT, self._scope(ledger_id))
        return None if row is None else AttemptSnapshot.model_validate(row)

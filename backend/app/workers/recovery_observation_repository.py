"""受限 Recovery 观察端口。领取、采纳与历史读回各自独立提交。"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

_CONTEXT = text("SELECT set_config('app.tenant_id',:tenant,true)")
_CLAIM = text("SELECT recovery_observation_api.claim(:tenant,:task,:ledger,:observation)")
_ADOPT = text(
    "SELECT recovery_observation_api.adopt(:tenant,:task,:ledger,:observation,:claim,:version)"
)
_READ = text("SELECT recovery_observation_api.read_receipt(:tenant,:task,:ledger,:observation)")


@dataclass(frozen=True, slots=True)
class ObservationTarget:
    """一次观察的不可变租户与业务范围。"""

    tenant: UUID
    task: UUID
    ledger: UUID
    observation: UUID

    def parameters(self) -> dict[str, UUID]:
        """按数据库契约提供绑定参数。"""
        return dict(
            tenant=self.tenant, task=self.task, ledger=self.ledger, observation=self.observation
        )


class RecoveryObservationRepository:
    """以专用 Recovery LOGIN 访问窄权限数据库函数。"""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def claim(self, target: ObservationTarget) -> int | None:
        """提交一次领取并返回代次；无资格、已领取或已完成时返回空。"""
        async with self._sessions.begin() as session:
            await session.execute(_CONTEXT, {"tenant": str(target.tenant)})
            return await session.scalar(_CLAIM, target.parameters())

    async def adopt(self, target: ObservationTarget, *, claim: int, version: int) -> int:
        """以持久领取代次及版本采纳观察；此入口没有任何外发权限。"""
        async with self._sessions.begin() as session:
            await session.execute(_CONTEXT, {"tenant": str(target.tenant)})
            sequence = await session.scalar(
                _ADOPT, target.parameters() | dict(claim=claim, version=version)
            )
            if sequence is None:
                raise RuntimeError("Missing observation receipt")
            return sequence

    async def read_receipt(self, target: ObservationTarget) -> int | None:
        """提交结果未知时从独立事务读回持久回执。"""
        async with self._sessions.begin() as session:
            await session.execute(_CONTEXT, {"tenant": str(target.tenant)})
            return await session.scalar(_READ, target.parameters())

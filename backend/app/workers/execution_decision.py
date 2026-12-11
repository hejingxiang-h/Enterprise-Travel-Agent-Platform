"""受信决策会话的事务端口。"""

from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import BigInteger, bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession


class DecisionTarget(BaseModel):
    """输入只用于比较持久事实，不接收授权布尔值或审批主体。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant: UUID
    task: UUID
    ledger: UUID
    snapshot: UUID
    artifact: UUID
    permit: UUID
    approval: UUID | None
    identity_version: int
    role_version: int
    budget_version: int
    quote_version: int
    policy_version: int


class ExecutionDecisionRepository:
    """独立受限 LOGIN 调用数据库，事务由应用层提交或回滚。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(self, target: DecisionTarget) -> UUID:
        """返回同一许可的原决定，或原子写入授权及版本关系。"""
        args = target.model_dump(
            exclude={
                "identity_version",
                "role_version",
                "budget_version",
                "quote_version",
                "policy_version",
            }
        )
        args["versions"] = [
            target.identity_version,
            target.role_version,
            target.budget_version,
            target.quote_version,
            target.policy_version,
        ]
        result = await self._session.execute(
            text(
                "SELECT execution_decision_api.record("
                ":tenant,:task,:ledger,:snapshot,:artifact,:permit,:approval,:versions)"
            ).bindparams(bindparam("versions", type_=ARRAY(BigInteger))),
            args,
        )
        return result.scalar_one()

    async def revoke(self, tenant: UUID, task: UUID, decision: UUID) -> None:
        """追加撤销，保留原决定。"""
        await self._session.execute(
            text("SELECT execution_decision_api.revoke(:tenant,:task,:decision)"),
            dict(tenant=tenant, task=task, decision=decision),
        )

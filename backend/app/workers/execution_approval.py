"""审批边界的异步数据库端口，调用方拥有事务和专用登录。"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class ApprovalTarget(BaseModel):
    """审批定位参数。用户和角色从隔离权威身份推导。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: UUID
    task_id: UUID
    ledger_id: UUID
    snapshot_id: UUID
    artifact_id: UUID
    expires_at: datetime


class ExecutionApprovalRepository:
    """仅调用受限函数，拒绝和回滚由应用服务按事务处理。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def approve(self, target: ApprovalTarget) -> UUID:
        """审批由已授权的操作者触发，入口不接受自报 approver 或 approved。"""
        result = await self._session.execute(
            text(
                "SELECT execution_approval_api.approve("
                ":tenant_id,:task_id,:ledger_id,:snapshot_id,:artifact_id,:expires_at)"
            ),
            target.model_dump(),
        )
        return result.scalar_one()

    async def revoke(self, tenant: UUID, task: UUID, approval: UUID) -> None:
        """同一审批人追加撤销事实。"""
        await self._session.execute(
            text("SELECT execution_approval_api.revoke(:tenant,:task,:approval)"),
            dict(tenant=tenant, task=task, approval=approval),
        )

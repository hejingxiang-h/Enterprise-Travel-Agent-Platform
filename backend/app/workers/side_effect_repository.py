"""台账登记仓储，权限和首次审计由数据库受限函数管理。"""

import hmac
import json
from collections.abc import Mapping
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.tenant_context import AuthenticatedTenant
from app.workers.idempotency_contracts import OperationContract, RequestFingerprinter
from app.workers.operation_intent_schema import IntentSnapshot

LedgerStatus = Literal[
    "PENDING",
    "EXECUTING",
    "SUCCEEDED",
    "FAILED_CONFIRMED",
    "UNKNOWN",
    "RECONCILIATION_REQUIRED",
    "CANCELLED",
]
_CREATE = text("""
    SELECT ledger_api.create_or_read_ledger(
        :tenant,:task,:event,:receipt,:operation,:registry,:fingerprint,:contract,
        :snapshot,CAST(:details AS jsonb)
    )
""")
_READ = text("""
    SELECT * FROM ledger_api.read_ledger(
        :tenant,:task,:ledger,:operation,:event,:registry,:status,:limit
    )
""")


class LedgerConflict(Exception):
    """固定错误信息，避免暴露敏感参数或别人的台账。"""


class LedgerDraft(BaseModel):
    """可信注册调用提供的供应商与执行契约定位，不包含请求正文。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    receipt_id: UUID
    effect_type: str = Field(min_length=1, max_length=80)
    provider: str = Field(min_length=1, max_length=80)
    provider_account: str = Field(min_length=1, max_length=160, repr=False)
    connector_version: str = Field(min_length=1, max_length=120)
    provider_contract_version: str = Field(min_length=1, max_length=120)


class LedgerSnapshot(BaseModel):
    """数据库投影只暴露登记和状态所需字段。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    id: UUID
    task_id: UUID
    event_id: UUID
    operation_id: UUID
    registry_id: UUID
    effect_type: str
    provider: str
    effect_status: LedgerStatus
    version: int
    current_generation: int
    created_at: datetime


class SideEffectRepository:
    """复用调用方租户事务，仓储不提交、不追加通用事件、不执行状态转换。"""

    def __init__(
        self,
        session: AsyncSession,
        tenant: AuthenticatedTenant,
        task_id: UUID,
        fingerprinter: RequestFingerprinter,
    ) -> None:
        self._session = session
        self._scope = {"tenant": tenant.tenant_id, "task": task_id}
        self._fingerprinter = fingerprinter

    async def create(
        self,
        draft: LedgerDraft,
        intent: IntentSnapshot,
        contract: OperationContract,
        snapshot_version: int,
        params: Mapping[str, object],
    ) -> LedgerSnapshot:
        """复核历史参数快照，再交给数据库仲裁同一操作的并发登记。"""
        if (
            intent.tenant_id != self._scope["tenant"]
            or intent.task_id != self._scope["task"]
            or intent.registry_id is None
            or intent.parameter_snapshot_version != snapshot_version
            or (intent.operation_type, intent.operation_scope, intent.parameter_contract_version)
            != (contract.operation_type, contract.operation_scope, contract.contract_version)
        ):
            raise LedgerConflict("ledger intent or contract mismatch")
        proof = self._fingerprinter.fingerprint(
            contract,
            params,
            algorithm_version=intent.fingerprint_version,
            key_version=intent.fingerprint_key_version,
        )
        if not hmac.compare_digest(intent.request_fingerprint, proof):
            raise LedgerConflict("ledger fingerprint mismatch")
        try:
            data = await self._session.scalar(
                _CREATE,
                {
                    **self._scope,
                    "event": intent.origin_event_id,
                    "receipt": draft.receipt_id,
                    "operation": intent.operation_id,
                    "registry": intent.registry_id,
                    "fingerprint": proof,
                    "contract": contract.contract_version,
                    "snapshot": snapshot_version,
                    "details": json.dumps(draft.model_dump(exclude={"receipt_id"})),
                },
            )
        except DBAPIError as error:
            if getattr(error.orig, "sqlstate", "") in {"P3701", "P3702"}:
                raise LedgerConflict("ledger identity or eligibility mismatch") from None
            raise
        return LedgerSnapshot.model_validate(data)

    async def get(self, ledger_id: UUID) -> LedgerSnapshot | None:
        """按已授权 Task 内的 Ledger ID 读取。"""
        rows = await self.list(ledger_id=ledger_id, limit=1)
        return rows[0] if rows else None

    async def list(
        self,
        *,
        ledger_id: UUID | None = None,
        operation_id: UUID | None = None,
        event_id: UUID | None = None,
        registry_id: UUID | None = None,
        status: LedgerStatus | None = None,
        limit: int = 100,
    ) -> list[LedgerSnapshot]:
        """按 ID、操作、事件、登记或状态筛选，始终限于当前授权 Task。"""
        if not 1 <= limit <= 100:
            raise ValueError("ledger result limit must be between 1 and 100")
        results = await self._session.scalars(
            _READ,
            {
                **self._scope,
                "ledger": ledger_id,
                "operation": operation_id,
                "event": event_id,
                "registry": registry_id,
                "status": status,
                "limit": limit,
            },
        )
        return [LedgerSnapshot.model_validate(row) for row in results]

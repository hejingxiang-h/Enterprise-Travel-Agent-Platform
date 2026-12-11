"""可信生产者从不可变对象重算摘要后调用受限登记。"""

import hashlib
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.workers.idempotency_contracts import OperationContract, RequestFingerprinter
from app.workers.isolated_booking_request import compile_flight_booking, verify_booking_original
from app.workers.trusted_request import (
    ConnectorBinding,
    ImmutableObjectStore,
    RequestIntegrityError,
    compile_mock_travel,
    read_verified,
    verify_original,
)


@dataclass(frozen=True, slots=True)
class SnapshotTarget:
    """从已核验的同租户业务事实取得的快照目标。"""

    tenant: UUID
    task: UUID
    ledger: UUID
    snapshot: UUID
    version: int
    object_ref: str


class TrustedRequestRepository:
    """运行身份持独立事务；对象 I/O 与编译必须先于数据库查询。"""

    def __init__(self, session: AsyncSession, store: ImmutableObjectStore) -> None:
        self._session = session
        self._store = store

    async def register_snapshot(
        self,
        target: SnapshotTarget,
        contract: OperationContract,
        fingerprinter: RequestFingerprinter,
        intent: tuple[bytes, int, int],
        registry: tuple[bytes, int, int],
    ) -> UUID:
        """重算原始对象的双历史指纹，然后由库内再次约束版本及归属。"""
        raw = read_verified(self._store, target.tenant, target.object_ref)
        verify = (
            verify_booking_original if contract.operation_type == "BOOK_FLIGHT" else verify_original
        )
        digest = verify(raw, contract, fingerprinter, intent, registry)
        return await self._session.scalar(
            text(
                "SELECT trusted_request_api.register_snapshot(:tenant,:task,:ledger,:snapshot,"
                ":version,:ref,:hash,:imac,:rmac,:contract,CAST(:ialg AS smallint),"
                "CAST(:ikey AS smallint),CAST(:ralg AS smallint),CAST(:rkey AS smallint))"
            ),
            {
                "tenant": target.tenant,
                "task": target.task,
                "ledger": target.ledger,
                "snapshot": target.snapshot,
                "version": target.version,
                "ref": target.object_ref,
                "hash": hashlib.sha256(raw).digest(),
                "imac": digest,
                "rmac": registry[0],
                "contract": contract.contract_version,
                "ialg": intent[1],
                "ikey": intent[2],
                "ralg": registry[1],
                "rkey": registry[2],
            },
        )

    async def register_artifact(
        self,
        target: SnapshotTarget,
        artifact_id: UUID,
        binding: ConnectorBinding,
    ) -> UUID:
        """先核验对象版本、编译与写入对象，再登记库内固定目录版本。"""
        raw = read_verified(self._store, target.tenant, target.object_ref)
        compile_request = (
            compile_flight_booking
            if binding.connector_id == "mock-flight-booking"
            else compile_mock_travel
        )
        compiled = compile_request(raw, target.tenant, target.snapshot, binding)
        ref = self._store.write_version(target.tenant, compiled.wire)
        if ref != f"sha256:{compiled.request_digest.hex()}":
            raise RequestIntegrityError("Artifact object reference mismatch")
        return await self._session.scalar(
            text(
                "SELECT trusted_request_api.register_artifact(:tenant,:task,:ledger,:snapshot,"
                ":artifact,:connector,:version,:provider,:account,:operation,:build,:request,:envelope,:source)"
            ),
            {
                "tenant": target.tenant,
                "task": target.task,
                "ledger": target.ledger,
                "snapshot": target.snapshot,
                "artifact": artifact_id,
                "connector": binding.connector_id,
                "version": binding.version,
                "provider": binding.provider,
                "account": binding.account_ref,
                "operation": binding.operation_type,
                "build": binding.build_digest,
                "request": compiled.request_digest,
                "envelope": compiled.envelope_digest,
                "source": hashlib.sha256(raw).digest(),
            },
        )

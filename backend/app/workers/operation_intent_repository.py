"""通过受限 PostgreSQL 函数持久化和恢复操作意图。"""

import hmac
import json
import logging
from collections import Counter
from collections.abc import Mapping
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.workers.idempotency_contracts import (
    IdempotencyFingerprintMismatch,
    IdempotencyKeyProvider,
    OperationContract,
    OperationIdentity,
    RequestFingerprinter,
)
from app.workers.operation_intent_schema import (
    IntentBindingConflict,
    IntentConflict,
    IntentDraft,
    IntentFingerprintConflict,
    IntentSnapshot,
)

logger = logging.getLogger(__name__)
_METRICS = ("created", "reused", "binding_conflict", "fingerprint_conflict", "restore")
_ENSURE = text("""
    SELECT (r.intent).*, r.created FROM intent_api.ensure_intent(
        :tenant,:task,:event,:slot,:revision,CAST(:details AS jsonb),:digest,
        CAST(:algorithm AS smallint),CAST(:key AS smallint),:previous
    ) r
""")
_FIND = text("SELECT * FROM intent_api.find_intent(:tenant,:task,:operation,:slot,:revision)")
_CANDIDATE = text("""
    SELECT * FROM intent_api.registry_versions(:tenant,:task,:event,:registry,:key_digest)
""")
_BIND = text("""
    SELECT * FROM intent_api.bind_registry(
        :tenant,:task,:operation,:registry,:key_digest,:intent_proof,:registry_proof,
        CAST(:algorithm AS smallint),CAST(:key AS smallint)
    )
""")


class IntentMetrics:
    """进程内调用计数。事务是否最终提交由应用层管理。"""

    def __init__(self) -> None:
        self._counts: Counter[str] = Counter()

    def record(self, result: str) -> None:
        """只记录固定结果，不记录输入或高基数标签。"""
        self._counts[result] += 1
        logger.info("operation_intent_%s", result)

    def render(self) -> str:
        """导出固定名称的指标，供后续 Runtime 接入。"""
        return "".join(
            f"# TYPE operation_intent_{key}_total counter\n"
            f"operation_intent_{key}_total {self._counts[key]}\n"
            for key in _METRICS
        )


class OperationIntentRepository:
    """会话由可信应用开启租户事务，仓储不自行提交。"""

    def __init__(
        self,
        session: AsyncSession,
        tenant_id: UUID,
        task_id: UUID,
        fingerprinter: RequestFingerprinter,
        metrics: IntentMetrics,
    ) -> None:
        self._session = session
        self._scope = {"tenant": tenant_id, "task": task_id}
        self._fingerprinter = fingerprinter
        self._metrics = metrics

    def _require_contract(
        self, expected: str, contract: OperationContract | None
    ) -> OperationContract:
        """缺失或错误的历史契约不能回退到当期版本。"""
        if contract is None:
            self._metrics.record("fingerprint_conflict")
            raise IntentFingerprintConflict("historical parameter contract unavailable")
        if contract.contract_version != expected:
            self._metrics.record("fingerprint_conflict")
            raise IntentFingerprintConflict("parameter contract version mismatch")
        return contract

    def _verify(
        self,
        intent: IntentSnapshot,
        snapshot_version: int,
        contract: OperationContract | None,
        params: Mapping[str, object],
    ) -> bytes:
        contract = self._require_contract(intent.parameter_contract_version, contract)
        try:
            proof = self._fingerprinter.fingerprint(
                contract,
                params,
                algorithm_version=intent.fingerprint_version,
                key_version=intent.fingerprint_key_version,
            )
        except IdempotencyFingerprintMismatch:
            self._metrics.record("fingerprint_conflict")
            raise IntentFingerprintConflict("historical fingerprint version unavailable") from None
        if (
            intent.parameter_snapshot_version != snapshot_version
            or (intent.operation_type, intent.operation_scope)
            != (contract.operation_type, contract.operation_scope)
            or not hmac.compare_digest(intent.request_fingerprint, proof)
        ):
            self._metrics.record("fingerprint_conflict")
            raise IntentFingerprintConflict("intent fingerprint or snapshot version mismatch")
        return proof

    async def create(
        self, draft: IntentDraft, contract: OperationContract, params: Mapping[str, object]
    ) -> IntentSnapshot:
        """生成或复用确定修订。复用时只比较，绝不覆盖历史。"""
        self._require_contract(draft.parameter_contract_version, contract)
        details = json.dumps(
            {
                "kind": contract.operation_type,
                "scope": contract.operation_scope,
                "contract_version": draft.parameter_contract_version,
                "snapshot_ref": draft.parameter_snapshot_ref,
                "authorization_ref": draft.authorization_ref,
                "snapshot_version": draft.parameter_snapshot_version,
            }
        )
        try:
            result = await self._session.execute(
                _ENSURE,
                {
                    **self._scope,
                    "event": draft.origin_event_id,
                    "slot": draft.action_slot,
                    "revision": draft.intent_revision,
                    "details": details,
                    "digest": self._fingerprinter.fingerprint(contract, params),
                    "algorithm": self._fingerprinter.algorithm_version,
                    "key": self._fingerprinter.active_key_version,
                    "previous": draft.supersedes_operation_id,
                },
            )
        except DBAPIError as error:
            if getattr(error.orig, "sqlstate", "") == "P3601":
                raise IntentConflict("intent revision conflict") from None
            raise
        row = dict(result.mappings().one())
        created = row.pop("created")
        intent = IntentSnapshot.model_validate(row)
        if not created:
            self._verify(intent, draft.parameter_snapshot_version, contract, params)
            if (
                IntentDraft.model_validate(intent.model_dump(include=set(IntentDraft.model_fields)))
                != draft
            ):
                raise IntentConflict("immutable intent metadata mismatch")
        self._metrics.record("created" if created else "reused")
        return intent

    async def find(
        self,
        *,
        operation_id: UUID | None = None,
        action_slot: str | None = None,
        intent_revision: int | None = None,
    ) -> IntentSnapshot | None:
        """按操作 ID 或已授权的槽位及精确修订读取，不读取最新修订作为替代。"""
        if operation_id is None:
            if not action_slot or intent_revision is None or intent_revision < 1:
                raise ValueError("an exact slot revision is required")
        elif action_slot is not None or intent_revision is not None:
            raise ValueError("provide one intent locator")
        result = await self._session.execute(
            _FIND,
            {
                **self._scope,
                "operation": operation_id,
                "slot": action_slot,
                "revision": intent_revision,
            },
        )
        row = result.mappings().one_or_none()
        return IntentSnapshot.model_validate(dict(row)) if row is not None else None

    async def restore(
        self,
        action_slot: str,
        intent_revision: int,
        snapshot_version: int,
        contract: OperationContract | None,
        params: Mapping[str, object],
    ) -> IntentSnapshot | None:
        """重启后按原修订重新验证快照及历史密钥版本。"""
        intent = await self.find(action_slot=action_slot, intent_revision=intent_revision)
        if intent:
            self._verify(intent, snapshot_version, contract, params)
            self._metrics.record("restore")
        return intent

    async def bind(
        self,
        operation_id: UUID,
        registry_id: UUID,
        snapshot_version: int,
        contract: OperationContract,
        params: Mapping[str, object],
    ) -> IntentSnapshot:
        """绑定精确操作摘要。同 Event 的另一个登记仍不能使用。"""
        intent = await self.find(operation_id=operation_id)
        if not intent or (intent.registry_id is not None and intent.registry_id != registry_id):
            self._metrics.record("binding_conflict")
            raise IntentBindingConflict("intent registry binding conflict")
        proof = self._verify(intent, snapshot_version, contract, params)
        identity = OperationIdentity(
            intent.tenant_id,
            intent.operation_id,
            intent.task_id,
            intent.origin_event_id,
            intent.key_version,
        )
        key_digest = IdempotencyKeyProvider.digest(identity, contract)
        result = await self._session.execute(
            _CANDIDATE,
            {
                **self._scope,
                "event": intent.origin_event_id,
                "registry": registry_id,
                "key_digest": key_digest,
            },
        )
        candidate = result.one_or_none()
        if candidate is None:
            self._metrics.record("binding_conflict")
            raise IntentBindingConflict("registry unavailable for intent")
        try:
            registry_proof = self._fingerprinter.fingerprint(
                contract,
                params,
                algorithm_version=candidate.algorithm,
                key_version=candidate.key_version,
            )
        except IdempotencyFingerprintMismatch:
            self._metrics.record("fingerprint_conflict")
            raise IntentFingerprintConflict("registry fingerprint version unavailable") from None
        try:
            bound = await self._session.execute(
                _BIND,
                {
                    **self._scope,
                    "operation": operation_id,
                    "registry": registry_id,
                    "key_digest": key_digest,
                    "intent_proof": proof,
                    "registry_proof": registry_proof,
                    "algorithm": candidate.algorithm,
                    "key": candidate.key_version,
                },
            )
        except DBAPIError as error:
            code = getattr(error.orig, "sqlstate", "")
            if code == "P3603":
                self._metrics.record("fingerprint_conflict")
                raise IntentFingerprintConflict("registry fingerprint mismatch") from None
            if code in {"P3602", "23505", "23503"}:
                self._metrics.record("binding_conflict")
                raise IntentBindingConflict("intent registry binding conflict") from None
            raise
        return IntentSnapshot.model_validate(dict(bound.mappings().one()))

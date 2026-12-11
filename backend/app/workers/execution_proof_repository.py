"""持久授权证明的受限数据库端口。"""

import hashlib
from dataclasses import dataclass
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.workers.execution_proof_crypto import (
    AuthorityVersionBinding,
    ExecutionProofPayloadV2,
    sign_proof,
)
from app.workers.execution_proof_key_directory import ProofKeySnapshot
from app.workers.execution_proof_preflight import verify_proof_objects
from app.workers.idempotency_contracts import RequestFingerprinter
from app.workers.trusted_request import ImmutableObjectStore, RequestIntegrityError


@dataclass(frozen=True, slots=True)
class SignedExecutionProof:
    """签发方输出的完整不可变证明。"""

    payload: ExecutionProofPayloadV2
    signature: bytes


@dataclass(frozen=True, slots=True)
class VerifiedExecutionProof:
    """独立 verifier 在事务外计算的验签结果。"""

    proof: SignedExecutionProof
    key_digest: bytes


@dataclass(frozen=True, slots=True)
class ProofMaterial:
    """受限定位端口返回的不可变引用和事实摘要。"""

    snapshot_ref: str
    artifact_ref: str
    registry_fingerprint: tuple[bytes, int, int]
    facts: tuple[AuthorityVersionBinding, ...]


def prepare_signed_proof(
    payload: ExecutionProofPayloadV2,
    facts: tuple[AuthorityVersionBinding, ...],
    store: ImmutableObjectStore,
    fingerprinter: RequestFingerprinter,
    private_key: Ed25519PrivateKey,
    *,
    snapshot_ref: str,
    artifact_ref: str,
    registry_fingerprint: tuple[bytes, int, int],
) -> SignedExecutionProof:
    """须先结束定位事务，再从不可变对象复算并签名。"""
    verify_proof_objects(
        payload,
        facts,
        store,
        fingerprinter,
        snapshot_ref=snapshot_ref,
        artifact_ref=artifact_ref,
        registry_fingerprint=registry_fingerprint,
    )
    return SignedExecutionProof(payload, sign_proof(payload, private_key))


def independently_verify_proof(
    proof: SignedExecutionProof,
    key: ProofKeySnapshot,
) -> VerifiedExecutionProof:
    """验证实际 Ed25519 签名及 Key 身份，随后在独立事务登记。"""
    if not key.verifies(proof.payload, proof.signature):
        raise RequestIntegrityError("Invalid execution proof signature")
    return VerifiedExecutionProof(proof, hashlib.sha256(key.public_key).digest())


class ExecutionProofRepository:
    """调用方使用对应的独立数据库身份并管理事务。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def read_material(self, tenant: UUID, task: UUID, decision: UUID) -> ProofMaterial:
        """短事务读取签发资料，事务提交后再从对象存储取原件。"""
        rows = await self._session.execute(
            text("SELECT * FROM execution_proof_api.read_material(:tenant,:task,:decision)"),
            dict(tenant=tenant, task=task, decision=decision),
        )
        row = rows.mappings().one()
        facts = tuple(
            AuthorityVersionBinding.model_validate(
                item
                | dict(
                    subject_id=UUID(item["subject_id"]),
                    source_id=UUID(item["source_id"]),
                    content_digest=bytes.fromhex(item["content_digest"]),
                )
            )
            for item in row["bound_facts"] or ()
        )
        return ProofMaterial(
            row["snapshot_ref"],
            row["artifact_ref"],
            (
                row["registry_fingerprint"],
                row["registry_fingerprint_version"],
                row["registry_fingerprint_key_version"],
            ),
            facts,
        )

    async def register(self, proof: SignedExecutionProof) -> UUID:
        """签发 LOGIN 写入，数据库复核所有关联版本。"""
        args = self._binding(proof)
        rows = await self._session.execute(
            text("SELECT execution_proof_api.register(:tenant,:task,:body,:signature)"),
            args,
        )
        return rows.scalar_one()

    async def record_verification(self, verification: VerifiedExecutionProof) -> UUID:
        """验签 LOGIN 原子确认原始正文与目录快照，拒绝旧公钥结果。"""
        args = self._binding(verification.proof) | {"digest": verification.key_digest}
        rows = await self._session.execute(
            text(
                "SELECT execution_proof_api.record_verification("
                ":tenant,:task,:body,:signature,:digest)"
            ),
            args,
        )
        return rows.scalar_one()

    async def revoke(self, tenant: UUID, task: UUID, proof: UUID) -> None:
        """安全管理员追加撤销。"""
        await self._session.execute(
            text("SELECT execution_proof_api.revoke(:tenant,:task,:proof)"),
            dict(tenant=tenant, task=task, proof=proof),
        )

    @staticmethod
    def _binding(proof: SignedExecutionProof) -> dict[str, UUID | bytes]:
        return dict(
            tenant=proof.payload.tenant_id,
            task=proof.payload.task_id,
            body=proof.payload.signing_bytes(),
            signature=proof.signature,
        )

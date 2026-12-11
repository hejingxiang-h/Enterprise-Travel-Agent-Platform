"""受限公钥读取与锁外独立验签。"""

from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.workers.execution_proof_crypto import ExecutionProofPayloadV2, verify_proof


class ProofKeySnapshot(BaseModel):
    """当前目录的只读快照。验签事实登记时必须重新取得并核对目录锁。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: UUID
    task_id: UUID
    key_id: str
    key_version: int
    public_key: bytes
    issuer_id: UUID
    issuer_credential_epoch: int

    def verifies(self, payload: ExecutionProofPayloadV2, signature: bytes) -> bool:
        """完成锁外验签和签发身份比对。成功只代表该快照验签通过。"""
        if (
            self.tenant_id,
            self.task_id,
            self.key_id,
            self.key_version,
            self.issuer_id,
            self.issuer_credential_epoch,
        ) != (
            payload.tenant_id,
            payload.task_id,
            payload.signing_key_id,
            payload.signing_key_version,
            payload.issuer_id,
            payload.issuer_credential_epoch,
        ):
            return False
        return verify_proof(payload, signature, Ed25519PublicKey.from_public_bytes(self.public_key))


class ProofKeyDirectory:
    """在独立 verifier 数据库会话内取得公钥，调用方负责及时结束事务。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def read(self, tenant: UUID, task: UUID, key_id: str, version: int) -> ProofKeySnapshot:
        """按原始 Key 版本读取，目录拒绝已过期、撤销或不同主体的 Key。"""
        rows = await self._session.execute(
            text("SELECT * FROM execution_proof_key_api.read_key(:tenant,:task,:key,:version)"),
            dict(tenant=tenant, task=task, key=key_id, version=version),
        )
        return ProofKeySnapshot.model_validate(
            dict(rows.mappings().one())
            | dict(tenant_id=tenant, task_id=task, key_id=key_id, key_version=version)
        )

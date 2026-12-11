"""使用可信来源的签名原件登记证据，不从普通 Worker 消息推断业务结果。"""

import hmac
import json
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid5

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.workers.recovery_evidence_crypto import RecoveryEvidenceEnvelope, RecoveryEvidenceFact
from app.workers.trusted_request import ImmutableObjectStore, RequestIntegrityError, read_verified

_SOURCE_DOMAIN = b"enterprise-travel/isolated-provider-evidence/v1\0"
_OBSERVATION_NAMESPACE = UUID("f30f64a3-8e4e-4506-9714-8ce040ecd053")


def evidence_observation_id(tenant: UUID, provider: str, account: str, source_ref: str) -> UUID:
    """相同来源记录总是产生相同的观察标识。"""
    return uuid5(_OBSERVATION_NAMESPACE, f"{tenant}/{provider}/{account}/{source_ref}")


@dataclass(frozen=True, slots=True)
class TrustedEvidenceSource:
    """按隔离 Provider 和账户固定原厂验签公钥。"""

    provider: str
    account: str
    public_key: Ed25519PublicKey

    def verify(
        self,
        store: ImmutableObjectStore,
        tenant: UUID,
        object_ref: str,
        signature: bytes,
    ) -> RecoveryEvidenceFact:
        """按内容地址读取和验签，再校验来源及稳定观测身份。"""
        raw = read_verified(store, tenant, object_ref)
        if len(raw) > 8192:
            raise RequestIntegrityError("Evidence object exceeds size limit")
        try:
            self.public_key.verify(signature, _SOURCE_DOMAIN + raw)
        except InvalidSignature as exc:
            raise RequestIntegrityError("Untrusted evidence source signature") from exc
        fact = RecoveryEvidenceFact.model_validate_json(raw)
        if (
            fact.tenant_id != tenant
            or (fact.provider, fact.provider_account_ref) != (self.provider, self.account)
            or fact.observation_id
            != evidence_observation_id(tenant, self.provider, self.account, fact.source_ref)
        ):
            raise RequestIntegrityError("Evidence source identity mismatch")
        return fact


async def register_verified_evidence(
    sessions: async_sessionmaker[AsyncSession],
    envelope: RecoveryEvidenceEnvelope,
    signature: bytes,
    signing_key: Ed25519PublicKey,
) -> UUID:
    """校验内部信封后提交证据；数据库锁内核对 Verifier、Key 和任务授权。"""
    if not envelope.verify(signature, signing_key):
        raise RequestIntegrityError("Invalid verifier signature")
    fact = envelope.fact
    payload = fact.model_dump(mode="json") | {
        "canonical_version": 1,
        "schema_version": 1,
        "signature_version": 1,
        "verifier_id": str(envelope.verifier_id),
        "signing_key_id": envelope.signing_key_id,
        "signed_at": envelope.signed_at.isoformat(),
        "request_digest": "\\x" + fact.request_digest.hex(),
        "fact_digest": "\\x" + fact.digest().hex(),
        "signature": "\\x" + signature.hex(),
    }
    async with sessions.begin() as db:
        await db.execute(
            text("SELECT set_config('app.tenant_id',:tenant,true)"),
            {"tenant": str(fact.tenant_id)},
        )
        registered = await db.scalar(
            text("SELECT evidence_api.register_fact(CAST(:fact AS jsonb),:key)"),
            {"fact": json.dumps(payload), "key": signing_key.public_bytes_raw()},
        )
        if not hmac.compare_digest(str(registered), str(fact.observation_id)):
            raise RequestIntegrityError("Unexpected evidence registration identity")
    return fact.observation_id


async def verify_and_register_evidence(
    sessions: async_sessionmaker[AsyncSession],
    source: TrustedEvidenceSource,
    store: ImmutableObjectStore,
    *,
    tenant: UUID,
    object_ref: str,
    source_signature: bytes,
    verifier_id: UUID,
    signing_key_id: str,
    signed_at: datetime,
    signer: Ed25519PrivateKey,
) -> UUID:
    """在事务外验证原件，随后由独立 Verifier 签发并写入。"""
    fact = source.verify(store, tenant, object_ref, source_signature)
    envelope = RecoveryEvidenceEnvelope(
        fact=fact, verifier_id=verifier_id, signing_key_id=signing_key_id, signed_at=signed_at
    )
    return await register_verified_evidence(
        sessions, envelope, envelope.sign(signer), signer.public_key()
    )

"""对账证据的内部签名格式。调用方负责外部来源核验和受限身份鉴权。"""

import hashlib
from datetime import UTC, datetime
from typing import Annotated, Literal, Self
from unicodedata import normalize
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from app.workers.execution_proof_crypto import Digest, Identifier, Version

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_FACT_DOMAIN = b"enterprise-travel/recovery-evidence-fact/v1\0"
_SIGNATURE_DOMAIN = b"enterprise-travel/recovery-evidence-signature/v1\0"


def _text(value: str) -> bytes:
    """按 NFC 和四字节大端长度编码文本，消除串联歧义。"""
    data = normalize("NFC", value).encode("utf-8")
    return len(data).to_bytes(4, "big") + data


def _instant(value: datetime) -> bytes:
    """以 UTC 微秒编码时间，避免浮点转换丢失精度。"""
    delta = value.astimezone(UTC) - _EPOCH
    micros = (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds
    return micros.to_bytes(8, "big", signed=True)


class RecoveryEvidenceFact(BaseModel):
    """冻结同一业务代次、供应商账号和请求对应的规范事实。"""

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, val_json_bytes="hex", ser_json_bytes="hex"
    )

    tenant_id: UUID
    task_id: UUID
    ledger_id: UUID
    permit_id: UUID
    generation: Version
    observation_id: UUID
    provider: Identifier
    provider_account_ref: Identifier
    provider_request_id: Identifier
    request_digest: Digest
    source_ref: Identifier
    source_kind: Literal["SIGNED_PROVIDER_FACT", "AUTHENTICATED_PROVIDER_QUERY"]
    contract_version: Identifier
    observed_at: AwareDatetime
    outcome: Literal["SUCCEEDED", "FAILED_CONFIRMED", "INCONCLUSIVE"]
    external_reference: Annotated[str, Field(min_length=1, max_length=120)] | None = None

    @model_validator(mode="after")
    def validate_result(self) -> Self:
        """成功需要外部引用；不明确结果不得携带已确认效果。"""
        if (self.external_reference is not None) != (self.outcome == "SUCCEEDED"):
            raise ValueError("Inconsistent recovery evidence result")
        return self

    def canonical_bytes(self) -> bytes:
        """按 v1 固定顺序编码，单独绑定证据版本和最终请求摘要。"""
        return b"".join(
            (
                _FACT_DOMAIN,
                self.tenant_id.bytes,
                self.task_id.bytes,
                self.ledger_id.bytes,
                self.permit_id.bytes,
                self.generation.to_bytes(8, "big"),
                self.observation_id.bytes,
                _text(self.provider),
                _text(self.provider_account_ref),
                _text(self.provider_request_id),
                self.request_digest,
                _text(self.source_kind),
                _text(self.source_ref),
                _text(self.contract_version),
                _instant(self.observed_at),
                _text(self.outcome),
                b"\0"
                if self.external_reference is None
                else b"\1" + _text(self.external_reference),
            )
        )

    def digest(self) -> bytes:
        """计算锁内复核和幂等比较使用的摘要。"""
        return hashlib.sha256(self.canonical_bytes()).digest()


class RecoveryEvidenceEnvelope(BaseModel):
    """绑定独立验证者和 Key 的内部签名信封。"""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    fact: RecoveryEvidenceFact
    verifier_id: UUID
    signing_key_id: Identifier
    signed_at: AwareDatetime

    @model_validator(mode="after")
    def validate_signing_order(self) -> Self:
        """验证者须先观察证据后签发。"""
        if self.signed_at < self.fact.observed_at:
            raise ValueError("Evidence signing precedes observation")
        return self

    def signing_bytes(self) -> bytes:
        """绑定算法、规范化版本、Schema 版本及不可变证据身份。"""
        return b"".join(
            (
                _SIGNATURE_DOMAIN,
                _text("Ed25519"),
                b"\x00\x01\x00\x01",
                self.fact.digest(),
                self.fact.observation_id.bytes,
                self.verifier_id.bytes,
                _text(self.signing_key_id),
                _instant(self.signed_at),
            )
        )

    def sign(self, key: Ed25519PrivateKey) -> bytes:
        """在数据库锁外用隔离验证者私钥签发。"""
        return key.sign(self.signing_bytes())

    def verify(self, signature: bytes, key: Ed25519PublicKey) -> bool:
        """只验证密码学签名；Key 权限和撤销由锁内可信目录校验。"""
        try:
            key.verify(signature, self.signing_bytes())
        except InvalidSignature:
            return False
        return True

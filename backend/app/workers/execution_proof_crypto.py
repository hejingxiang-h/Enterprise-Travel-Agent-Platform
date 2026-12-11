"""执行授权证明的版本化签名正文，不访问数据库或对象存储。"""

import hashlib
from datetime import UTC, datetime
from typing import Annotated, ClassVar, Literal, Self
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.workers.trusted_request import canonical_json

_DOMAIN = b"enterprise-travel/execution-authorization-proof/v1\x00"
Digest = Annotated[bytes, Field(min_length=32, max_length=32)]
Version = Annotated[int, Field(ge=1, le=2**63 - 1)]
Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")]


class ExecutionProofPayload(BaseModel):
    """签名覆盖的字段。签发入口须从可信记录组装此模型。"""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    _version: ClassVar[int] = 1
    _domain: ClassVar[bytes] = _DOMAIN

    tenant_id: UUID
    task_id: UUID
    ledger_id: UUID
    proof_id: UUID
    snapshot_id: UUID
    artifact_id: UUID
    permit_id: UUID
    gateway_id: UUID
    generation: Version
    task_fence: Version
    gateway_fence: Version
    expected_ledger_version: Version
    gateway_credential_epoch: Version
    operation_type: Identifier
    operation_scope: Identifier
    business_fingerprint: Digest
    fingerprint_version: Version
    fingerprint_key_version: Version
    provider_request_digest: Digest
    artifact_envelope_digest: Digest
    connector_id: Identifier
    connector_version: Identifier
    connector_build_digest: Digest
    canonical_version: Version
    provider_id: Identifier
    provider_account_id: Identifier
    decision_id: UUID
    policy_id: Identifier
    policy_version: Version
    decision_kind: Identifier
    issuer_id: UUID
    issuer_credential_epoch: Version
    signing_key_id: Identifier
    signing_key_version: Version
    issued_at: datetime
    not_before: datetime
    expires_at: datetime

    @model_validator(mode="after")
    def validate_time_window(self) -> Self:
        """明确 UTC 语义，并拒绝无效时间窗。"""
        for instant in (self.issued_at, self.not_before, self.expires_at):
            if instant.utcoffset() is None:
                raise ValueError("Proof timestamp must include a UTC offset")
        if not self.issued_at <= self.not_before < self.expires_at:
            raise ValueError("Invalid proof time window")
        return self

    def signing_bytes(self) -> bytes:
        """绑定签名域、算法、所有字段和固定的 UTC 微秒精度。"""
        values: dict[str, str | int | None] = {}
        for name, value in self.model_dump().items():
            if isinstance(value, datetime):
                value = value.astimezone(UTC).isoformat(timespec="microseconds")
            elif isinstance(value, bytes):
                value = value.hex()
            elif isinstance(value, UUID):
                value = str(value)
            values[name] = value
        return self._domain + canonical_json(
            {"algorithm": "Ed25519", "payload": values, "version": self._version}
        )

    def payload_digest(self) -> bytes:
        """单独计算 Proof 正文摘要，供持久化绑定。"""
        return hashlib.sha256(self.signing_bytes()).digest()


class AuthorityVersionBinding(BaseModel):
    """来自 Decision 关系表的版本、已固化正文摘要与权威来源。"""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    kind: Literal["IDENTITY", "ROLE", "BUDGET", "QUOTE", "POLICY"]
    subject_id: UUID
    version: Version
    source_id: UUID
    content_digest: Digest


def decision_facts_digest(facts: tuple[AuthorityVersionBinding, ...]) -> bytes:
    """按固定类别、主体次序提交全部事实绑定，拒绝重复身份。"""
    ordered = sorted(facts, key=lambda fact: (fact.kind, fact.subject_id))
    if len({(fact.kind, fact.subject_id) for fact in facts}) != len(facts):
        raise ValueError("Duplicate authority fact binding")
    mandatory = {"IDENTITY", "ROLE", "BUDGET", "QUOTE", "POLICY"}
    if {fact.kind for fact in facts} != mandatory or len(facts) not in (5, 6):
        raise ValueError("Incomplete authority fact binding")
    if any(sum(fact.kind == kind for fact in facts) != 1 for kind in mandatory - {"ROLE"}):
        raise ValueError("Ambiguous authority fact binding")
    return hashlib.sha256(
        b"enterprise-travel/decision-authority-facts/v1\x00"
        + canonical_json(
            [
                [
                    fact.kind,
                    str(fact.subject_id),
                    fact.version,
                    str(fact.source_id),
                    fact.content_digest.hex(),
                ]
                for fact in ordered
            ]
        )
    ).digest()


class ExecutionProofPayloadV2(ExecutionProofPayload):
    """在原 v1 字段之外绑定决定采用的事实及批准的预订金额。"""

    _version: ClassVar[int] = 2
    _domain: ClassVar[bytes] = b"enterprise-travel/execution-authorization-proof/v2\x00"

    task_fence: Annotated[int, Field(ge=0, le=2**63 - 1)]
    decision_kind: Literal["MANUAL", "POLICY_EXEMPTION"]
    approval_id: UUID | None
    authority_facts_digest: Digest
    authorized_amount_minor: Annotated[int, Field(ge=1, le=10**12)]
    authorized_currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    authorized_quote_version: Version
    quote_fact_version: Version

    @model_validator(mode="after")
    def validate_approval_binding(self) -> Self:
        """审批标识的可空性与决定种类保持一致。"""
        if (self.approval_id is not None) != (self.decision_kind == "MANUAL"):
            raise ValueError("Proof approval binding mismatch")
        return self


def sign_proof(payload: ExecutionProofPayload, key: Ed25519PrivateKey) -> bytes:
    """签发主体在数据库行锁外签名，调用方负责私钥隔离。"""
    return key.sign(payload.signing_bytes())


def verify_proof(payload: ExecutionProofPayload, signature: bytes, key: Ed25519PublicKey) -> bool:
    """仅检查签名真伪，Key 授权、撤销和有效期由独立可信入口验证。"""
    try:
        key.verify(signature, payload.signing_bytes())
    except InvalidSignature:
        return False
    return True

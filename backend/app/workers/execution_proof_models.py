"""证明原件及独立回执的 SQLAlchemy 映射。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    LargeBinary,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base

_KEY = ("tenant_id", "task_id", "key_id", "key_version")
_DECISION = ("tenant_id", "task_id", "decision_id")
_PROOF = ("tenant_id", "task_id", "proof_id", "body_digest")


class ExecutionProof(Base):
    """固定签名正文、Key 版本和 Decision 关联。"""

    __tablename__ = "execution_proofs"
    __table_args__ = (
        UniqueConstraint(*_PROOF),
        ForeignKeyConstraint(
            _DECISION, tuple(f"execution_decisions.{c}" for c in _DECISION), ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(
            _KEY, tuple(f"execution_proof_keys.{c}" for c in _KEY), ondelete="RESTRICT"
        ),
        CheckConstraint("issued_at<=not_before AND not_before<expires_at", name="window"),
        CheckConstraint(
            "octet_length(signature)=64 AND octet_length(body)<=8192 AND body_digest=sha256(body)",
            name="signature_body",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID]
    proof_id: Mapped[UUID] = mapped_column(primary_key=True)
    decision_id: Mapped[UUID]
    key_id: Mapped[str] = mapped_column(Text)
    key_version: Mapped[int] = mapped_column(BigInteger)
    issuer_id: Mapped[UUID]
    issuer_epoch: Mapped[int] = mapped_column(BigInteger)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    not_before: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    body: Mapped[bytes] = mapped_column(LargeBinary)
    body_digest: Mapped[bytes] = mapped_column(LargeBinary)
    signature: Mapped[bytes] = mapped_column(LargeBinary)


class ExecutionProofVerification(Base):
    """独立真实验签 LOGIN 追加的正文摘要回执。"""

    __tablename__ = "execution_proof_verifications"
    __table_args__ = (
        ForeignKeyConstraint(
            _PROOF, tuple(f"execution_proofs.{c}" for c in _PROOF), ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(
            ("tenant_id", "task_id", "verifier_id", "verifier_epoch", "verifier_purpose"),
            (
                "execution_proof_principals.tenant_id",
                "execution_proof_principals.task_id",
                "execution_proof_principals.principal_id",
                "execution_proof_principals.credential_epoch",
                "execution_proof_principals.purpose",
            ),
            ondelete="RESTRICT",
        ),
        CheckConstraint("verifier_purpose='VERIFIER'", name="purpose"),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID]
    proof_id: Mapped[UUID] = mapped_column(primary_key=True)
    body_digest: Mapped[bytes] = mapped_column(LargeBinary)
    verifier_id: Mapped[UUID]
    verifier_epoch: Mapped[int] = mapped_column(BigInteger)
    verifier_purpose: Mapped[str] = mapped_column(Text, server_default=text("'VERIFIER'"))
    verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ExecutionProofRevocation(Base):
    """管理员撤销与证明原件分别追加。"""

    __tablename__ = "execution_proof_revocations"
    __table_args__ = (
        ForeignKeyConstraint(
            ("tenant_id", "proof_id"),
            ("execution_proofs.tenant_id", "execution_proofs.proof_id"),
            ondelete="RESTRICT",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    proof_id: Mapped[UUID] = mapped_column(primary_key=True)
    revoked_by: Mapped[UUID]
    revoked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

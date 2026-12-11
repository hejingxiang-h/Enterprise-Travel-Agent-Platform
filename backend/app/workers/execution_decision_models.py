"""执行决定、事实版本关系和终止事实的数据库映射。"""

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
)
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base


def _restrict(table: str, source: tuple[str, ...], target: tuple[str, ...] | None = None):
    return ForeignKeyConstraint(
        source, tuple(f"{table}.{col}" for col in (target or source)), ondelete="RESTRICT"
    )


_ARTIFACT = ("tenant_id", "task_id", "ledger_id", "snapshot_id", "artifact_id")
_PERMIT = ("tenant_id", "task_id", "ledger_id", "permit_id")
_FACT = ("tenant_id", "task_id", "fact_kind", "subject_id", "fact_version")


class ExecutionDecision(Base):
    """决定在同一事务保存当前许可、原始产物、授权类型和数据库时间。"""

    __tablename__ = "execution_decisions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "permit_id"),
        UniqueConstraint("tenant_id", "task_id", "decision_id"),
        UniqueConstraint(
            "tenant_id",
            "task_id",
            "ledger_id",
            "generation",
            "permit_id",
            "snapshot_id",
            "artifact_id",
            "decision_id",
        ),
        _restrict("compiled_provider_requests", _ARTIFACT),
        _restrict("execution_approvals", (*_ARTIFACT, "approval_id")),
        _restrict("worker_permit_commands", _PERMIT),
        _restrict(
            "worker_side_effect_attempts", ("tenant_id", "ledger_id", "generation", "permit_id")
        ),
        CheckConstraint(
            "(decision_kind='MANUAL' AND approval_id IS NOT NULL) OR "
            "(decision_kind='POLICY_EXEMPTION' AND approval_id IS NULL)",
            name="kind",
        ),
        CheckConstraint(
            "generation>0 AND ledger_version>0 AND policy_version>0 AND "
            "amount_minor>0 AND expires_at>decided_at",
            name="range",
        ),
        CheckConstraint(
            "requester_id<>executor_id AND octet_length(request_digest)=32 AND "
            "octet_length(business_fingerprint)=32",
            name="binding",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    decision_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID]
    ledger_id: Mapped[UUID]
    snapshot_id: Mapped[UUID]
    artifact_id: Mapped[UUID]
    approval_id: Mapped[UUID | None]
    permit_id: Mapped[UUID]
    generation: Mapped[int] = mapped_column(BigInteger)
    ledger_version: Mapped[int] = mapped_column(BigInteger)
    requester_id: Mapped[UUID]
    executor_id: Mapped[UUID]
    decided_by: Mapped[UUID]
    policy_version: Mapped[int] = mapped_column(BigInteger)
    decision_kind: Mapped[str] = mapped_column(Text)
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(Text)
    request_digest: Mapped[bytes] = mapped_column(LargeBinary)
    business_fingerprint: Mapped[bytes] = mapped_column(LargeBinary)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ExecutionDecisionFactVersion(Base):
    """每条被采用事实的完整引用，可用于锁后验证版本。"""

    __tablename__ = "execution_decision_fact_versions"
    __table_args__ = (
        _restrict("execution_decisions", ("tenant_id", "task_id", "decision_id")),
        _restrict("execution_authority_facts", _FACT),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID]
    decision_id: Mapped[UUID] = mapped_column(primary_key=True)
    fact_kind: Mapped[str] = mapped_column(Text, primary_key=True)
    subject_id: Mapped[UUID] = mapped_column(primary_key=True)
    fact_version: Mapped[int] = mapped_column(BigInteger)


class ExecutionDecisionRevocation(Base):
    """保留决定原件，撤销只追加。"""

    __tablename__ = "execution_decision_revocations"
    __table_args__ = (_restrict("execution_decisions", ("tenant_id", "decision_id")),)

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    decision_id: Mapped[UUID] = mapped_column(primary_key=True)
    revoked_by: Mapped[UUID]
    revoked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

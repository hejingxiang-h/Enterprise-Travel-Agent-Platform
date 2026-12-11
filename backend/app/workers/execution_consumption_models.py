"""消费回执 ORM，权益只追加。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, ForeignKeyConstraint, LargeBinary, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base


def _fk(table: str, columns: tuple[str, ...], target: tuple[str, ...] | None = None):
    return ForeignKeyConstraint(
        columns, tuple(f"{table}.{name}" for name in (target or columns)), ondelete="RESTRICT"
    )


class ExecutionConsumptionReceiptRow(Base):
    """Proof、Permit、审批和执行代次均只能使用一次。"""

    __tablename__ = "execution_consumption_receipts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "permit_id"),
        UniqueConstraint("tenant_id", "ledger_id", "generation"),
        UniqueConstraint("tenant_id", "approval_id"),
        _fk("execution_proofs", ("tenant_id", "task_id", "proof_id", "body_digest")),
        _fk("worker_side_effect_attempts", ("tenant_id", "ledger_id", "generation", "permit_id")),
        _fk("execution_approvals", ("tenant_id", "approval_id")),
        _fk(
            "worker_side_effect_events",
            ("tenant_id", "ledger_id", "event_sequence"),
            ("tenant_id", "ledger_id", "sequence"),
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    proof_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID]
    body_digest: Mapped[bytes] = mapped_column(LargeBinary)
    permit_id: Mapped[UUID]
    ledger_id: Mapped[UUID]
    generation: Mapped[int] = mapped_column(BigInteger)
    gateway_id: Mapped[UUID]
    gateway_epoch: Mapped[int] = mapped_column(BigInteger)
    approval_id: Mapped[UUID | None]
    event_sequence: Mapped[int] = mapped_column(BigInteger)
    consumed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

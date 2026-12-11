"""隔离发送的 Scope、资格、观察与关闭回执。"""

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
from app.workers.side_effect_models import PostgresLoginName


def _fk(
    table: str, columns: tuple[str, ...], target: tuple[str, ...] | None = None
) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        columns, tuple(f"{table}.{c}" for c in (target or columns)), ondelete="RESTRICT"
    )


_PROOF = ("tenant_id", "proof_id")
_SEND = (*_PROOF, "send_id")
_OUTCOMES = "outcome IN ('SUCCEEDED','FAILED_CONFIRMED','UNKNOWN')"


class IsolatedSenderScope(Base):
    """绑定真实 LOGIN、任务和模拟账号。"""

    __tablename__ = "isolated_sender_scopes"
    __table_args__ = (_fk("agent_tasks", ("tenant_id", "task_id"), ("tenant_id", "id")),)

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID] = mapped_column(primary_key=True)
    login_name: Mapped[str] = mapped_column(PostgresLoginName(), primary_key=True)
    sender_id: Mapped[UUID]
    account: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class IsolatedExecutionDispatch(Base):
    """发送资格固定为一条不可变关系。"""

    __tablename__ = "isolated_execution_dispatches"
    __table_args__ = (
        UniqueConstraint(*_SEND),
        _fk("execution_consumption_receipts", _PROOF),
        CheckConstraint("octet_length(request_digest)=32", name="digest"),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    proof_id: Mapped[UUID] = mapped_column(primary_key=True)
    send_id: Mapped[UUID]
    sender_id: Mapped[UUID]
    sender_login: Mapped[str] = mapped_column(PostgresLoginName())
    provider_account: Mapped[str] = mapped_column(Text)
    operation_id: Mapped[UUID]
    request_digest: Mapped[bytes] = mapped_column(LargeBinary)
    claimed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class IsolatedDispatchObservation(Base):
    """保存已验证响应或未知送达。"""

    __tablename__ = "isolated_dispatch_observations"
    __table_args__ = (
        _fk("isolated_execution_dispatches", _SEND),
        CheckConstraint(_OUTCOMES, name="outcome"),
        CheckConstraint("(outcome='SUCCEEDED')=(provider_reference IS NOT NULL)", name="reference"),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    proof_id: Mapped[UUID] = mapped_column(primary_key=True)
    send_id: Mapped[UUID]
    outcome: Mapped[str] = mapped_column(Text)
    provider_reference: Mapped[UUID | None]
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class IsolatedAttemptClosure(Base):
    """同一 Proof 的关闭回执及对应 Ledger Event。"""

    __tablename__ = "isolated_attempt_closures"
    __table_args__ = (
        _fk("execution_consumption_receipts", _PROOF),
        _fk(
            "worker_side_effect_events",
            ("tenant_id", "ledger_id", "event_sequence"),
            ("tenant_id", "ledger_id", "sequence"),
        ),
        CheckConstraint(_OUTCOMES, name="outcome"),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    proof_id: Mapped[UUID] = mapped_column(primary_key=True)
    ledger_id: Mapped[UUID]
    event_sequence: Mapped[int] = mapped_column(BigInteger)
    outcome: Mapped[str] = mapped_column(Text)
    closed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

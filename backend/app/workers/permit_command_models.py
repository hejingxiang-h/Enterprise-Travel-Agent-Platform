"""Harness 受限签发范围与持久预约命令。"""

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
from app.workers.side_effect_models import PostgresLoginName


class WorkerPermitIssuerScope(Base):
    """受控部署为真实 Harness LOGIN 配置 Task 与 Gateway 范围。"""

    __tablename__ = "worker_permit_issuer_scopes"
    __table_args__ = (
        ForeignKeyConstraint(
            ("tenant_id", "task_id"),
            ("agent_tasks.tenant_id", "agent_tasks.id"),
            name="fk_permit_scope_task",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ("tenant_id", "gateway_id"),
            ("worker_gateway_principals.tenant_id", "worker_gateway_principals.gateway_id"),
            name="fk_permit_scope_gateway",
            ondelete="RESTRICT",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    login_name: Mapped[str] = mapped_column(PostgresLoginName(), primary_key=True)
    task_id: Mapped[UUID] = mapped_column(primary_key=True)
    gateway_id: Mapped[UUID] = mapped_column(primary_key=True)
    actor_id: Mapped[UUID]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class WorkerPermitCommand(Base):
    """存储发行身份和请求摘要，未来预约才会改变状态。"""

    __tablename__ = "worker_permit_commands"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "task_id", "ledger_id", "permit_id", name="uq_permit_command_identity"
        ),
        UniqueConstraint(
            "tenant_id", "ledger_id", "expected_version", name="uq_permit_command_version"
        ),
        ForeignKeyConstraint(
            ("tenant_id", "task_id", "ledger_id"),
            (
                "worker_side_effects.tenant_id",
                "worker_side_effects.task_id",
                "worker_side_effects.id",
            ),
            name="fk_permit_command_ledger",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "expected_version>=1 AND expires_at>issued_at AND octet_length(request_digest)=32",
            name="envelope",
        ),
        CheckConstraint(
            "(status='ISSUED' AND applied_generation IS NULL AND applied_sequence IS NULL "
            "AND resolved_at IS NULL) OR (status='SUPERSEDED' AND applied_generation IS NULL "
            "AND applied_sequence IS NULL AND resolved_at IS NOT NULL AND resolved_at>=issued_at) "
            "OR (status='APPLIED' AND applied_generation IS NOT NULL AND applied_generation>=1 "
            "AND applied_sequence IS NOT NULL AND applied_sequence>=1 "
            "AND resolved_at IS NOT NULL AND resolved_at>=issued_at)",
            name="lifecycle",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    permit_id: Mapped[UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()")
    )
    task_id: Mapped[UUID]
    ledger_id: Mapped[UUID]
    expected_version: Mapped[int] = mapped_column(BigInteger)
    issued_by: Mapped[UUID]
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    request_digest: Mapped[bytes] = mapped_column(LargeBinary)
    status: Mapped[str] = mapped_column(Text, server_default=text("'ISSUED'"))
    applied_generation: Mapped[int | None] = mapped_column(BigInteger)
    applied_sequence: Mapped[int | None] = mapped_column(BigInteger)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

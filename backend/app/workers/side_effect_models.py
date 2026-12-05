"""持久副作用、Gateway 身份和租约，以及追加式审计结构。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import UserDefinedType

from app.infrastructure.database.base import Base

_STATES = (
    "'PENDING','EXECUTING','SUCCEEDED','FAILED_CONFIRMED',"
    "'UNKNOWN','RECONCILIATION_REQUIRED','CANCELLED'"
)


class PostgresLoginName(UserDefinedType[str]):
    """匹配 pg_roles.rolname 的 PostgreSQL 原生类型。"""

    cache_ok = True

    def get_col_spec(self, **kwargs: object) -> str:
        """返回 PostgreSQL 存储类型。"""
        return "NAME"


def _restrict(
    name: str, columns: tuple[str, ...], target: str, keys: tuple[str, ...]
) -> ForeignKeyConstraint:
    """审计归属使用即时检查，父记录的删除不能清理历史。"""
    return ForeignKeyConstraint(
        columns, tuple(f"{target}.{key}" for key in keys), name=name, ondelete="RESTRICT"
    )


class WorkerSideEffect(Base):
    """一条意图仅对应一条 Ledger，执行代次不改变业务身份。"""

    __tablename__ = "worker_side_effects"
    __table_args__ = (
        PrimaryKeyConstraint("tenant_id", "id", name="pk_side_effects"),
        UniqueConstraint("tenant_id", "idempotency_key_id", name="uq_side_effects_registry"),
        UniqueConstraint("tenant_id", "task_id", "id", name="uq_side_effects_tenant_task_id"),
        UniqueConstraint(
            "tenant_id",
            "task_id",
            "id",
            "provider",
            "provider_account_ref",
            name="uq_side_effects_tenant_task_account",
        ),
        _restrict(
            "fk_side_effects_task", ("tenant_id", "task_id"), "agent_tasks", ("tenant_id", "id")
        ),
        _restrict(
            "fk_side_effects_origin",
            ("tenant_id", "task_id", "event_id"),
            "outbox_events",
            ("tenant_id", "task_id", "id"),
        ),
        _restrict(
            "fk_side_effects_receipt_task",
            ("tenant_id", "task_id", "event_id", "receipt_id"),
            "worker_receipts",
            ("tenant_id", "task_id", "event_id", "id"),
        ),
        _restrict(
            "fk_side_effects_registry",
            ("tenant_id", "task_id", "idempotency_key_id"),
            "worker_idempotency_keys",
            ("tenant_id", "owner_task_id", "id"),
        ),
        _restrict(
            "fk_side_effects_intent",
            ("tenant_id", "task_id", "event_id", "operation_id", "idempotency_key_id"),
            "worker_operation_intents",
            ("tenant_id", "task_id", "origin_event_id", "operation_id", "registry_id"),
        ),
        _restrict(
            "fk_side_effects_parent",
            ("tenant_id", "task_id", "parent_id"),
            "worker_side_effects",
            ("tenant_id", "task_id", "id"),
        ),
        CheckConstraint(f"effect_status IN ({_STATES})", name="status"),
        CheckConstraint("version >= 1 AND current_generation >= 0", name="version_generation"),
        CheckConstraint("parent_id <> id", name="parent_distinct"),
        CheckConstraint(
            "updated_at >= created_at "
            "AND (started_at IS NULL OR started_at BETWEEN created_at AND updated_at) "
            "AND (completed_at IS NULL OR completed_at BETWEEN "
            "coalesce(started_at, created_at) AND updated_at) "
            "AND ((effect_status IN ('SUCCEEDED','FAILED_CONFIRMED','CANCELLED')) "
            "= (completed_at IS NOT NULL)) "
            "AND (next_reconcile_at IS NULL OR effect_status IN "
            "('UNKNOWN','RECONCILIATION_REQUIRED'))",
            name="lifecycle",
        ),
        CheckConstraint(
            "last_error_code IS NULL OR last_error_code ~ '^[A-Z][A-Z0-9_]{0,63}$'",
            name="error_code",
        ),
        Index("ix_side_effects_tenant_task", "tenant_id", "task_id", "created_at", "id"),
        Index("ix_side_effects_tenant_event", "tenant_id", "event_id"),
        Index("ix_side_effects_tenant_receipt", "tenant_id", "receipt_id"),
        Index(
            "ix_side_effects_reconcile_due",
            "tenant_id",
            "next_reconcile_at",
            "id",
            postgresql_where=text(
                "effect_status IN ('UNKNOWN','RECONCILIATION_REQUIRED') "
                "AND next_reconcile_at IS NOT NULL"
            ),
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID]
    event_id: Mapped[UUID]
    receipt_id: Mapped[UUID]
    idempotency_key_id: Mapped[UUID]
    operation_id: Mapped[UUID]
    parent_id: Mapped[UUID | None]
    effect_type: Mapped[str] = mapped_column(Text)
    provider: Mapped[str] = mapped_column(Text)
    provider_account_ref: Mapped[str] = mapped_column(Text)
    connector_version: Mapped[str] = mapped_column(Text)
    provider_contract_version: Mapped[str] = mapped_column(Text)
    effect_status: Mapped[str] = mapped_column(Text, server_default=text("'PENDING'"))
    version: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    current_generation: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    external_reference: Mapped[str | None] = mapped_column(Text)
    external_status: Mapped[str | None] = mapped_column(Text)
    last_error_code: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_reconcile_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkerGatewayPrincipal(Base):
    """一个真实数据库登录只对应一个租户和一个运行实例。"""

    __tablename__ = "worker_gateway_principals"
    __table_args__ = (
        PrimaryKeyConstraint("login_name", name="pk_gateway_principals"),
        UniqueConstraint("gateway_id", name="uq_gateway_principals_gateway_id"),
        UniqueConstraint("tenant_id", "gateway_id", name="uq_gateway_principals_tenant_gateway"),
        _restrict("fk_gateway_principals_tenant", ("tenant_id",), "tenants", ("id",)),
        CheckConstraint("status IN ('ACTIVE','REVOKED')", name="status"),
        CheckConstraint("credential_version > 0", name="credential_version"),
        CheckConstraint(
            "created_at < expires_at AND ((status = 'REVOKED') = (revoked_at IS NOT NULL)) "
            "AND (revoked_at IS NULL OR revoked_at >= created_at)",
            name="lifecycle",
        ),
    )

    login_name: Mapped[str] = mapped_column(PostgresLoginName(), primary_key=True)
    tenant_id: Mapped[UUID]
    gateway_id: Mapped[UUID]
    status: Mapped[str] = mapped_column(Text)
    credential_version: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkerGatewayLease(Base):
    """租约用稳定 Ledger 主键定位，fence 仅在该 Ledger 内比较。"""

    __tablename__ = "worker_gateway_leases"
    __table_args__ = (
        PrimaryKeyConstraint("tenant_id", "ledger_id", name="pk_gateway_leases"),
        _restrict(
            "fk_gateway_leases_ledger",
            ("tenant_id", "ledger_id"),
            "worker_side_effects",
            ("tenant_id", "id"),
        ),
        _restrict(
            "fk_gateway_leases_principal",
            ("tenant_id", "gateway_id"),
            "worker_gateway_principals",
            ("tenant_id", "gateway_id"),
        ),
        CheckConstraint("gateway_fence >= 1", name="fence"),
        CheckConstraint(
            "acquired_at <= renewed_at AND renewed_at < lease_until "
            "AND (released_at IS NULL OR released_at >= renewed_at)",
            name="lifecycle",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    ledger_id: Mapped[UUID] = mapped_column(primary_key=True)
    gateway_id: Mapped[UUID]
    gateway_fence: Mapped[int] = mapped_column(BigInteger)
    acquired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    renewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkerSideEffectAttempt(Base):
    """保留许可及历史 fence 快照，不引用可变的当前 fence。"""

    __tablename__ = "worker_side_effect_attempts"
    __table_args__ = (
        PrimaryKeyConstraint(
            "tenant_id", "ledger_id", "generation", name="pk_side_effect_attempts"
        ),
        UniqueConstraint("tenant_id", "permit_id", name="uq_side_effect_attempts_permit"),
        _restrict(
            "fk_side_effect_attempts_lease",
            ("tenant_id", "ledger_id"),
            "worker_gateway_leases",
            ("tenant_id", "ledger_id"),
        ),
        _restrict(
            "fk_side_effect_attempts_principal",
            ("tenant_id", "gateway_id"),
            "worker_gateway_principals",
            ("tenant_id", "gateway_id"),
        ),
        UniqueConstraint(
            "tenant_id", "ledger_id", "generation", "permit_id", name="uq_attempt_full_permit"
        ),
        _restrict(
            "fk_attempt_ledger_task",
            ("tenant_id", "task_id", "ledger_id"),
            "worker_side_effects",
            ("tenant_id", "task_id", "id"),
        ),
        _restrict(
            "fk_attempt_permit_command",
            ("tenant_id", "task_id", "ledger_id", "command_permit_id"),
            "worker_permit_commands",
            ("tenant_id", "task_id", "ledger_id", "permit_id"),
        ),
        CheckConstraint(
            "(legacy_without_command AND command_permit_id IS NULL) "
            "OR (NOT legacy_without_command AND command_permit_id IS NOT NULL "
            "AND command_permit_id=permit_id)",
            name="command_binding",
        ),
        Index(
            "ux_side_effect_attempts_live",
            "tenant_id",
            "ledger_id",
            unique=True,
            postgresql_where=text("permit_state IN ('RESERVED', 'AUTHORIZED')"),
        ),
        CheckConstraint(
            "generation > 0 AND task_fence >= 0 AND gateway_fence >= 1", name="fence_generation"
        ),
        CheckConstraint(
            "(provider_key_ref IS NULL) = (provider_key_epoch IS NULL) "
            "AND (provider_key_epoch IS NULL OR provider_key_epoch >= 1)",
            name="provider_key",
        ),
        CheckConstraint(
            "reserved_at < lease_until "
            "AND (dispatch_authorized_at IS NULL OR "
            "(dispatch_authorized_at >= reserved_at AND dispatch_authorized_at < lease_until)) "
            "AND (closed_at IS NULL OR "
            "closed_at >= coalesce(dispatch_authorized_at,reserved_at)) "
            "AND ((permit_state = 'RESERVED' AND dispatch_authorized_at IS NULL "
            "AND closed_at IS NULL AND close_reason IS NULL) "
            "OR (permit_state = 'AUTHORIZED' AND dispatch_authorized_at IS NOT NULL "
            "AND closed_at IS NULL AND close_reason IS NULL) "
            "OR (permit_state = 'CLOSED' AND closed_at IS NOT NULL AND close_reason IS NOT NULL))",
            name="lifecycle",
        ),
        CheckConstraint(
            "close_reason IS NULL OR close_reason ~ '^[A-Z][A-Z0-9_]{0,63}$'", name="close_reason"
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    ledger_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID]
    command_permit_id: Mapped[UUID | None]
    legacy_without_command: Mapped[bool] = mapped_column(server_default=text("false"))
    generation: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    permit_id: Mapped[UUID]
    gateway_id: Mapped[UUID]
    task_fence: Mapped[int] = mapped_column(BigInteger)
    gateway_fence: Mapped[int] = mapped_column(BigInteger)
    permit_state: Mapped[str] = mapped_column(Text)
    reserved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    dispatch_authorized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    close_reason: Mapped[str | None] = mapped_column(Text)
    provider_request_id: Mapped[str] = mapped_column(Text)
    provider_key_ref: Mapped[str | None] = mapped_column(Text)
    provider_key_epoch: Mapped[int | None] = mapped_column(BigInteger)


class WorkerSideEffectEvent(Base):
    """事件序号与 Ledger 版本在后续受限事务内同步写入。"""

    __tablename__ = "worker_side_effect_events"
    __table_args__ = (
        PrimaryKeyConstraint("tenant_id", "ledger_id", "sequence", name="pk_side_effect_events"),
        _restrict(
            "fk_side_effect_events_ledger",
            ("tenant_id", "ledger_id"),
            "worker_side_effects",
            ("tenant_id", "id"),
        ),
        _restrict(
            "fk_side_effect_events_attempt",
            ("tenant_id", "ledger_id", "generation"),
            "worker_side_effect_attempts",
            ("tenant_id", "ledger_id", "generation"),
        ),
        Index(
            "ux_side_effect_events_observation",
            "tenant_id",
            "ledger_id",
            "observation_id",
            unique=True,
            postgresql_where=text("observation_id IS NOT NULL"),
        ),
        UniqueConstraint(
            "tenant_id",
            "ledger_id",
            "sequence",
            "generation",
            name="uq_side_effect_event_generation",
        ),
        CheckConstraint("sequence >= 1 AND (generation IS NULL OR generation >= 1)", name="order"),
        CheckConstraint(
            f"previous_status IN ({_STATES}) AND new_status IN ({_STATES})", name="status"
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    ledger_id: Mapped[UUID] = mapped_column(primary_key=True)
    sequence: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    generation: Mapped[int | None] = mapped_column(BigInteger)
    previous_status: Mapped[str | None] = mapped_column(Text)
    new_status: Mapped[str] = mapped_column(Text)
    event_type: Mapped[str] = mapped_column(Text)
    actor_id: Mapped[UUID | None]
    actor_role: Mapped[str] = mapped_column(Text)
    trace_id: Mapped[UUID | None]
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    evidence_kind: Mapped[str | None] = mapped_column(Text)
    evidence_ref: Mapped[str | None] = mapped_column(Text)
    reason_code: Mapped[str | None] = mapped_column(Text)
    observation_id: Mapped[str | None] = mapped_column(Text)

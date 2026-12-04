"""业务操作意图的持久身份与参数版本。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    PrimaryKeyConstraint,
    SmallInteger,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base


class WorkerOperationIntent(Base):
    """同一槽位修订保留原始指纹，登记前允许空 Registry 引用。"""

    __tablename__ = "worker_operation_intents"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "task_id",
            "origin_event_id",
            "operation_id",
            "registry_id",
            name="uq_operation_intents_event_registry_target",
        ),
        ForeignKeyConstraint(
            ("tenant_id", "task_id", "origin_event_id", "registry_id"),
            (
                "worker_idempotency_keys.tenant_id",
                "worker_idempotency_keys.owner_task_id",
                "worker_idempotency_keys.owner_event_id",
                "worker_idempotency_keys.id",
            ),
            name="fk_operation_intents_registry_event",
            ondelete="RESTRICT",
        ),
        PrimaryKeyConstraint("tenant_id", "operation_id", name="pk_operation_intents"),
        UniqueConstraint(
            "tenant_id",
            "task_id",
            "action_slot",
            "intent_revision",
            name="uq_operation_intents_slot_revision",
        ),
        UniqueConstraint(
            "tenant_id",
            "task_id",
            "operation_id",
            name="uq_operation_intents_tenant_task_operation",
        ),
        UniqueConstraint(
            "tenant_id",
            "task_id",
            "operation_id",
            "registry_id",
            name="uq_operation_intents_registry_target",
        ),
        Index(
            "ux_operation_intents_registry_bound",
            "tenant_id",
            "registry_id",
            unique=True,
            postgresql_where=text("registry_id IS NOT NULL"),
        ),
        ForeignKeyConstraint(
            ("tenant_id", "task_id"),
            ("agent_tasks.tenant_id", "agent_tasks.id"),
            name="fk_operation_intents_task",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ("tenant_id", "task_id", "origin_event_id"),
            ("outbox_events.tenant_id", "outbox_events.task_id", "outbox_events.id"),
            name="fk_operation_intents_origin",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ("tenant_id", "task_id", "registry_id"),
            (
                "worker_idempotency_keys.tenant_id",
                "worker_idempotency_keys.owner_task_id",
                "worker_idempotency_keys.id",
            ),
            name="fk_operation_intents_registry",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ("tenant_id", "task_id", "supersedes_operation_id"),
            (
                "worker_operation_intents.tenant_id",
                "worker_operation_intents.task_id",
                "worker_operation_intents.operation_id",
            ),
            name="fk_operation_intents_predecessor",
            ondelete="RESTRICT",
        ),
        CheckConstraint("octet_length(request_fingerprint) = 32", name="fingerprint_length"),
        CheckConstraint(
            "fingerprint_version > 0 AND fingerprint_key_version > 0 AND key_version > 0 "
            "AND parameter_snapshot_version > 0 AND intent_revision > 0",
            name="positive_versions",
        ),
        CheckConstraint("supersedes_operation_id <> operation_id", name="predecessor_distinct"),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    operation_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID]
    origin_event_id: Mapped[UUID]
    action_slot: Mapped[str] = mapped_column(Text)
    operation_type: Mapped[str] = mapped_column(Text)
    operation_scope: Mapped[str] = mapped_column(Text)
    key_version: Mapped[int] = mapped_column(SmallInteger)
    parameter_contract_version: Mapped[str] = mapped_column(Text)
    parameter_snapshot_ref: Mapped[str] = mapped_column(Text)
    authorization_ref: Mapped[str] = mapped_column(Text)
    request_fingerprint: Mapped[bytes] = mapped_column(LargeBinary)
    fingerprint_version: Mapped[int] = mapped_column(SmallInteger)
    fingerprint_key_version: Mapped[int] = mapped_column(SmallInteger)
    parameter_snapshot_version: Mapped[int] = mapped_column(BigInteger)
    intent_revision: Mapped[int] = mapped_column(BigInteger)
    registry_id: Mapped[UUID | None]
    supersedes_operation_id: Mapped[UUID | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

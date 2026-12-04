"""注册表 ORM 表结构。生命周期独立于 Receipt 和业务执行状态。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    LargeBinary,
    SmallInteger,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.harness.models import TenantRow
from app.infrastructure.database.base import Base


class WorkerIdempotencyKey(TenantRow, Base):
    """只保留摘要、版本与来源，不保存完整业务请求。"""

    __tablename__ = "worker_idempotency_keys"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "owner_task_id",
            "owner_event_id",
            "id",
            name="uq_worker_idem_tenant_owner_task_event_id",
        ),
        UniqueConstraint(
            "tenant_id", "owner_task_id", "id", name="uq_worker_idem_tenant_owner_task_id"
        ),
        ForeignKeyConstraint(
            ("tenant_id", "owner_task_id", "owner_event_id"),
            ("outbox_events.tenant_id", "outbox_events.task_id", "outbox_events.id"),
            name="fk_worker_idem_outbox_task",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id",
            "operation_type",
            "operation_scope",
            "key_digest",
            name="uq_worker_idempotency_keys_scope",
        ),
        ForeignKeyConstraint(
            ("tenant_id", "owner_task_id"), ("agent_tasks.tenant_id", "agent_tasks.id")
        ),
        ForeignKeyConstraint(
            ("tenant_id", "owner_event_id"), ("outbox_events.tenant_id", "outbox_events.id")
        ),
        CheckConstraint(
            "octet_length(key_digest) = 32 AND octet_length(request_fingerprint) = 32",
            name="digests",
        ),
        CheckConstraint(
            "expires_at > created_at AND (retired_at IS NULL OR retired_at >= created_at)",
            name="lifecycle",
        ),
        CheckConstraint(
            "key_version > 0 AND fingerprint_version > 0 AND fingerprint_key_version > 0",
            name="versions",
        ),
        CheckConstraint(
            "operation_type ~ '^[A-Z][A-Z0-9_]{0,63}$' AND "
            "operation_scope ~ '^[A-Z][A-Z0-9_]{0,63}$'",
            name="namespace",
        ),
    )

    operation_type: Mapped[str]
    operation_scope: Mapped[str]
    key_digest: Mapped[bytes] = mapped_column(LargeBinary)
    request_fingerprint: Mapped[bytes] = mapped_column(LargeBinary)
    key_version: Mapped[int] = mapped_column(SmallInteger)
    fingerprint_version: Mapped[int] = mapped_column(SmallInteger)
    fingerprint_key_version: Mapped[int] = mapped_column(SmallInteger)
    owner_task_id: Mapped[UUID]
    owner_event_id: Mapped[UUID | None]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

"""Worker 回执持久结构与状态契约。"""

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import Column, DateTime, ForeignKeyConstraint, Index, Table, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.harness.models import TenantRow
from app.infrastructure.database.base import Base


class ReceiptStatus(StrEnum):
    """Receipt 与 Task 生命周期分别管理。"""

    RECEIVED = "RECEIVED"
    PROCESSING = "PROCESSING"
    COMPLETED = "COMPLETED"
    TERMINAL_REJECTED = "TERMINAL_REJECTED"


class ReceiptRejection(StrEnum):
    """拒绝原因使用有限枚举，不保存异常或自由文本。"""

    EVENT_REVOKED = "EVENT_REVOKED"
    EXECUTION_NOT_PERMITTED = "EXECUTION_NOT_PERMITTED"


# 证据由可信 Runtime 持久化。仅注册 Metadata，Receipt 不提供证据写入接口。
worker_receipt_evidence = Table(
    "worker_receipt_evidence",
    Base.metadata,
    Column("tenant_id", Uuid, primary_key=True),
    Column("event_id", Uuid, primary_key=True),
    Column("evidence_id", Uuid, primary_key=True),
    ForeignKeyConstraint(
        ("tenant_id", "event_id"), ("outbox_events.tenant_id", "outbox_events.id")
    ),
)


class WorkerReceipt(TenantRow, Base):
    """一条事件只保留一份长期回执，记录各阶段时间。"""

    __tablename__ = "worker_receipts"
    __table_args__ = (
        UniqueConstraint("event_id"),
        UniqueConstraint(
            "tenant_id",
            "task_id",
            "event_id",
            "id",
            name="uq_worker_receipts_tenant_task_event_id",
        ),
        ForeignKeyConstraint(
            ("tenant_id", "task_id", "event_id"),
            ("outbox_events.tenant_id", "outbox_events.task_id", "outbox_events.id"),
            name="fk_worker_receipts_outbox_task",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ("tenant_id", "event_id"), ("outbox_events.tenant_id", "outbox_events.id")
        ),
        ForeignKeyConstraint(
            ("tenant_id", "event_id", "evidence_id"),
            (
                "worker_receipt_evidence.tenant_id",
                "worker_receipt_evidence.event_id",
                "worker_receipt_evidence.evidence_id",
            ),
            name="fk_worker_receipts_completion_evidence",
            match="SIMPLE",
            ondelete="RESTRICT",
        ),
        Index("ix_worker_receipts_tenant_task", "tenant_id", "task_id", "received_at"),
    )

    event_id: Mapped[UUID]
    task_id: Mapped[UUID]
    status: Mapped[str]
    worker_id: Mapped[UUID]
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    processing_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejection_code: Mapped[str | None]
    evidence_id: Mapped[UUID | None]

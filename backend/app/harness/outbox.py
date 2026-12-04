"""持久化任务首次派发意图。Relay 状态与任务生命周期独立。"""

from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    UniqueConstraint,
    func,
    insert,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.harness.models import AgentTask, TenantRow
from app.infrastructure.database.base import Base


class OutboxStatus(StrEnum):
    """派发记录的持久状态。3.3-A 仅登记 PENDING。"""

    PENDING = "PENDING"
    PUBLISHING = "PUBLISHING"
    PUBLISHED = "PUBLISHED"
    FAILED = "FAILED"


class OutboxEvent(TenantRow, Base):
    """一条租户内可去重的派发意图，载荷仅用于业务定位。"""

    __tablename__ = "outbox_events"
    __table_args__ = (
        ForeignKeyConstraint(("tenant_id", "task_id"), ("agent_tasks.tenant_id", "agent_tasks.id")),
        UniqueConstraint("tenant_id", "event_key"),
        UniqueConstraint("id"),
        UniqueConstraint("tenant_id", "task_id", "id", name="uq_outbox_events_tenant_task_id"),
        CheckConstraint("schema_version >= 1 AND publish_attempts >= 0", name="counters"),
        CheckConstraint(
            "aggregate_type <> 'TASK' OR (task_id IS NOT NULL AND task_id = aggregate_id)",
            name="task_binding",
        ),
        CheckConstraint(
            "kind <> 'task.created' OR "
            "(aggregate_type = 'TASK' AND event_key = 'task.created:' || aggregate_id::text)",
            name="initial_event_key",
        ),
        CheckConstraint(
            "payload = jsonb_build_object('event_id', id, 'event_type', kind, "
            "'aggregate_type', aggregate_type, 'aggregate_id', aggregate_id, "
            "'schema_version', schema_version)",
            name="payload_locator_only",
        ),
        CheckConstraint(
            "last_error_code IS NULL OR last_error_code ~ '^[A-Z][A-Z0-9_]{0,63}$'",
            name="safe_error",
        ),
        CheckConstraint(
            "(status IN ('PENDING','FAILED') AND published_at IS NULL AND "
            "claimed_by IS NULL AND claim_until IS NULL AND claim_token IS NULL) OR "
            "(status = 'PUBLISHING' AND published_at IS NULL AND "
            "claimed_by IS NOT NULL AND claim_until IS NOT NULL AND claim_token IS NOT NULL) OR "
            "(status = 'PUBLISHED' AND published_at IS NOT NULL AND "
            "claimed_by IS NULL AND claim_until IS NULL AND claim_token IS NULL)",
            name="delivery_state",
        ),
        Index(
            "ix_outbox_pending_due",
            "tenant_id",
            "available_at",
            "id",
            postgresql_where=text("status = 'PENDING'"),
        ),
        Index(
            "ix_outbox_claim_expiry",
            "tenant_id",
            "claim_until",
            "id",
            postgresql_where=text("status = 'PUBLISHING'"),
        ),
        Index("ix_outbox_tenant_task", "tenant_id", "task_id"),
        Index(
            "ix_outbox_published_at",
            "tenant_id",
            "published_at",
            postgresql_where=text("status = 'PUBLISHED'"),
        ),
    )

    aggregate_type: Mapped[str]
    aggregate_id: Mapped[UUID]
    task_id: Mapped[UUID | None]
    event_key: Mapped[str]
    kind: Mapped[str]
    schema_version: Mapped[int]
    payload: Mapped[dict[str, str | int]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(server_default=text("'PENDING'"))
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    publish_attempts: Mapped[int] = mapped_column(server_default=text("0"))
    last_error_code: Mapped[str | None]
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    claimed_by: Mapped[str | None]
    claim_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    claim_token: Mapped[UUID | None]


class OutboxRepository:
    """沿用 Task Manager 的 Session 和事务，只写数据库。"""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add_task_created(self, task: AgentTask) -> None:
        """写入与任务稳定绑定的首次意图，失败由外层事务一起回滚。"""
        event_id = uuid4()
        kind = "task.created"
        await self.session.execute(
            insert(OutboxEvent).values(
                tenant_id=task.tenant_id,
                id=event_id,
                aggregate_type="TASK",
                aggregate_id=task.id,
                task_id=task.id,
                event_key=f"{kind}:{task.id}",
                kind=kind,
                schema_version=1,
                payload={
                    "event_id": str(event_id),
                    "event_type": kind,
                    "aggregate_type": "TASK",
                    "aggregate_id": str(task.id),
                    "schema_version": 1,
                },
            )
        )
        # 网络消息无法随数据库回滚撤回。这里仅执行 INSERT，事务由 Task Manager 提交。

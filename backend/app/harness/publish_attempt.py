"""发布预约的持久化模型，派发写入仅通过受限数据库函数。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base


class OutboxPublishAttempt(Base):
    """每个事件、每个领取代次最多保留一次发布预约。"""

    __tablename__ = "outbox_publish_attempts"
    __table_args__ = (
        ForeignKeyConstraint(
            ("tenant_id", "event_id"),
            ("outbox_events.tenant_id", "outbox_events.id"),
            name="fk_outbox_publish_attempts_event",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id", "event_id", "claim_token", name="uq_outbox_publish_attempts_claim"
        ),
        UniqueConstraint(
            "tenant_id", "event_id", "attempt_no", name="uq_outbox_publish_attempts_number"
        ),
        CheckConstraint(
            "budget_cycle >= 0 AND attempt_no >= 1 AND confirm_retry_count >= 0", name="count"
        ),
        CheckConstraint(
            "error_code IS NULL OR error_code ~ '^[A-Z][A-Z0-9_]{0,63}$'", name="safe_error"
        ),
        CheckConstraint(
            "(publish_started_at IS NULL OR publish_started_at >= reserved_at)"
            " AND (finalized_at IS NULL"
            " OR finalized_at >= COALESCE(publish_started_at, reserved_at))",
            name="time",
        ),
        CheckConstraint(
            """(
    (status = 'RESERVED' AND budget_state = 'HELD'
        AND publish_started_at IS NULL AND finalized_at IS NULL
        AND publish_result IS NULL AND error_code IS NULL AND confirm_retry_count = 0)
    OR (status = 'STARTED' AND budget_state = 'HELD'
        AND publish_started_at IS NOT NULL AND finalized_at IS NULL
        AND publish_result IS NULL AND error_code IS NULL)
    OR (status = 'FINALIZED' AND finalized_at IS NOT NULL AND (
        (publish_result = 'NOT_ATTEMPTED' AND budget_state = 'RELEASED'
            AND error_code IS NOT NULL)
        OR (publish_started_at IS NOT NULL AND (
            (publish_result = 'PUBLISHED' AND budget_state = 'SPENT' AND error_code IS NULL)
            OR (publish_result = 'PUBLISH_UNKNOWN' AND budget_state = 'SPENT'
                AND error_code IS NOT NULL)
            OR (publish_result = 'FAILED_CONFIRMED' AND error_code IS NOT NULL AND (
                budget_state = 'SPENT'
                OR (budget_state = 'RELEASED' AND error_code = 'BROKER_AUTH_FAILED')
            ))
        ))
    ))
) IS TRUE""",
            name="shape",
        ),
        Index(
            "uq_outbox_publish_attempts_active",
            "tenant_id",
            "event_id",
            unique=True,
            postgresql_where=text("status IN ('RESERVED', 'STARTED')"),
        ),
        Index(
            "ix_outbox_publish_attempts_budget",
            "tenant_id",
            "event_id",
            "budget_cycle",
            postgresql_where=text("budget_state IN ('HELD', 'SPENT')"),
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    attempt_id: Mapped[UUID] = mapped_column(primary_key=True)
    event_id: Mapped[UUID]
    claim_token: Mapped[UUID]
    budget_cycle: Mapped[int]
    attempt_no: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(Text)
    budget_state: Mapped[str] = mapped_column(Text)
    reserved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()")
    )
    publish_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    publish_result: Mapped[str | None] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(Text)
    confirm_retry_count: Mapped[int] = mapped_column(server_default=text("0"))

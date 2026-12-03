"""3.2 任务内核及其必要租户引用的 PostgreSQL 映射。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base

TASK_STATES = (
    "PENDING",
    "RUNNING",
    "VALIDATING",
    "WAITING_USER",
    "WAITING_TOOL",
    "WAITING_APPROVAL",
    "PAUSED",
    "CANCELLING",
    "COMPLETED",
    "REJECTED",
    "FAILED",
    "CANCELLED",
)
_STATE_VALUES = ", ".join(f"'{state}'" for state in TASK_STATES)


class Created:
    """数据库负责生成持久化时间。"""

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Mutable(Created):
    """可变数据维护更新时间。"""

    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TenantRow(Created):
    """租户行的主键及租户归属。"""

    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    id: Mapped[UUID] = mapped_column(primary_key=True)


class Tenant(Mutable, Base):
    """任务引用的平台租户，由受信身份管理流程预置。"""

    __tablename__ = "tenants"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    name: Mapped[str]
    status: Mapped[str]


class User(TenantRow, Mutable, Base):
    """用于同租户主体外键的账号引用。"""

    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("tenant_id", "subject"),)
    subject: Mapped[str]
    status: Mapped[str]


class Agent(TenantRow, Mutable, Base):
    """任务引用的租户 Agent 发布版本。"""

    __tablename__ = "agents"
    __table_args__ = (
        UniqueConstraint("tenant_id", "code", "version"),
        Index("ix_agents_tenant_status_code", "tenant_id", "status", "code"),
    )
    code: Mapped[str]
    version: Mapped[int]
    graph_ref: Mapped[str]
    status: Mapped[str]


class AgentSession(TenantRow, Mutable, Base):
    """任务所属会话与所有者。"""

    __tablename__ = "agent_sessions"
    __table_args__ = (
        ForeignKeyConstraint(("tenant_id", "user_id"), ("users.tenant_id", "users.id")),
        Index("ix_agent_sessions_tenant_user_created", "tenant_id", "user_id", "created_at"),
        Index("ix_agent_sessions_tenant_expires", "tenant_id", "expires_at"),
    )
    user_id: Mapped[UUID]
    status: Mapped[str]
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AgentTask(TenantRow, Mutable, Base):
    """任务状态及用于事件顺序和 CAS 的持久版本。"""

    __tablename__ = "agent_tasks"
    __table_args__ = (
        ForeignKeyConstraint(
            ("tenant_id", "session_id"), ("agent_sessions.tenant_id", "agent_sessions.id")
        ),
        ForeignKeyConstraint(("tenant_id", "agent_id"), ("agents.tenant_id", "agents.id")),
        ForeignKeyConstraint(("tenant_id", "actor_id"), ("users.tenant_id", "users.id")),
        ForeignKeyConstraint(
            ("tenant_id", "previous_task_id"), ("agent_tasks.tenant_id", "agent_tasks.id")
        ),
        UniqueConstraint("tenant_id", "thread_id"),
        CheckConstraint(f"status IN ({_STATE_VALUES})", name="task_status"),
        CheckConstraint("version >= 1", name="task_version"),
        Index("ix_agent_tasks_tenant_status_deadline", "tenant_id", "status", "deadline"),
        Index("ix_agent_tasks_tenant_status_lease", "tenant_id", "status", "lease_until"),
        Index("ix_agent_tasks_tenant_session_created", "tenant_id", "session_id", "created_at"),
        Index("ix_agent_tasks_tenant_actor_id", "tenant_id", "actor_id", "id"),
        Index("ix_agent_tasks_tenant_agent", "tenant_id", "agent_id"),
        Index("ix_agent_tasks_tenant_previous", "tenant_id", "previous_task_id"),
    )
    session_id: Mapped[UUID]
    agent_id: Mapped[UUID]
    actor_id: Mapped[UUID]
    previous_task_id: Mapped[UUID | None]
    thread_id: Mapped[str]
    status: Mapped[str]
    version: Mapped[int]
    deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    input_ref: Mapped[str]
    result_ref: Mapped[str | None]
    version_snapshot: Mapped[dict] = mapped_column(JSONB)
    counters: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    cancel_requested: Mapped[bool] = mapped_column(server_default=text("false"))
    fence: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AgentTaskEvent(TenantRow, Base):
    """追加事件也保存命令回执，避免跨事务去重。"""

    __tablename__ = "agent_task_events"
    __table_args__ = (
        ForeignKeyConstraint(("tenant_id", "task_id"), ("agent_tasks.tenant_id", "agent_tasks.id")),
        ForeignKeyConstraint(("tenant_id", "actor_id"), ("users.tenant_id", "users.id")),
        UniqueConstraint("tenant_id", "task_id", "event_sequence"),
        UniqueConstraint("tenant_id", "actor_id", "command_id"),
        CheckConstraint("command_id IS NULL OR actor_id IS NOT NULL", name="command_actor"),
        CheckConstraint("event_sequence >= 1", name="event_sequence"),
        CheckConstraint(f"current_status IN ({_STATE_VALUES})", name="current_status"),
    )
    task_id: Mapped[UUID]
    event_sequence: Mapped[int] = mapped_column(BigInteger)
    actor_id: Mapped[UUID | None]
    command_id: Mapped[UUID | None]
    request_hash: Mapped[str | None]
    event_type: Mapped[str]
    previous_status: Mapped[str | None]
    current_status: Mapped[str]
    event_payload: Mapped[dict] = mapped_column(JSONB)

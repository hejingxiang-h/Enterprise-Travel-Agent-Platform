"""审批权威入口映射，历史审批和撤销只追加。"""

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


class ExecutionApproverScope(Base):
    """控制面绑定审批 LOGIN 与独立业务执行人。"""

    __tablename__ = "execution_approver_scopes"
    __table_args__ = (
        ForeignKeyConstraint(
            ("tenant_id", "task_id"),
            ("agent_tasks.tenant_id", "agent_tasks.id"),
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ("tenant_id", "approver_id"), ("users.tenant_id", "users.id"), ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(
            ("tenant_id", "executor_id"), ("users.tenant_id", "users.id"), ondelete="RESTRICT"
        ),
        CheckConstraint(
            "approver_id<>executor_id AND isfinite(expires_at)", name="identity_window"
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID] = mapped_column(primary_key=True)
    login_name: Mapped[str] = mapped_column(PostgresLoginName(), primary_key=True)
    approver_id: Mapped[UUID]
    executor_id: Mapped[UUID]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


_ARTIFACT = ("tenant_id", "task_id", "ledger_id", "snapshot_id", "artifact_id")
_ROLE = ("tenant_id", "task_id", "fact_kind", "subject_id", "fact_version")


class ExecutionApproval(Base):
    """将审批动作绑定到请求方、业务执行方、原始产物与角色版本。"""

    __tablename__ = "execution_approvals"
    __table_args__ = (
        UniqueConstraint(*_ARTIFACT, "approval_id"),
        ForeignKeyConstraint(
            _ARTIFACT,
            tuple(f"compiled_provider_requests.{c}" for c in _ARTIFACT),
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ("tenant_id", "task_id", "role_kind", "approver_id", "role_version"),
            tuple(f"execution_authority_facts.{c}" for c in _ROLE),
            ondelete="RESTRICT",
        ),
        CheckConstraint("role_kind='ROLE'", name="role_kind"),
        CheckConstraint("policy_kind='POLICY'", name="policy_kind"),
        ForeignKeyConstraint(
            ("tenant_id", "task_id", "policy_kind", "ledger_id", "policy_version"),
            tuple(f"execution_authority_facts.{c}" for c in _ROLE),
            ondelete="RESTRICT",
        ),
        CheckConstraint("octet_length(request_digest)=32", name="request_digest"),
        CheckConstraint("octet_length(business_fingerprint)=32", name="business_fingerprint"),
        CheckConstraint("expires_at>approved_at", name="window"),
        CheckConstraint(
            "approver_id<>requester_id AND approver_id<>executor_id AND requester_id<>executor_id",
            name="identity_separation",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    approval_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID]
    ledger_id: Mapped[UUID]
    snapshot_id: Mapped[UUID]
    artifact_id: Mapped[UUID]
    requester_id: Mapped[UUID]
    approver_id: Mapped[UUID]
    executor_id: Mapped[UUID]
    role_kind: Mapped[str] = mapped_column(Text, server_default=text("'ROLE'"))
    role_version: Mapped[int] = mapped_column(BigInteger)
    policy_kind: Mapped[str] = mapped_column(Text, server_default=text("'POLICY'"))
    policy_version: Mapped[int] = mapped_column(BigInteger)
    request_digest: Mapped[bytes] = mapped_column(LargeBinary)
    business_fingerprint: Mapped[bytes] = mapped_column(LargeBinary)
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ExecutionApprovalRevocation(Base):
    """撤销与原审批记录独立保存。"""

    __tablename__ = "execution_approval_revocations"
    __table_args__ = (
        ForeignKeyConstraint(
            ("tenant_id", "approval_id"),
            ("execution_approvals.tenant_id", "execution_approvals.approval_id"),
            ondelete="RESTRICT",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    approval_id: Mapped[UUID] = mapped_column(primary_key=True)
    revoked_by: Mapped[UUID]
    revoked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

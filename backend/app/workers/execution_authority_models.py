"""权威事实及当前版本锚点映射。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    LargeBinary,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base
from app.workers.side_effect_models import PostgresLoginName


class ExecutionAuthorityScope(Base):
    """独立数据库登录的 Task 范围。"""

    __tablename__ = "execution_authority_scopes"
    __table_args__ = (
        ForeignKeyConstraint(
            ("tenant_id", "task_id"),
            ("agent_tasks.tenant_id", "agent_tasks.id"),
            ondelete="RESTRICT",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID] = mapped_column(primary_key=True)
    login_name: Mapped[str] = mapped_column(PostgresLoginName(), primary_key=True)
    principal_id: Mapped[UUID]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ExecutionAuthorityFact(Base):
    """静态版本记录。运行身份没有 INSERT、UPDATE 或 DELETE 权限。"""

    __tablename__ = "execution_authority_facts"
    __table_args__ = (
        ForeignKeyConstraint(
            ("tenant_id", "task_id"),
            ("agent_tasks.tenant_id", "agent_tasks.id"),
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "fact_kind IN ('IDENTITY','ROLE','BUDGET','QUOTE','APPROVAL','POLICY')", name="kind"
        ),
        CheckConstraint("fact_version>0", name="version"),
        CheckConstraint(
            "isfinite(not_before) AND isfinite(expires_at) AND not_before<expires_at", name="window"
        ),
        CheckConstraint(
            "jsonb_typeof(body)='object' AND content_digest="
            "pg_catalog.sha256(pg_catalog.convert_to(body::text,'UTF8'))",
            name="content",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID] = mapped_column(primary_key=True)
    fact_kind: Mapped[str] = mapped_column(Text, primary_key=True)
    subject_id: Mapped[UUID] = mapped_column(primary_key=True)
    fact_version: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    source_id: Mapped[UUID]
    not_before: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    body: Mapped[dict[str, object]] = mapped_column(JSONB)
    content_digest: Mapped[bytes] = mapped_column(LargeBinary)


class ExecutionAuthorityCurrent(Base):
    """当前版本和撤销共用一条锁锚记录。"""

    __tablename__ = "execution_authority_current"
    __table_args__ = (
        ForeignKeyConstraint(
            ("tenant_id", "task_id", "fact_kind", "subject_id", "fact_version"),
            tuple(
                f"execution_authority_facts.{field}"
                for field in ("tenant_id", "task_id", "fact_kind", "subject_id", "fact_version")
            ),
            ondelete="RESTRICT",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID] = mapped_column(primary_key=True)
    fact_kind: Mapped[str] = mapped_column(Text, primary_key=True)
    subject_id: Mapped[UUID] = mapped_column(primary_key=True)
    fact_version: Mapped[int] = mapped_column(BigInteger)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ExecutionAuthorityPublishScope(Base):
    """控制面预置的 LOGIN、Task、类别与主体组合。"""

    __tablename__ = "execution_authority_publish_scopes"
    __table_args__ = (
        ForeignKeyConstraint(
            ("tenant_id", "task_id"),
            ("agent_tasks.tenant_id", "agent_tasks.id"),
            ondelete="RESTRICT",
            name="fk_authority_publish_scope_task",
        ),
        CheckConstraint("fact_kind IN ('IDENTITY','ROLE','BUDGET','QUOTE','POLICY')", name="kind"),
        CheckConstraint("isfinite(expires_at)", name="expiry"),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID] = mapped_column(primary_key=True)
    fact_kind: Mapped[str] = mapped_column(Text, primary_key=True)
    subject_id: Mapped[UUID] = mapped_column(primary_key=True)
    login_name: Mapped[str] = mapped_column(PostgresLoginName(), primary_key=True)
    source_id: Mapped[UUID]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ExecutionAuthorityRevocation(Base):
    """新版本发布后仍持久保留的撤销证据。"""

    __tablename__ = "execution_authority_revocations"
    __table_args__ = (
        ForeignKeyConstraint(
            ("tenant_id", "task_id", "fact_kind", "subject_id", "fact_version"),
            tuple(
                f"execution_authority_facts.{field}"
                for field in ("tenant_id", "task_id", "fact_kind", "subject_id", "fact_version")
            ),
            ondelete="RESTRICT",
            name="fk_authority_revocation_fact",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID] = mapped_column(primary_key=True)
    fact_kind: Mapped[str] = mapped_column(Text, primary_key=True)
    subject_id: Mapped[UUID] = mapped_column(primary_key=True)
    fact_version: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    revoked_by: Mapped[UUID]
    revoked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

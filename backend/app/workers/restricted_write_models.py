"""受限写入授权目录映射，部署角色和 RLS 由前向迁移管理。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base
from app.workers.side_effect_models import PostgresLoginName


class PrincipalColumns:
    """每个不可复用的数据库登录绑定一个租户和一个凭据代。"""

    login_name: Mapped[str] = mapped_column(PostgresLoginName(), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id", ondelete="RESTRICT"))
    credential_version: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


_PRINCIPAL_LIFECYCLE = (
    "status IN ('ACTIVE','REVOKED') AND credential_version > 0 AND created_at < expires_at "
    "AND ((status='REVOKED') = (revoked_at IS NOT NULL)) "
    "AND (revoked_at IS NULL OR revoked_at >= created_at)"
)


class WorkerRecoveryPrincipal(PrincipalColumns, Base):
    """受控部署方配置的 Recovery 登录绑定。"""

    __tablename__ = "worker_recovery_principals"
    __table_args__ = (
        UniqueConstraint("recovery_id", name="uq_recovery_principals_identity"),
        UniqueConstraint("tenant_id", "recovery_id", name="uq_recovery_principals_tenant_identity"),
        CheckConstraint(_PRINCIPAL_LIFECYCLE, name="lifecycle"),
    )

    recovery_id: Mapped[UUID]


class WorkerEvidenceVerifierPrincipal(PrincipalColumns, Base):
    """证据验证登录绑定，基础迁移不开放证据写入。"""

    __tablename__ = "worker_evidence_verifier_principals"
    __table_args__ = (
        UniqueConstraint("verifier_id", name="uq_verifier_principals_identity"),
        UniqueConstraint("tenant_id", "verifier_id", name="uq_verifier_principals_tenant_identity"),
        CheckConstraint(_PRINCIPAL_LIFECYCLE, name="lifecycle"),
    )

    verifier_id: Mapped[UUID]


class WorkerRecoveryAuthorizationScope(Base):
    """部署侧预置签发/撤销者的真实登录和 Task 授权。"""

    __tablename__ = "worker_recovery_authorization_scopes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["agent_tasks.tenant_id", "agent_tasks.id"],
            name="fk_recovery_management_task",
            ondelete="RESTRICT",
        ),
        CheckConstraint("can_issue OR can_revoke", name="allowed_action"),
    )

    login_name: Mapped[str] = mapped_column(PostgresLoginName(), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID] = mapped_column(primary_key=True)
    actor_id: Mapped[UUID]
    can_issue: Mapped[bool] = mapped_column(Boolean)
    can_revoke: Mapped[bool] = mapped_column(Boolean)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AuthorizationManagementScope(Base):
    """部署侧登记的管理 LOGIN 在单个租户内的权限。"""

    __tablename__ = "worker_authorization_management_scopes"
    __table_args__ = (
        CheckConstraint("capability IN ('PRINCIPAL','VERIFIER_GRANT','TRUST')", name="capability"),
    )

    tenant_id: Mapped[UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), primary_key=True
    )
    login_name: Mapped[str] = mapped_column(PostgresLoginName(), primary_key=True)
    capability: Mapped[str] = mapped_column(Text, primary_key=True)
    actor_id: Mapped[UUID]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class VerifierManagementTask(Base):
    """Verifier 管理者的具体任务范围，独立于租户管理范围。"""

    __tablename__ = "worker_verifier_management_tasks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["agent_tasks.tenant_id", "agent_tasks.id"],
            name="fk_verifier_management_task",
            ondelete="RESTRICT",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    login_name: Mapped[str] = mapped_column(PostgresLoginName(), primary_key=True)
    task_id: Mapped[UUID] = mapped_column(primary_key=True)


class GrantColumns:
    """保留授权版本和不可重新激活的终态。"""

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID] = mapped_column(primary_key=True)
    grant_version: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    status: Mapped[str] = mapped_column(Text)
    issued_by: Mapped[UUID]
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    not_before: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_by: Mapped[UUID | None]
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


_GRANT_LIFECYCLE = (
    "grant_version > 0 AND status IN ('ACTIVE','REVOKED','SUPERSEDED') "
    "AND issued_at <= not_before AND not_before < expires_at "
    "AND ((status='REVOKED' AND revoked_at IS NOT NULL AND revoked_by IS NOT NULL "
    "AND revoked_at >= issued_at) OR "
    "(status<>'REVOKED' AND revoked_at IS NULL AND revoked_by IS NULL))"
)


class WorkerRecoveryTaskGrant(GrantColumns, Base):
    """Recovery 授权记录，不提供 Recovery 收尾能力。"""

    __tablename__ = "worker_recovery_task_grants"
    __table_args__ = (
        PrimaryKeyConstraint("tenant_id", "recovery_id", "task_id", "grant_version"),
        ForeignKeyConstraint(
            ["tenant_id", "recovery_id"],
            ["worker_recovery_principals.tenant_id", "worker_recovery_principals.recovery_id"],
            name="fk_recovery_grant_principal",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["agent_tasks.tenant_id", "agent_tasks.id"],
            name="fk_recovery_grant_task",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "authorization_id", name="uq_recovery_authorization"),
        Index(
            "ux_recovery_grant_active",
            "tenant_id",
            "recovery_id",
            "task_id",
            unique=True,
            postgresql_where=text("status='ACTIVE'"),
        ),
        CheckConstraint(_GRANT_LIFECYCLE, name="lifecycle"),
        CheckConstraint(
            "cardinality(purposes)>0 AND array_position(purposes,NULL) IS NULL AND "
            "purposes <@ ARRAY['ANALYZE','CLOSE_EXPIRED','UNKNOWN_HANDOFF','RECONCILE']::text[]",
            name="purposes",
        ),
    )

    recovery_id: Mapped[UUID] = mapped_column(primary_key=True)
    authorization_id: Mapped[UUID]
    purposes: Mapped[list[str]] = mapped_column(ARRAY(Text))


class ProviderTrustAccount(Base):
    """同租户 Provider 账号引用；不保存供应商凭据。"""

    __tablename__ = "worker_provider_trust_accounts"
    __table_args__ = (
        CheckConstraint("length(provider)>0 AND length(provider_account_ref)>0", name="identity"),
    )

    tenant_id: Mapped[UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), primary_key=True
    )
    provider: Mapped[str] = mapped_column(Text, primary_key=True)
    provider_account_ref: Mapped[str] = mapped_column(Text, primary_key=True)


class ProviderTrustKey(Base):
    """不可复用的签名公钥版本与不可信时间下界。"""

    __tablename__ = "worker_provider_trust_keys"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "provider", "provider_account_ref"],
            [
                "worker_provider_trust_accounts.tenant_id",
                "worker_provider_trust_accounts.provider",
                "worker_provider_trust_accounts.provider_account_ref",
            ],
            name="fk_provider_trust_key_account",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "verifier_id"],
            [
                "worker_evidence_verifier_principals.tenant_id",
                "worker_evidence_verifier_principals.verifier_id",
            ],
            name="fk_provider_trust_key_verifier",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "algorithm='Ed25519' AND signature_version=1 AND octet_length(public_key)=32 "
            "AND not_before < expires_at "
            "AND (untrusted_from IS NULL OR (revoked_at IS NOT NULL "
            "AND untrusted_from<=revoked_at))",
            name="lifecycle",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    signing_key_id: Mapped[str] = mapped_column(Text, primary_key=True)
    provider: Mapped[str] = mapped_column(Text)
    provider_account_ref: Mapped[str] = mapped_column(Text)
    verifier_id: Mapped[UUID]
    algorithm: Mapped[str] = mapped_column(Text)
    signature_version: Mapped[int] = mapped_column(BigInteger)
    public_key: Mapped[bytes] = mapped_column(LargeBinary)
    not_before: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    untrusted_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkerEvidenceVerifierTaskGrant(GrantColumns, Base):
    """预留完整授权父键；本阶段不开放 Verifier 签发和证据登记。"""

    __tablename__ = "worker_evidence_verifier_task_grants"
    __table_args__ = (
        PrimaryKeyConstraint("tenant_id", "verifier_id", "task_id", "grant_version"),
        ForeignKeyConstraint(
            ["tenant_id", "verifier_id"],
            [
                "worker_evidence_verifier_principals.tenant_id",
                "worker_evidence_verifier_principals.verifier_id",
            ],
            name="fk_verifier_grant_principal",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "task_id", "ledger_id", "provider", "provider_account_ref"],
            [
                "worker_side_effects.tenant_id",
                "worker_side_effects.task_id",
                "worker_side_effects.id",
                "worker_side_effects.provider",
                "worker_side_effects.provider_account_ref",
            ],
            name="fk_verifier_grant_ledger_account",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["agent_tasks.tenant_id", "agent_tasks.id"],
            name="fk_verifier_grant_task",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "ledger_id", "generation"],
            [
                "worker_side_effect_attempts.tenant_id",
                "worker_side_effect_attempts.ledger_id",
                "worker_side_effect_attempts.generation",
            ],
            name="fk_verifier_grant_attempt",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "provider", "provider_account_ref"],
            [
                "worker_provider_trust_accounts.tenant_id",
                "worker_provider_trust_accounts.provider",
                "worker_provider_trust_accounts.provider_account_ref",
            ],
            name="fk_verifier_grant_trust_account",
            ondelete="RESTRICT",
        ),
        Index(
            "ux_verifier_grant_active",
            "tenant_id",
            "verifier_id",
            "task_id",
            unique=True,
            postgresql_where=text("status='ACTIVE'"),
        ),
        UniqueConstraint("tenant_id", "authorization_id", name="uq_verifier_authorization"),
        CheckConstraint(_GRANT_LIFECYCLE, name="lifecycle"),
        CheckConstraint(
            "purpose IN ('VERIFY_SIGNED_PROVIDER_FACT','VERIFY_AUTHENTICATED_PROVIDER_QUERY')",
            name="purpose",
        ),
    )

    verifier_id: Mapped[UUID] = mapped_column(primary_key=True)
    ledger_id: Mapped[UUID]
    generation: Mapped[int] = mapped_column(BigInteger)
    provider: Mapped[str] = mapped_column(Text)
    provider_account_ref: Mapped[str] = mapped_column(Text)
    purpose: Mapped[str] = mapped_column(Text)
    authorization_id: Mapped[UUID | None]

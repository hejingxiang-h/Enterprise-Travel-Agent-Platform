"""内部执行签名公钥、身份代次及历史失信记录。"""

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

_KEY = ("tenant_id", "task_id", "key_id", "key_version")
_ISSUER = ("tenant_id", "task_id", "principal_id", "credential_epoch", "purpose")


class ExecutionProofPrincipal(Base):
    """稳定工作负载主体与独立数据库登录代次。"""

    __tablename__ = "execution_proof_principals"
    __table_args__ = (
        UniqueConstraint(*_ISSUER[:-1]),
        UniqueConstraint(*_ISSUER),
        ForeignKeyConstraint(
            ("tenant_id", "task_id"),
            ("agent_tasks.tenant_id", "agent_tasks.id"),
            ondelete="RESTRICT",
        ),
        CheckConstraint("credential_epoch>0", name="epoch"),
        CheckConstraint("purpose IN ('ISSUER','VERIFIER','KEY_ADMIN')", name="purpose"),
        CheckConstraint("isfinite(expires_at)", name="expires"),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID] = mapped_column(primary_key=True)
    login_name: Mapped[str] = mapped_column(PostgresLoginName(), primary_key=True)
    principal_id: Mapped[UUID]
    credential_epoch: Mapped[int] = mapped_column(BigInteger)
    purpose: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ExecutionProofKey(Base):
    """仅保存固定版本的 Ed25519 公钥。"""

    __tablename__ = "execution_proof_keys"
    __table_args__ = (
        ForeignKeyConstraint(
            ("tenant_id", "task_id", "issuer_id", "issuer_credential_epoch", "issuer_purpose"),
            tuple(f"execution_proof_principals.{column}" for column in _ISSUER),
            ondelete="RESTRICT",
        ),
        CheckConstraint("key_version>0", name="version"),
        CheckConstraint("issuer_purpose='ISSUER'", name="issuer"),
        CheckConstraint("octet_length(public_key)=32", name="ed25519_length"),
        CheckConstraint("key_id ~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$'", name="key_id"),
        CheckConstraint(
            "isfinite(not_before) AND isfinite(expires_at) AND not_before<expires_at", name="window"
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID] = mapped_column(primary_key=True)
    key_id: Mapped[str] = mapped_column(Text, primary_key=True)
    key_version: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    issuer_id: Mapped[UUID]
    issuer_credential_epoch: Mapped[int] = mapped_column(BigInteger)
    issuer_purpose: Mapped[str] = mapped_column(Text, server_default=text("'ISSUER'"))
    public_key: Mapped[bytes] = mapped_column(LargeBinary)
    not_before: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ExecutionProofKeyRevocation(Base):
    """撤销和最早失信时间独立于原公钥保存。"""

    __tablename__ = "execution_proof_key_revocations"
    __table_args__ = (
        ForeignKeyConstraint(
            _KEY, tuple(f"execution_proof_keys.{column}" for column in _KEY), ondelete="RESTRICT"
        ),
        CheckConstraint("isfinite(untrusted_from) AND untrusted_from<=revoked_at", name="window"),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID] = mapped_column(primary_key=True)
    key_id: Mapped[str] = mapped_column(Text, primary_key=True)
    key_version: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    revoked_by: Mapped[UUID]
    revoked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    untrusted_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))

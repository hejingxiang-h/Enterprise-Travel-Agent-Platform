"""只映射快照及编译产物；变更经受限函数。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    LargeBinary,
    SmallInteger,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base
from app.workers.side_effect_models import PostgresLoginName


class RequestProducerScope(Base):
    """真实登录绑定一个租户、Task 和一个能力。"""

    __tablename__ = "worker_request_producer_scopes"
    __table_args__ = (
        CheckConstraint("capability IN ('SNAPSHOT','COMPILE')", name="capability"),
        ForeignKeyConstraint(
            ("tenant_id", "task_id"),
            ("agent_tasks.tenant_id", "agent_tasks.id"),
            ondelete="RESTRICT",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    login_name: Mapped[str] = mapped_column(PostgresLoginName(), primary_key=True)
    task_id: Mapped[UUID] = mapped_column(primary_key=True)
    capability: Mapped[str] = mapped_column(Text, primary_key=True)
    producer_id: Mapped[UUID]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkerConnectorBinding(Base):
    """随固定账号和连接器版本登记的目录项。"""

    __tablename__ = "worker_connector_bindings"
    __table_args__ = (
        CheckConstraint("octet_length(build_digest)=32", name="build_digest"),
        ForeignKeyConstraint(
            ("tenant_id", "provider", "provider_account_ref"),
            (
                "worker_provider_trust_accounts.tenant_id",
                "worker_provider_trust_accounts.provider",
                "worker_provider_trust_accounts.provider_account_ref",
            ),
            ondelete="RESTRICT",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    connector_id: Mapped[str] = mapped_column(Text, primary_key=True)
    connector_version: Mapped[str] = mapped_column(Text, primary_key=True)
    provider: Mapped[str] = mapped_column(Text, primary_key=True)
    provider_account_ref: Mapped[str] = mapped_column(Text, primary_key=True)
    operation_type: Mapped[str] = mapped_column(Text, primary_key=True)
    build_digest: Mapped[bytes] = mapped_column(LargeBinary)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BusinessExecutionSnapshot(Base):
    """保留原版本定位和历史 HMAC 元数据。"""

    __tablename__ = "business_execution_snapshots"
    __table_args__ = (
        UniqueConstraint("tenant_id", "task_id", "ledger_id", "snapshot_id"),
        UniqueConstraint("tenant_id", "operation_id", "snapshot_version"),
        CheckConstraint("snapshot_version>0", name="snapshot_version"),
        CheckConstraint("normalization_version=1", name="normalization_version"),
        CheckConstraint("fingerprint_version>0", name="fingerprint_version"),
        CheckConstraint("fingerprint_key_version>0", name="fingerprint_key_version"),
        CheckConstraint("octet_length(business_fingerprint)=32", name="fingerprint_length"),
        CheckConstraint(
            "octet_length(object_sha256)=32 AND "
            "object_version_ref='sha256:'||encode(object_sha256,'hex')",
            name="object_binding",
        ),
        ForeignKeyConstraint(
            ("tenant_id", "task_id", "ledger_id"),
            (
                "worker_side_effects.tenant_id",
                "worker_side_effects.task_id",
                "worker_side_effects.id",
            ),
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ("tenant_id", "task_id", "operation_id", "registry_id"),
            (
                "worker_operation_intents.tenant_id",
                "worker_operation_intents.task_id",
                "worker_operation_intents.operation_id",
                "worker_operation_intents.registry_id",
            ),
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ("tenant_id", "task_id", "registry_id"),
            (
                "worker_idempotency_keys.tenant_id",
                "worker_idempotency_keys.owner_task_id",
                "worker_idempotency_keys.id",
            ),
            ondelete="RESTRICT",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    snapshot_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID]
    ledger_id: Mapped[UUID]
    operation_id: Mapped[UUID]
    registry_id: Mapped[UUID]
    producer_id: Mapped[UUID]
    snapshot_version: Mapped[int]
    parameter_contract_version: Mapped[str] = mapped_column(Text)
    normalization_version: Mapped[int] = mapped_column(SmallInteger)
    fingerprint_version: Mapped[int] = mapped_column(SmallInteger)
    fingerprint_key_version: Mapped[int] = mapped_column(SmallInteger)
    object_version_ref: Mapped[str] = mapped_column(Text)
    object_sha256: Mapped[bytes] = mapped_column(LargeBinary)
    business_fingerprint: Mapped[bytes] = mapped_column(LargeBinary)
    operation_type: Mapped[str] = mapped_column(Text)
    operation_scope: Mapped[str] = mapped_column(Text)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()")
    )


_BINDING_COLUMNS = (
    "tenant_id",
    "connector_id",
    "connector_version",
    "provider",
    "provider_account_ref",
    "operation_type",
)


class CompiledProviderRequest(Base):
    """绑定固定连接器、账号和两类独立摘要的产物。"""

    __tablename__ = "compiled_provider_requests"
    __table_args__ = (
        UniqueConstraint("tenant_id", "task_id", "ledger_id", "snapshot_id", "artifact_id"),
        UniqueConstraint("tenant_id", "snapshot_id", *_BINDING_COLUMNS[1:], "canonical_version"),
        CheckConstraint("canonical_version=1", name="canonical_version"),
        CheckConstraint("octet_length(build_digest)=32", name="build_digest"),
        CheckConstraint("octet_length(envelope_digest)=32", name="envelope_digest"),
        CheckConstraint(
            "octet_length(request_digest)=32 AND "
            "artifact_version_ref='sha256:'||encode(request_digest,'hex')",
            name="artifact_binding",
        ),
        ForeignKeyConstraint(
            ("tenant_id", "task_id", "ledger_id", "snapshot_id"),
            tuple(
                f"business_execution_snapshots.{name}"
                for name in ("tenant_id", "task_id", "ledger_id", "snapshot_id")
            ),
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            _BINDING_COLUMNS,
            tuple(f"worker_connector_bindings.{name}" for name in _BINDING_COLUMNS),
            ondelete="RESTRICT",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    artifact_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID]
    ledger_id: Mapped[UUID]
    snapshot_id: Mapped[UUID]
    compiler_id: Mapped[UUID]
    connector_id: Mapped[str] = mapped_column(Text)
    connector_version: Mapped[str] = mapped_column(Text)
    provider: Mapped[str] = mapped_column(Text)
    provider_account_ref: Mapped[str] = mapped_column(Text)
    operation_type: Mapped[str] = mapped_column(Text)
    canonical_version: Mapped[int] = mapped_column(SmallInteger)
    artifact_version_ref: Mapped[str] = mapped_column(Text)
    build_digest: Mapped[bytes] = mapped_column(LargeBinary)
    request_digest: Mapped[bytes] = mapped_column(LargeBinary)
    envelope_digest: Mapped[bytes] = mapped_column(LargeBinary)
    compiled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()")
    )

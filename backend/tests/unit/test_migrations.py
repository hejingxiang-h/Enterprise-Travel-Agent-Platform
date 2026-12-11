from io import StringIO
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Column, MetaData, Table, Uuid
from sqlalchemy.dialects import postgresql

import app.harness.models  # noqa: F401
import app.harness.outbox  # noqa: F401
import app.harness.publish_attempt  # noqa: F401
import app.workers.execution_approval_models  # noqa: F401
import app.workers.execution_authority_models  # noqa: F401
import app.workers.execution_consumption_models  # noqa: F401
import app.workers.execution_decision_models  # noqa: F401
import app.workers.execution_proof_key_models  # noqa: F401
import app.workers.execution_proof_models  # noqa: F401
import app.workers.idempotency_models  # noqa: F401
import app.workers.isolated_dispatch_models  # noqa: F401

# Register all model sets without establishing a database connection.
import app.workers.operation_intent_models  # noqa: F401
import app.workers.permit_command_models  # noqa: F401
import app.workers.receipt_models  # noqa: F401
import app.workers.restricted_write_models  # noqa: F401
import app.workers.side_effect_models  # noqa: F401
import app.workers.trusted_request_models  # noqa: F401
from app.infrastructure.database.base import Base
from app.infrastructure.database.vectors import VECTOR

BACKEND = Path(__file__).resolve().parents[2]


def test_metadata_naming_and_vector_type() -> None:
    assert set(Base.metadata.tables) == {
        "tenants",
        "users",
        "agents",
        "agent_sessions",
        "agent_tasks",
        "agent_task_events",
        "outbox_events",
        "outbox_publish_attempts",
        "worker_receipts",
        "worker_idempotency_keys",
        "worker_receipt_evidence",
        "worker_operation_intents",
        "worker_side_effects",
        "worker_gateway_principals",
        "worker_gateway_leases",
        "worker_side_effect_attempts",
        "worker_side_effect_events",
        "worker_permit_commands",
        "worker_request_producer_scopes",
        "worker_connector_bindings",
        "business_execution_snapshots",
        "compiled_provider_requests",
        "execution_authority_scopes",
        "execution_authority_facts",
        "execution_authority_current",
        "execution_authority_publish_scopes",
        "execution_authority_revocations",
        "execution_approver_scopes",
        "execution_approvals",
        "execution_approval_revocations",
        "execution_decisions",
        "execution_decision_fact_versions",
        "execution_decision_revocations",
        "execution_proof_principals",
        "execution_proof_keys",
        "execution_proof_key_revocations",
        "execution_proofs",
        "execution_proof_verifications",
        "execution_proof_revocations",
        "execution_consumption_receipts",
        "isolated_sender_scopes",
        "isolated_execution_dispatches",
        "isolated_dispatch_observations",
        "isolated_attempt_closures",
        "worker_permit_issuer_scopes",
        "worker_recovery_principals",
        "worker_evidence_verifier_principals",
        "worker_recovery_authorization_scopes",
        "worker_authorization_management_scopes",
        "worker_verifier_management_tasks",
        "worker_provider_trust_accounts",
        "worker_provider_trust_keys",
        "worker_recovery_task_grants",
        "worker_evidence_verifier_task_grants",
    }
    metadata = MetaData(naming_convention=Base.metadata.naming_convention)
    table = Table(
        "example",
        metadata,
        Column("tenant_id", Uuid, primary_key=True),
        Column("id", Uuid, primary_key=True),
    )
    dialect = postgresql.dialect()
    assert table.primary_key.name == "pk_example"
    assert dialect.ischema_names["vector"] is VECTOR
    assert VECTOR().compile(dialect=dialect) == "VECTOR"
    assert VECTOR(3).compile(dialect=dialect) == "VECTOR(3)"


def test_alembic_revision_and_offline_upgrade_downgrade() -> None:
    output = StringIO()
    config = Config(str(BACKEND / "alembic.ini"), output_buffer=output)
    assert ScriptDirectory.from_config(config).get_heads() == ["20261203_31"]
    command.upgrade(config, "head", sql=True)
    upgrade = output.getvalue()
    assert "pg_available_extensions" in upgrade
    assert "CREATE EXTENSION vector" in upgrade
    assert "CREATE TABLE alembic_version" in upgrade
    assert "ALTER TABLE agent_tasks FORCE ROW LEVEL SECURITY" in upgrade
    assert "ALTER TABLE outbox_events FORCE ROW LEVEL SECURITY" in upgrade
    assert "UNIQUE (tenant_id, actor_id, command_id)" in upgrade
    assert "CREATE UNIQUE INDEX CONCURRENTLY ix_outbox_events_global_id_build" in upgrade
    assert "ADD CONSTRAINT uq_outbox_events_id" in upgrade
    assert "DROP POLICY outbox_global_id_preflight" in upgrade
    assert "uq_outbox_publish_attempts_active" in upgrade
    assert "outbox_publish_attempts FORCE ROW LEVEL SECURITY" in upgrade
    assert "CREATE POLICY outbox_relay_update" in upgrade
    assert "worker_receipts FORCE ROW LEVEL SECURITY" in upgrade
    assert "uq_worker_receipts_event_id UNIQUE (event_id)" in upgrade
    assert "fk_worker_receipts_completion_evidence" in upgrade
    assert "MATCH SIMPLE ON DELETE RESTRICT" in upgrade
    assert "worker_idempotency_keys FORCE ROW LEVEL SECURITY" in upgrade
    assert "worker_gateway_leases FORCE ROW LEVEL SECURITY" in upgrade
    assert "fk_side_effects_receipt_task" in upgrade
    assert "uq_operation_intents_registry_target" in upgrade
    assert "uq_worker_idempotency_keys_scope" in upgrade
    assert "TO relay_function_owner" in upgrade
    assert "SKIP LOCKED" in upgrade
    assert "REVOKE ALL ON FUNCTION relay_api.claim_outbox(text, integer) FROM PUBLIC" in upgrade

    output.seek(0)
    output.truncate()
    command.downgrade(config, "20261203_18:base", sql=True)
    assert "DROP EXTENSION" not in output.getvalue()

"""为 Evidence 与可恢复待办建立默认拒绝的持久化结构。"""

from alembic import op

revision = "20261203_32"
down_revision = "20261203_31"
branch_labels = None
depends_on = None

_DDL = (
    """
    ALTER TABLE public.worker_side_effect_attempts
      ADD CONSTRAINT uq_side_effect_attempt_exact_permit
      UNIQUE (tenant_id, ledger_id, generation, permit_id)
    """,
    """
    ALTER TABLE public.worker_side_effect_events
      ADD CONSTRAINT uq_side_effect_event_exact_generation
      UNIQUE (tenant_id, ledger_id, sequence, generation)
    """,
    """
    CREATE TABLE public.worker_attempt_evidence_facts (
      tenant_id uuid NOT NULL,
      task_id uuid NOT NULL,
      ledger_id uuid NOT NULL,
      generation bigint NOT NULL CHECK (generation > 0),
      permit_id uuid NOT NULL,
      observation_id uuid NOT NULL,
      verifier_id uuid NOT NULL,
      signing_key_id text NOT NULL,
      provider text NOT NULL,
      provider_account_ref text NOT NULL,
      provider_request_id text NOT NULL,
      request_digest bytea NOT NULL CHECK (octet_length(request_digest) = 32),
      canonical_version smallint NOT NULL CHECK (canonical_version = 1),
      schema_version smallint NOT NULL CHECK (schema_version = 1),
      signature_version smallint NOT NULL CHECK (signature_version = 1),
      contract_version text NOT NULL,
      source_kind text NOT NULL
        CHECK (source_kind IN ('SIGNED_PROVIDER_FACT', 'AUTHENTICATED_PROVIDER_QUERY')),
      source_ref text NOT NULL,
      outcome text NOT NULL CHECK (outcome IN ('SUCCEEDED', 'FAILED_CONFIRMED', 'INCONCLUSIVE')),
      external_reference text,
      observed_at timestamptz NOT NULL,
      signed_at timestamptz NOT NULL CHECK (signed_at >= observed_at),
      fact_digest bytea NOT NULL CHECK (octet_length(fact_digest) = 32),
      signature bytea NOT NULL CHECK (octet_length(signature) = 64),
      PRIMARY KEY (tenant_id, ledger_id, observation_id),
      CONSTRAINT uq_attempt_evidence_generation
        UNIQUE (tenant_id, ledger_id, observation_id, generation),
      CONSTRAINT uq_attempt_evidence_source
        UNIQUE (tenant_id, provider, provider_account_ref, source_kind, source_ref),
      CONSTRAINT ck_attempt_evidence_result
        CHECK ((external_reference IS NOT NULL) = (outcome = 'SUCCEEDED')
          AND (external_reference IS NULL OR length(external_reference) BETWEEN 1 AND 120)),
      CONSTRAINT fk_attempt_evidence_ledger FOREIGN KEY
        (tenant_id, task_id, ledger_id, provider, provider_account_ref)
        REFERENCES public.worker_side_effects
          (tenant_id, task_id, id, provider, provider_account_ref)
        ON DELETE RESTRICT,
      CONSTRAINT fk_attempt_evidence_attempt FOREIGN KEY
        (tenant_id, ledger_id, generation, permit_id)
        REFERENCES public.worker_side_effect_attempts (tenant_id, ledger_id, generation, permit_id)
        ON DELETE RESTRICT,
      CONSTRAINT fk_attempt_evidence_verifier FOREIGN KEY (tenant_id, verifier_id)
        REFERENCES public.worker_evidence_verifier_principals (tenant_id, verifier_id)
        ON DELETE RESTRICT,
      CONSTRAINT fk_attempt_evidence_key FOREIGN KEY (tenant_id, signing_key_id)
        REFERENCES public.worker_provider_trust_keys (tenant_id, signing_key_id) ON DELETE RESTRICT
    )
    """,
    """
    CREATE TABLE public.worker_evidence_processing_todos (
      tenant_id uuid NOT NULL,
      ledger_id uuid NOT NULL,
      observation_id uuid NOT NULL,
      generation bigint NOT NULL,
      purpose text NOT NULL CHECK (purpose IN ('OBSERVE', 'RESOLVE')),
      claim_owner uuid,
      claim_generation bigint NOT NULL DEFAULT 0 CHECK (claim_generation >= 0),
      claim_until timestamptz,
      retry_count integer NOT NULL DEFAULT 0 CHECK (retry_count >= 0),
      next_retry_at timestamptz NOT NULL DEFAULT clock_timestamp(),
      last_error_code text CHECK (last_error_code ~ '^[A-Z][A-Z0-9_]{0,63}$'),
      dead_letter_at timestamptz,
      completed_at timestamptz,
      PRIMARY KEY (tenant_id, ledger_id, observation_id, purpose),
      CONSTRAINT uq_evidence_todo_generation
        UNIQUE (tenant_id, ledger_id, observation_id, purpose, generation),
      CONSTRAINT fk_evidence_todo_fact FOREIGN KEY
        (tenant_id, ledger_id, observation_id, generation)
        REFERENCES public.worker_attempt_evidence_facts
          (tenant_id, ledger_id, observation_id, generation) ON DELETE RESTRICT,
      CHECK ((claim_owner IS NULL) = (claim_until IS NULL)),
      CHECK (completed_at IS NULL OR dead_letter_at IS NULL)
    )
    """,
    """
    CREATE INDEX ix_worker_evidence_todo_ready ON public.worker_evidence_processing_todos
      (tenant_id, next_retry_at, ledger_id, observation_id, purpose)
      WHERE dead_letter_at IS NULL AND completed_at IS NULL
    """,
    """
    CREATE TABLE public.worker_evidence_processing_receipts (
      tenant_id uuid NOT NULL,
      ledger_id uuid NOT NULL,
      observation_id uuid NOT NULL,
      purpose text NOT NULL,
      generation bigint NOT NULL,
      event_sequence bigint NOT NULL,
      processed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
      PRIMARY KEY (tenant_id, ledger_id, observation_id, purpose),
      CONSTRAINT uq_evidence_receipt_event UNIQUE (tenant_id, ledger_id, event_sequence),
      CONSTRAINT fk_evidence_receipt_todo FOREIGN KEY
        (tenant_id, ledger_id, observation_id, purpose, generation)
        REFERENCES public.worker_evidence_processing_todos
          (tenant_id, ledger_id, observation_id, purpose, generation) ON DELETE RESTRICT,
      CONSTRAINT fk_evidence_receipt_event FOREIGN KEY
        (tenant_id, ledger_id, event_sequence, generation)
        REFERENCES public.worker_side_effect_events
          (tenant_id, ledger_id, sequence, generation) ON DELETE RESTRICT
    )
    """,
)


def upgrade() -> None:
    """先建立完整父键；暂不授予应用角色任何新的表或函数权限。"""
    for ddl in _DDL:
        op.execute(ddl)
    for table in (
        "worker_attempt_evidence_facts",
        "worker_evidence_processing_todos",
        "worker_evidence_processing_receipts",
    ):
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON TABLE public.{table} FROM PUBLIC")


def downgrade() -> None:
    """以向前修复保护已登记的证据与处理回执。"""
    raise RuntimeError("Recovery evidence history is forward-only")

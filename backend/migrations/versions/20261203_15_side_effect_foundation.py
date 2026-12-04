"""为业务副作用台账建立数据库基础。历史迁移保持原样。"""

from alembic import op

revision = "20261203_15"
down_revision = "20261203_14"
branch_labels = None
depends_on = None

_PARENTS = ("outbox_events", "worker_receipts", "worker_idempotency_keys")
_TABLES = (
    "worker_operation_intents",
    "worker_side_effects",
    "worker_gateway_principals",
    "worker_gateway_leases",
    "worker_side_effect_attempts",
    "worker_side_effect_events",
)
_POLICY = "ledger_m15_preflight"
_UNIQUES = (
    ("outbox_events", "uq_outbox_events_tenant_task_id", "tenant_id, task_id, id"),
    (
        "worker_receipts",
        "uq_worker_receipts_tenant_task_event_id",
        "tenant_id, task_id, event_id, id",
    ),
    (
        "worker_idempotency_keys",
        "uq_worker_idem_tenant_owner_task_id",
        "tenant_id, owner_task_id, id",
    ),
    (
        "worker_idempotency_keys",
        "uq_worker_idem_tenant_owner_task_event_id",
        "tenant_id, owner_task_id, owner_event_id, id",
    ),
)
_PARENT_FKS = (
    ("worker_receipts", "fk_worker_receipts_outbox_task", "tenant_id, task_id, event_id"),
    (
        "worker_idempotency_keys",
        "fk_worker_idem_outbox_task",
        "tenant_id, owner_task_id, owner_event_id",
    ),
)

# 固化本 revision 的 DDL，避免后续 ORM 修改改变已交付迁移。
_DDL = (
    """
CREATE TABLE public.worker_operation_intents (
    tenant_id UUID NOT NULL,
    operation_id UUID NOT NULL,
    task_id UUID NOT NULL,
    origin_event_id UUID NOT NULL,
    action_slot TEXT NOT NULL,
    operation_type TEXT NOT NULL,
    operation_scope TEXT NOT NULL,
    key_version SMALLINT NOT NULL,
    parameter_contract_version TEXT NOT NULL,
    parameter_snapshot_ref TEXT NOT NULL,
    authorization_ref TEXT NOT NULL,
    request_fingerprint BYTEA NOT NULL,
    fingerprint_version SMALLINT NOT NULL,
    fingerprint_key_version SMALLINT NOT NULL,
    parameter_snapshot_version BIGINT NOT NULL,
    intent_revision BIGINT NOT NULL,
    registry_id UUID,
    supersedes_operation_id UUID,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_operation_intents PRIMARY KEY (tenant_id, operation_id),
    CONSTRAINT uq_operation_intents_slot_revision UNIQUE (tenant_id, task_id, action_slot,
        intent_revision),
    CONSTRAINT uq_operation_intents_tenant_task_operation UNIQUE (tenant_id, task_id,
        operation_id),
    CONSTRAINT uq_operation_intents_registry_target UNIQUE (tenant_id, task_id, operation_id,
        registry_id),
    CONSTRAINT uq_operation_intents_event_registry_target UNIQUE
        (tenant_id, task_id, origin_event_id, operation_id, registry_id),
    CONSTRAINT fk_operation_intents_registry_event FOREIGN KEY
        (tenant_id, task_id, origin_event_id, registry_id)
        REFERENCES public.worker_idempotency_keys (tenant_id, owner_task_id, owner_event_id, id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_operation_intents_task FOREIGN KEY(tenant_id, task_id) REFERENCES
        public.agent_tasks (tenant_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_operation_intents_origin FOREIGN KEY(tenant_id, task_id, origin_event_id)
        REFERENCES public.outbox_events (tenant_id, task_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_operation_intents_registry FOREIGN KEY(tenant_id, task_id, registry_id)
        REFERENCES public.worker_idempotency_keys (tenant_id, owner_task_id, id) ON DELETE
        RESTRICT,
    CONSTRAINT fk_operation_intents_predecessor FOREIGN KEY(tenant_id, task_id,
        supersedes_operation_id) REFERENCES public.worker_operation_intents (tenant_id,
        task_id, operation_id) ON DELETE RESTRICT,
    CONSTRAINT ck_worker_operation_intents_fingerprint_length CHECK
        (octet_length(request_fingerprint) = 32),
    CONSTRAINT ck_worker_operation_intents_positive_versions CHECK (fingerprint_version > 0
        AND fingerprint_key_version > 0 AND key_version > 0 AND parameter_snapshot_version > 0
        AND intent_revision > 0),
    CONSTRAINT ck_worker_operation_intents_predecessor_distinct CHECK (supersedes_operation_id
        <> operation_id)
)
    """,
    """
CREATE UNIQUE INDEX ux_operation_intents_registry_bound ON public.worker_operation_intents
        (tenant_id, registry_id) WHERE registry_id IS NOT NULL
    """,
    """
CREATE TABLE public.worker_side_effects (
    tenant_id UUID NOT NULL,
    id UUID NOT NULL,
    task_id UUID NOT NULL,
    event_id UUID NOT NULL,
    receipt_id UUID NOT NULL,
    idempotency_key_id UUID NOT NULL,
    operation_id UUID NOT NULL,
    parent_id UUID,
    effect_type TEXT NOT NULL,
    provider TEXT NOT NULL,
    provider_account_ref TEXT NOT NULL,
    connector_version TEXT NOT NULL,
    provider_contract_version TEXT NOT NULL,
    effect_status TEXT DEFAULT 'PENDING' NOT NULL,
    version BIGINT DEFAULT 1 NOT NULL,
    current_generation BIGINT DEFAULT 0 NOT NULL,
    external_reference TEXT,
    external_status TEXT,
    last_error_code TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    started_at TIMESTAMP WITH TIME ZONE,
    completed_at TIMESTAMP WITH TIME ZONE,
    next_reconcile_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pk_side_effects PRIMARY KEY (tenant_id, id),
    CONSTRAINT uq_side_effects_registry UNIQUE (tenant_id, idempotency_key_id),
    CONSTRAINT uq_side_effects_tenant_task_id UNIQUE (tenant_id, task_id, id),
    CONSTRAINT fk_side_effects_task FOREIGN KEY(tenant_id, task_id) REFERENCES
        public.agent_tasks (tenant_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_side_effects_origin FOREIGN KEY(tenant_id, task_id, event_id) REFERENCES
        public.outbox_events (tenant_id, task_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_side_effects_receipt_task FOREIGN KEY(tenant_id, task_id, event_id,
        receipt_id) REFERENCES public.worker_receipts (tenant_id, task_id, event_id, id) ON
        DELETE RESTRICT,
    CONSTRAINT fk_side_effects_registry FOREIGN KEY(tenant_id, task_id, idempotency_key_id)
        REFERENCES public.worker_idempotency_keys (tenant_id, owner_task_id, id) ON DELETE
        RESTRICT,
    CONSTRAINT fk_side_effects_intent FOREIGN KEY
        (tenant_id, task_id, event_id, operation_id, idempotency_key_id)
        REFERENCES public.worker_operation_intents
        (tenant_id, task_id, origin_event_id, operation_id, registry_id) ON DELETE RESTRICT,
    CONSTRAINT fk_side_effects_parent FOREIGN KEY(tenant_id, task_id, parent_id) REFERENCES
        public.worker_side_effects (tenant_id, task_id, id) ON DELETE RESTRICT,
    CONSTRAINT ck_worker_side_effects_status CHECK (effect_status IN
        ('PENDING','EXECUTING','SUCCEEDED','FAILED_CONFIRMED','UNKNOWN','RECONCILIATION_REQUIRED','CANCELLED')),
    CONSTRAINT ck_worker_side_effects_version_generation CHECK (version >= 1 AND
        current_generation >= 0),
    CONSTRAINT ck_worker_side_effects_parent_distinct CHECK (parent_id <> id),
    CONSTRAINT ck_worker_side_effects_lifecycle CHECK (updated_at >= created_at AND
        (started_at IS NULL OR started_at BETWEEN created_at AND updated_at) AND (completed_at
        IS NULL OR completed_at BETWEEN coalesce(started_at, created_at) AND updated_at) AND
        ((effect_status IN ('SUCCEEDED','FAILED_CONFIRMED','CANCELLED')) = (completed_at IS
        NOT NULL)) AND (next_reconcile_at IS NULL OR effect_status IN
        ('UNKNOWN','RECONCILIATION_REQUIRED'))),
    CONSTRAINT ck_worker_side_effects_error_code CHECK (last_error_code IS NULL OR
        last_error_code ~ '^[A-Z][A-Z0-9_]{0,63}$')
)
    """,
    """
CREATE INDEX ix_side_effects_reconcile_due ON public.worker_side_effects (tenant_id,
        next_reconcile_at, id) WHERE effect_status IN ('UNKNOWN','RECONCILIATION_REQUIRED')
        AND next_reconcile_at IS NOT NULL
    """,
    """
CREATE INDEX ix_side_effects_tenant_event ON public.worker_side_effects (tenant_id, event_id)
    """,
    """
CREATE INDEX ix_side_effects_tenant_receipt ON public.worker_side_effects (tenant_id,
        receipt_id)
    """,
    """
CREATE INDEX ix_side_effects_tenant_task ON public.worker_side_effects (tenant_id, task_id,
        created_at, id)
    """,
    """
CREATE TABLE public.worker_gateway_principals (
    login_name NAME NOT NULL,
    tenant_id UUID NOT NULL,
    gateway_id UUID NOT NULL,
    status TEXT NOT NULL,
    credential_version BIGINT NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    revoked_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pk_gateway_principals PRIMARY KEY (login_name),
    CONSTRAINT uq_gateway_principals_gateway_id UNIQUE (gateway_id),
    CONSTRAINT uq_gateway_principals_tenant_gateway UNIQUE (tenant_id, gateway_id),
    CONSTRAINT fk_gateway_principals_tenant FOREIGN KEY(tenant_id) REFERENCES public.tenants
        (id) ON DELETE RESTRICT,
    CONSTRAINT ck_worker_gateway_principals_status CHECK (status IN ('ACTIVE','REVOKED')),
    CONSTRAINT ck_worker_gateway_principals_credential_version CHECK (credential_version > 0),
    CONSTRAINT ck_worker_gateway_principals_lifecycle CHECK (created_at < expires_at AND
        ((status = 'REVOKED') = (revoked_at IS NOT NULL)) AND (revoked_at IS NULL OR
        revoked_at >= created_at))
)
    """,
    """
CREATE TABLE public.worker_gateway_leases (
    tenant_id UUID NOT NULL,
    ledger_id UUID NOT NULL,
    gateway_id UUID NOT NULL,
    gateway_fence BIGINT NOT NULL,
    acquired_at TIMESTAMP WITH TIME ZONE NOT NULL,
    renewed_at TIMESTAMP WITH TIME ZONE NOT NULL,
    lease_until TIMESTAMP WITH TIME ZONE NOT NULL,
    released_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pk_gateway_leases PRIMARY KEY (tenant_id, ledger_id),
    CONSTRAINT fk_gateway_leases_ledger FOREIGN KEY(tenant_id, ledger_id) REFERENCES
        public.worker_side_effects (tenant_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_gateway_leases_principal FOREIGN KEY(tenant_id, gateway_id) REFERENCES
        public.worker_gateway_principals (tenant_id, gateway_id) ON DELETE RESTRICT,
    CONSTRAINT ck_worker_gateway_leases_fence CHECK (gateway_fence >= 1),
    CONSTRAINT ck_worker_gateway_leases_lifecycle CHECK (acquired_at <= renewed_at AND
        renewed_at < lease_until AND (released_at IS NULL OR released_at >= renewed_at))
)
    """,
    """
CREATE TABLE public.worker_side_effect_attempts (
    tenant_id UUID NOT NULL,
    ledger_id UUID NOT NULL,
    generation BIGINT NOT NULL,
    permit_id UUID NOT NULL,
    gateway_id UUID NOT NULL,
    task_fence BIGINT NOT NULL,
    gateway_fence BIGINT NOT NULL,
    permit_state TEXT NOT NULL,
    reserved_at TIMESTAMP WITH TIME ZONE NOT NULL,
    lease_until TIMESTAMP WITH TIME ZONE NOT NULL,
    dispatch_authorized_at TIMESTAMP WITH TIME ZONE,
    closed_at TIMESTAMP WITH TIME ZONE,
    close_reason TEXT,
    provider_request_id TEXT NOT NULL,
    provider_key_ref TEXT,
    provider_key_epoch BIGINT,
    CONSTRAINT pk_side_effect_attempts PRIMARY KEY (tenant_id, ledger_id, generation),
    CONSTRAINT uq_side_effect_attempts_permit UNIQUE (tenant_id, permit_id),
    CONSTRAINT fk_side_effect_attempts_lease FOREIGN KEY(tenant_id, ledger_id) REFERENCES
        public.worker_gateway_leases (tenant_id, ledger_id) ON DELETE RESTRICT,
    CONSTRAINT fk_side_effect_attempts_principal FOREIGN KEY(tenant_id, gateway_id) REFERENCES
        public.worker_gateway_principals (tenant_id, gateway_id) ON DELETE RESTRICT,
    CONSTRAINT ck_worker_side_effect_attempts_fence_generation CHECK (generation > 0 AND
        task_fence >= 0 AND gateway_fence >= 1),
    CONSTRAINT ck_worker_side_effect_attempts_provider_key CHECK ((provider_key_ref IS NULL) =
        (provider_key_epoch IS NULL) AND (provider_key_epoch IS NULL OR provider_key_epoch >=
        1)),
    CONSTRAINT ck_worker_side_effect_attempts_lifecycle CHECK (reserved_at < lease_until AND
        (dispatch_authorized_at IS NULL OR (dispatch_authorized_at >= reserved_at AND
        dispatch_authorized_at < lease_until)) AND (closed_at IS NULL OR closed_at >=
        coalesce(dispatch_authorized_at,reserved_at)) AND ((permit_state = 'RESERVED' AND
        dispatch_authorized_at IS NULL AND closed_at IS NULL AND close_reason IS NULL) OR
        (permit_state = 'AUTHORIZED' AND dispatch_authorized_at IS NOT NULL AND closed_at IS
        NULL AND close_reason IS NULL) OR (permit_state = 'CLOSED' AND closed_at IS NOT NULL
        AND close_reason IS NOT NULL))),
    CONSTRAINT ck_worker_side_effect_attempts_close_reason CHECK (close_reason IS NULL OR
        close_reason ~ '^[A-Z][A-Z0-9_]{0,63}$')
)
    """,
    """
CREATE UNIQUE INDEX ux_side_effect_attempts_live ON public.worker_side_effect_attempts
        (tenant_id, ledger_id) WHERE permit_state IN ('RESERVED', 'AUTHORIZED')
    """,
    """
CREATE TABLE public.worker_side_effect_events (
    tenant_id UUID NOT NULL,
    ledger_id UUID NOT NULL,
    sequence BIGINT NOT NULL,
    generation BIGINT,
    previous_status TEXT,
    new_status TEXT NOT NULL,
    event_type TEXT NOT NULL,
    actor_id UUID,
    actor_role TEXT NOT NULL,
    trace_id UUID,
    observed_at TIMESTAMP WITH TIME ZONE NOT NULL,
    recorded_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    evidence_kind TEXT,
    evidence_ref TEXT,
    reason_code TEXT,
    observation_id TEXT,
    CONSTRAINT pk_side_effect_events PRIMARY KEY (tenant_id, ledger_id, sequence),
    CONSTRAINT fk_side_effect_events_ledger FOREIGN KEY(tenant_id, ledger_id) REFERENCES
        public.worker_side_effects (tenant_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_side_effect_events_attempt FOREIGN KEY(tenant_id, ledger_id, generation)
        REFERENCES public.worker_side_effect_attempts (tenant_id, ledger_id, generation) ON
        DELETE RESTRICT,
    CONSTRAINT ck_worker_side_effect_events_order CHECK (sequence >= 1 AND (generation IS NULL
        OR generation >= 1)),
    CONSTRAINT ck_worker_side_effect_events_status CHECK (previous_status IN
        ('PENDING','EXECUTING','SUCCEEDED','FAILED_CONFIRMED','UNKNOWN','RECONCILIATION_REQUIRED','CANCELLED')
        AND new_status IN
        ('PENDING','EXECUTING','SUCCEEDED','FAILED_CONFIRMED','UNKNOWN','RECONCILIATION_REQUIRED','CANCELLED'))
)
    """,
    """
CREATE UNIQUE INDEX ux_side_effect_events_observation ON public.worker_side_effect_events
        (tenant_id, ledger_id, observation_id) WHERE observation_id IS NOT NULL
    """,
)


def _add_preflight_visibility(table: str) -> None:
    # FORCE RLS 对表所有者同样生效，预检不能使用普通租户视图得出空表结论。
    op.execute(f"CREATE POLICY {_POLICY} ON public.{table} FOR SELECT TO CURRENT_USER USING (true)")


def upgrade() -> None:
    """阻止不兼容历史数据，按父表、子表和授权依赖顺序建库。"""
    op.execute("""
        DO $guard$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_proc p
                JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
                WHERE n.nspname = 'idempotency_api' AND p.proname = 'lookup_key'
                  AND pg_catalog.oidvectortypes(p.proargtypes) =
                      'uuid, text, text, bytea, uuid, boolean'
                  AND p.proargnames[5] = 'p_task'
                  AND position('k.owner_task_id=p_task' in p.prosrc) > 0
            )
            THEN
                RAISE EXCEPTION USING ERRCODE='55000',
                    MESSAGE='Migration 15 requires the approved Migration 14 Task-scoped lookup';
            END IF;
        END
        $guard$
    """)
    # 迁移窗口须停止相关写入；固定表锁顺序使校验与 DDL 共用同一个快照边界。
    for table in _PARENTS:
        op.execute(f"LOCK TABLE public.{table} IN ACCESS EXCLUSIVE MODE")
        _add_preflight_visibility(table)
    op.execute("""
        DO $guard$
        DECLARE
            invalid_receipt bigint;
            invalid_registry bigint;
            registry_without_event bigint;
        BEGIN
            SELECT count(*) INTO invalid_receipt FROM public.worker_receipts r
            LEFT JOIN public.outbox_events o ON o.tenant_id=r.tenant_id AND o.id=r.event_id
            WHERE o.id IS NULL OR o.task_id IS NULL OR r.task_id IS DISTINCT FROM o.task_id;
            SELECT count(*) INTO invalid_registry FROM public.worker_idempotency_keys k
            LEFT JOIN public.outbox_events o ON o.tenant_id=k.tenant_id AND o.id=k.owner_event_id
            WHERE k.owner_event_id IS NOT NULL
              AND (o.id IS NULL OR o.task_id IS NULL OR k.owner_task_id IS DISTINCT FROM o.task_id);
            SELECT count(*) INTO registry_without_event FROM public.worker_idempotency_keys
            WHERE owner_event_id IS NULL;
            IF invalid_receipt > 0 OR invalid_registry > 0 THEN
                RAISE EXCEPTION USING ERRCODE='55000',
                    MESSAGE='Migration 15 historical FK mismatch',
                    DETAIL='receipts=' || invalid_receipt || ', registry=' || invalid_registry
                        || ', registry_without_event=' || registry_without_event;
            END IF;
            RAISE NOTICE 'Legacy Registry rows without source event: %', registry_without_event;
        END
        $guard$
    """)
    for table in _PARENTS:
        op.execute(f"DROP POLICY {_POLICY} ON public.{table}")
    for table, name, columns in _UNIQUES:
        op.execute(f"ALTER TABLE public.{table} ADD CONSTRAINT {name} UNIQUE ({columns})")
    for table, name, columns in _PARENT_FKS:
        op.execute(
            f"ALTER TABLE public.{table} ADD CONSTRAINT {name} FOREIGN KEY ({columns}) "
            "REFERENCES public.outbox_events (tenant_id, task_id, id) ON DELETE RESTRICT"
        )
    for ddl in _DDL:
        op.execute(ddl)
    for table in _TABLES:
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON TABLE public.{table} FROM PUBLIC")
    # B.1 仅开放独立的主体配置能力，没有执行函数或运行角色表权限。
    op.execute("""
        CREATE POLICY gateway_principal_admin_read ON public.worker_gateway_principals
        FOR SELECT TO gateway_principal_admin USING (true)
    """)
    op.execute("""
        CREATE POLICY gateway_principal_admin_issue ON public.worker_gateway_principals
        FOR INSERT TO gateway_principal_admin
        WITH CHECK (status = 'ACTIVE' AND revoked_at IS NULL)
    """)
    op.execute("""
        CREATE POLICY gateway_principal_admin_revoke ON public.worker_gateway_principals
        FOR UPDATE TO gateway_principal_admin USING (status = 'ACTIVE')
        WITH CHECK (status = 'REVOKED' AND revoked_at IS NOT NULL)
    """)
    op.execute("""
        GRANT SELECT, INSERT, UPDATE (status, revoked_at)
        ON public.worker_gateway_principals TO gateway_principal_admin
    """)


def downgrade() -> None:
    """只允许空底座回滚，禁止丢失已存在的业务身份及审计。"""
    for table in (*_PARENTS, *_TABLES):
        op.execute(f"LOCK TABLE public.{table} IN ACCESS EXCLUSIVE MODE")
    for table in _TABLES:
        _add_preflight_visibility(table)
        op.execute(f"""
            DO $guard$
            BEGIN
                IF EXISTS (SELECT 1 FROM public.{table}) THEN
                    RAISE EXCEPTION USING ERRCODE='55000',
                        MESSAGE='Migration 15 downgrade blocked by nonempty {table}';
                END IF;
            END
            $guard$
        """)
    for table in reversed(_TABLES):
        op.execute(f"DROP TABLE public.{table}")
    for table, name, _ in reversed(_PARENT_FKS):
        op.execute(f"ALTER TABLE public.{table} DROP CONSTRAINT {name}")
    for table, name, _ in reversed(_UNIQUES):
        op.execute(f"ALTER TABLE public.{table} DROP CONSTRAINT {name}")

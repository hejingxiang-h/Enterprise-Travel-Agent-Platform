"""事务 Outbox 存储与租户约束。"""

from alembic import op

revision = "20261203_03"
down_revision = "20261203_02"
branch_labels = None
depends_on = None

_DDL = (
    """
    CREATE TABLE outbox_events (
        aggregate_type VARCHAR NOT NULL,
        aggregate_id UUID NOT NULL,
        task_id UUID,
        event_key VARCHAR NOT NULL,
        kind VARCHAR NOT NULL,
        schema_version INTEGER NOT NULL,
        payload JSONB NOT NULL,
        status VARCHAR DEFAULT 'PENDING' NOT NULL,
        available_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        publish_attempts INTEGER DEFAULT 0 NOT NULL,
        last_error_code VARCHAR,
        published_at TIMESTAMP WITH TIME ZONE,
        claimed_by VARCHAR,
        claim_until TIMESTAMP WITH TIME ZONE,
        claim_token UUID,
        tenant_id UUID NOT NULL,
        id UUID NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        CONSTRAINT pk_outbox_events PRIMARY KEY (tenant_id, id),
        CONSTRAINT fk_outbox_events_tenant_id_task_id_agent_tasks FOREIGN KEY(tenant_id, task_id)
            REFERENCES agent_tasks (tenant_id, id),
        CONSTRAINT uq_outbox_events_tenant_id_event_key UNIQUE (tenant_id, event_key),
        CONSTRAINT ck_outbox_events_counters CHECK (schema_version >= 1 AND publish_attempts >= 0),
        CONSTRAINT ck_outbox_events_task_binding CHECK (aggregate_type <> 'TASK' OR (task_id IS NOT
            NULL AND task_id = aggregate_id)),
        CONSTRAINT ck_outbox_events_initial_event_key CHECK (kind <> 'task.created' OR
            (aggregate_type = 'TASK' AND event_key = 'task.created:' || aggregate_id::text)),
        CONSTRAINT ck_outbox_events_payload_locator_only CHECK (payload =
            jsonb_build_object('event_id', id, 'event_type', kind, 'aggregate_type', aggregate_type,
            'aggregate_id', aggregate_id, 'schema_version', schema_version)),
        CONSTRAINT ck_outbox_events_safe_error CHECK (last_error_code IS NULL OR last_error_code ~
            '^[A-Z][A-Z0-9_]{0,63}$'),
        CONSTRAINT ck_outbox_events_delivery_state CHECK ((status IN ('PENDING','FAILED') AND
            published_at IS NULL AND claimed_by IS NULL AND claim_until IS NULL AND claim_token IS
            NULL) OR (status = 'PUBLISHING' AND published_at IS NULL AND claimed_by IS NOT NULL AND
            claim_until IS NOT NULL AND claim_token IS NOT NULL) OR (status = 'PUBLISHED' AND
            published_at IS NOT NULL AND claimed_by IS NULL AND claim_until IS NULL AND claim_token
            IS NULL)),
        CONSTRAINT fk_outbox_events_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id)
    )
    """,
    """
    CREATE INDEX ix_outbox_claim_expiry ON outbox_events (tenant_id, claim_until, id) WHERE status =
        'PUBLISHING'
    """,
    """
    CREATE INDEX ix_outbox_pending_due ON outbox_events (tenant_id, available_at, id) WHERE status =
        'PENDING'
    """,
    """
    CREATE INDEX ix_outbox_published_at ON outbox_events (tenant_id, published_at) WHERE status =
        'PUBLISHED'
    """,
    """
    CREATE INDEX ix_outbox_tenant_task ON outbox_events (tenant_id, task_id)
    """,
)


def upgrade() -> None:
    """仓储由可信任务事务写入，运行角色无需派发更新或跨租户权限。"""
    for statement in _DDL:
        op.execute(statement)
    op.execute("ALTER TABLE outbox_events ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE outbox_events FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY outbox_read ON outbox_events FOR SELECT
        USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
    """)
    op.execute("""
        CREATE POLICY outbox_insert ON outbox_events FOR INSERT
        WITH CHECK (
            tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid
            AND status = 'PENDING' AND publish_attempts = 0 AND last_error_code IS NULL
            AND kind = 'task.created'
        )
    """)
    op.execute("GRANT SELECT ON outbox_events TO app_runtime")
    op.execute("""
        GRANT INSERT (tenant_id, id, aggregate_type, aggregate_id, task_id, event_key,
                      kind, schema_version, payload) ON outbox_events TO app_runtime
    """)


def downgrade() -> None:
    """保护未交付的派发数据。只允许空 Outbox 降级。"""
    op.execute("LOCK TABLE outbox_events IN ACCESS EXCLUSIVE MODE")
    op.execute("ALTER TABLE outbox_events NO FORCE ROW LEVEL SECURITY")
    op.execute("""
        DO $guard$ BEGIN
            IF EXISTS (SELECT 1 FROM outbox_events) THEN
                RAISE EXCEPTION 'Outbox downgrade requires an empty table';
            END IF;
        END $guard$
    """)
    op.drop_table("outbox_events")

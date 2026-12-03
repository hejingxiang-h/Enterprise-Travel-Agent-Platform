"""建立受限 Worker 回执及数据库锁、租户和转换边界。"""

from alembic import op

revision = "20261203_12"
down_revision = "20261203_11"
branch_labels = None
depends_on = None

_SIGNATURE = "relay_api.apply_receipt(uuid, uuid, uuid, text, uuid, text, text, uuid)"
_VIEW = "relay_api.read_receipt(uuid, uuid, uuid)"


def upgrade() -> None:
    """回执与既有 Outbox 共用锁顺序，角色管理员预建执行组。"""
    op.execute("""
        CREATE TABLE public.worker_receipt_tenants (
            login_name name PRIMARY KEY,
            tenant_id uuid NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE public.worker_receipts (
            tenant_id uuid NOT NULL,
            id uuid NOT NULL,
            event_id uuid NOT NULL,
            task_id uuid NOT NULL,
            status text NOT NULL,
            worker_id uuid NOT NULL,
            received_at timestamptz NOT NULL,
            updated_at timestamptz NOT NULL,
            processing_started_at timestamptz,
            completed_at timestamptz,
            rejected_at timestamptz,
            rejection_code text,
            evidence_id uuid,
            CONSTRAINT pk_worker_receipts PRIMARY KEY (tenant_id, id),
            CONSTRAINT uq_worker_receipts_event_id UNIQUE (event_id),
            CONSTRAINT fk_worker_receipts_tenant_id_outbox_events
                FOREIGN KEY (tenant_id, event_id) REFERENCES public.outbox_events(tenant_id, id),
            CONSTRAINT ck_worker_receipts_lifecycle CHECK (
                updated_at >= received_at
                AND (processing_started_at IS NULL
                     OR processing_started_at BETWEEN received_at AND updated_at)
                AND (completed_at IS NULL
                     OR completed_at BETWEEN processing_started_at AND updated_at)
                AND (rejected_at IS NULL OR rejected_at BETWEEN
                     coalesce(processing_started_at, received_at) AND updated_at)
                AND ((status = 'RECEIVED' AND processing_started_at IS NULL
                      AND completed_at IS NULL AND rejected_at IS NULL)
                  OR (status = 'PROCESSING' AND processing_started_at IS NOT NULL
                      AND completed_at IS NULL AND rejected_at IS NULL)
                  OR (status = 'COMPLETED' AND processing_started_at IS NOT NULL
                      AND completed_at IS NOT NULL AND rejected_at IS NULL)
                  OR (status = 'TERMINAL_REJECTED' AND completed_at IS NULL
                      AND rejected_at IS NOT NULL))
                AND ((status = 'COMPLETED') = (evidence_id IS NOT NULL))
                AND ((status = 'TERMINAL_REJECTED') = (rejection_code IS NOT NULL))
                AND (rejection_code IS NULL OR rejection_code IN
                    ('EVENT_REVOKED', 'EXECUTION_NOT_PERMITTED'))
            )
        )
    """)
    op.execute("""
        CREATE INDEX ix_worker_receipts_tenant_task
            ON public.worker_receipts (tenant_id, task_id, received_at)
    """)
    op.execute("""
        CREATE TABLE public.worker_receipt_evidence (
            tenant_id uuid NOT NULL,
            event_id uuid NOT NULL,
            evidence_id uuid NOT NULL,
            PRIMARY KEY (tenant_id, event_id, evidence_id),
            FOREIGN KEY (tenant_id, event_id) REFERENCES public.outbox_events(tenant_id, id)
        )
    """)
    op.execute("ALTER TABLE public.worker_receipt_evidence ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.worker_receipt_evidence FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY receipt_evidence_tenant ON public.worker_receipt_evidence
        FOR SELECT TO relay_function_owner
        USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
    """)
    op.execute("GRANT SELECT ON public.worker_receipt_evidence TO relay_function_owner")
    op.execute("ALTER TABLE public.worker_receipts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.worker_receipts FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY receipt_tenant ON public.worker_receipts TO relay_function_owner
        USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
        WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
    """)
    op.execute("GRANT SELECT (task_id) ON public.outbox_events TO relay_function_owner")
    op.execute("GRANT SELECT ON public.worker_receipt_tenants TO relay_function_owner")
    op.execute("GRANT SELECT, INSERT, UPDATE ON public.worker_receipts TO relay_function_owner")
    op.execute("SET LOCAL ROLE relay_function_owner")
    op.execute("""
        CREATE FUNCTION relay_api.require_receipt_tenant(p_tenant uuid)
        RETURNS void LANGUAGE plpgsql STABLE
        SET search_path = pg_catalog, pg_temp AS $fn$
        BEGIN
            IF p_tenant IS NULL
               OR p_tenant IS DISTINCT FROM nullif(current_setting('app.tenant_id', true), '')::uuid
               OR NOT EXISTS (
                    SELECT 1 FROM public.worker_receipt_tenants
                    WHERE login_name = session_user AND tenant_id = p_tenant
               ) THEN
                RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'Receipt tenant denied';
            END IF;
        END
        $fn$
    """)
    op.execute("""
        CREATE FUNCTION relay_api.apply_receipt(
            p_tenant uuid, p_event uuid, p_task uuid, p_target text,
            p_worker uuid, p_expected text, p_reason text, p_evidence uuid
        ) RETURNS TABLE (receipt public.worker_receipts, created boolean)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
        DECLARE
            event_status text;
            changed_at timestamptz;
        BEGIN
            PERFORM relay_api.require_receipt_tenant(p_tenant);
            -- 首次登记与变更统一锁定事件，再访问 Receipt，避免与 Relay 反序。
            SELECT e.status INTO event_status FROM public.outbox_events e
            WHERE e.tenant_id = p_tenant AND e.id = p_event AND e.task_id = p_task
              AND e.aggregate_id = p_task AND e.kind = 'task.created'
              AND e.aggregate_type = 'TASK' AND e.schema_version = 1
            FOR UPDATE;
            IF NOT FOUND OR (event_status <> 'PUBLISHED'
                AND NOT relay_api.has_dispatch_proof(p_tenant, p_event)) THEN
                RAISE EXCEPTION USING ERRCODE = 'P3201', MESSAGE = 'Invalid receipt event';
            END IF;
            changed_at := clock_timestamp();
            IF p_target = 'RECEIVED' AND p_expected IS NULL
               AND p_reason IS NULL AND p_evidence IS NULL THEN
                INSERT INTO public.worker_receipts AS r
                    (tenant_id, id, event_id, task_id, status, worker_id, received_at, updated_at)
                VALUES (p_tenant, gen_random_uuid(), p_event, p_task,
                        'RECEIVED', p_worker, changed_at, changed_at)
                ON CONFLICT ON CONSTRAINT uq_worker_receipts_event_id DO NOTHING
                RETURNING r.* INTO receipt;
                created := FOUND;
                IF NOT created THEN
                    SELECT r.* INTO receipt FROM public.worker_receipts r
                    WHERE r.tenant_id = p_tenant AND r.event_id = p_event;
                    IF NOT FOUND THEN
                        RAISE EXCEPTION USING ERRCODE = 'P3204', MESSAGE = 'Receipt conflict';
                    END IF;
                END IF;
            ELSE
                IF NOT coalesce(
                   (p_expected = 'RECEIVED' AND p_target IN ('PROCESSING','TERMINAL_REJECTED'))
                   OR (p_expected = 'PROCESSING'
                       AND p_target IN ('COMPLETED','TERMINAL_REJECTED')), false)
                   OR ((p_target = 'COMPLETED') <> (p_evidence IS NOT NULL))
                   OR ((p_target = 'TERMINAL_REJECTED') <> (p_reason IS NOT NULL)) THEN
                    RAISE EXCEPTION USING ERRCODE = 'P3202', MESSAGE = 'Invalid receipt transition';
                END IF;
                IF p_target = 'COMPLETED' AND NOT EXISTS (
                    SELECT 1 FROM public.worker_receipt_evidence proof
                    WHERE proof.tenant_id = p_tenant AND proof.event_id = p_event
                      AND proof.evidence_id = p_evidence
                ) THEN
                    RAISE EXCEPTION USING ERRCODE = 'P3202', MESSAGE = 'Receipt evidence missing';
                END IF;
                UPDATE public.worker_receipts r
                SET status = p_target, updated_at = greatest(changed_at, r.updated_at),
                    worker_id = CASE WHEN p_expected = 'RECEIVED' THEN p_worker
                                     ELSE r.worker_id END,
                    processing_started_at = CASE WHEN p_target = 'PROCESSING'
                        THEN greatest(changed_at, r.updated_at) ELSE r.processing_started_at END,
                    completed_at = CASE WHEN p_target = 'COMPLETED'
                        THEN greatest(changed_at, r.updated_at) END,
                    rejected_at = CASE WHEN p_target = 'TERMINAL_REJECTED'
                        THEN greatest(changed_at, r.updated_at) END,
                    rejection_code = p_reason, evidence_id = p_evidence
                WHERE r.tenant_id = p_tenant AND r.event_id = p_event AND r.status = p_expected
                  AND (p_expected <> 'PROCESSING' OR r.worker_id = p_worker)
                RETURNING r.* INTO receipt;
                IF NOT FOUND THEN
                    IF NOT EXISTS (SELECT 1 FROM public.worker_receipts r
                        WHERE r.tenant_id = p_tenant AND r.event_id = p_event) THEN
                        RAISE EXCEPTION USING ERRCODE = 'P3203', MESSAGE = 'Receipt missing';
                    END IF;
                    RAISE EXCEPTION USING ERRCODE = 'P3202', MESSAGE = 'Receipt CAS rejected';
                END IF;
                created := false;
            END IF;
            RETURN NEXT;
        END
        $fn$
    """)
    op.execute("""
        CREATE FUNCTION relay_api.read_receipt(p_tenant uuid, p_event uuid, p_id uuid)
        RETURNS SETOF public.worker_receipts LANGUAGE plpgsql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp AS $fn$
        BEGIN
            PERFORM relay_api.require_receipt_tenant(p_tenant);
            RETURN QUERY SELECT r.* FROM public.worker_receipts r
            WHERE r.tenant_id = p_tenant AND
                 ((p_event IS NOT NULL AND r.event_id = p_event AND p_id IS NULL)
                   OR (p_id IS NOT NULL AND r.id = p_id AND p_event IS NULL));
        END
        $fn$
    """)
    op.execute("REVOKE ALL ON FUNCTION relay_api.require_receipt_tenant(uuid) FROM PUBLIC")
    for signature in (_SIGNATURE, _VIEW):
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO worker_receipt_writer")
    op.execute("RESET ROLE")


def downgrade() -> None:
    """回滚会删除回执与登录绑定，执行前需归档。"""
    op.execute("SET LOCAL ROLE relay_function_owner")
    op.execute(f"DROP FUNCTION {_VIEW}")
    op.execute(f"DROP FUNCTION {_SIGNATURE}")
    op.execute("DROP FUNCTION relay_api.require_receipt_tenant(uuid)")
    op.execute("RESET ROLE")
    op.execute("REVOKE SELECT (task_id) ON public.outbox_events FROM relay_function_owner")
    op.execute("DROP TABLE public.worker_receipts")
    op.execute("DROP TABLE public.worker_receipt_evidence")
    op.execute("DROP TABLE public.worker_receipt_tenants")

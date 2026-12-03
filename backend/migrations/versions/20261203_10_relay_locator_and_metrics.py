"""补齐窄跨租户定位接口与 Relay 聚合观测入口。"""

from alembic import op

revision = "20261203_10"
down_revision = "20261203_09"
branch_labels = None
depends_on = None

_OUTBOX_LOOKUP = "tenant_id, id, kind, aggregate_type, aggregate_id, schema_version, status"
_PRIOR_DISPATCH = "relay_api.prior_dispatch(uuid, uuid, uuid, text)"


def upgrade() -> None:
    """唯一定位只返回标识和资格，未部署消费方不影响安全边界。"""
    op.execute("""
        DO $roles$
        DECLARE
            owner_name text;
            service_name text;
        BEGIN
            FOREACH owner_name IN ARRAY ARRAY['relay_function_owner','relay_resolver_owner'] LOOP
                FOREACH service_name IN ARRAY ARRAY[
                    'app_runtime','relay_service','worker_dispatch_service'] LOOP
                    IF pg_has_role(service_name, owner_name, 'MEMBER')
                        OR pg_has_role(service_name, owner_name, 'USAGE')
                        OR pg_has_role(service_name, owner_name, 'SET') THEN
                        RAISE EXCEPTION 'Unsafe dispatch role membership';
                    END IF;
                END LOOP;
            END LOOP;
            IF pg_has_role('worker_dispatch_service', 'app_migrator', 'MEMBER')
                OR pg_has_role('worker_dispatch_service', 'app_migrator', 'USAGE')
                OR pg_has_role('worker_dispatch_service', 'app_migrator', 'SET') THEN
                RAISE EXCEPTION 'Unsafe worker migration role membership';
            END IF;
        END;
        $roles$
    """)
    op.execute("""
        CREATE POLICY outbox_resolver_select ON public.outbox_events
        FOR SELECT TO relay_resolver_owner USING (true)
    """)
    op.execute(f"GRANT SELECT ({_OUTBOX_LOOKUP}) ON public.outbox_events TO relay_resolver_owner")
    op.execute("SET LOCAL ROLE relay_function_owner")
    op.execute("""
        CREATE FUNCTION relay_api.has_dispatch_proof(p_tenant uuid, p_event uuid)
        RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $fn$
            SELECT EXISTS (
                SELECT 1 FROM public.outbox_publish_attempts
                WHERE tenant_id = p_tenant AND event_id = p_event
                  AND publish_started_at IS NOT NULL
                  AND (status = 'STARTED' OR publish_result IN ('PUBLISHED','PUBLISH_UNKNOWN'))
            )
        $fn$
    """)
    op.execute("REVOKE ALL ON FUNCTION relay_api.has_dispatch_proof(uuid, uuid) FROM PUBLIC")
    op.execute("GRANT USAGE ON SCHEMA relay_api TO relay_resolver_owner")
    op.execute(
        "GRANT EXECUTE ON FUNCTION relay_api.has_dispatch_proof(uuid, uuid) TO relay_resolver_owner"
    )
    op.execute("""
        CREATE FUNCTION relay_api.outbox_stats()
        RETURNS TABLE (status text, total bigint, oldest_pending_seconds double precision)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $fn$
            SELECT e.status::text, count(*), CASE WHEN e.status = 'PENDING' THEN
                greatest(0, extract(epoch FROM (statement_timestamp() - min(e.created_at))))::float8
                ELSE NULL END
            FROM public.outbox_events e GROUP BY e.status
        $fn$
    """)
    op.execute("REVOKE ALL ON FUNCTION relay_api.outbox_stats() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION relay_api.outbox_stats() TO relay_service")
    op.execute("""
        CREATE FUNCTION relay_api.prior_dispatch(p_tenant uuid, p_event uuid,
            p_token uuid, p_instance text)
        RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $fn$
            SELECT EXISTS (
                SELECT 1 FROM public.outbox_events e
                JOIN public.outbox_publish_attempts a
                    ON a.tenant_id=e.tenant_id AND a.event_id=e.id
                WHERE e.tenant_id=p_tenant AND e.id=p_event AND e.status='PUBLISHING'
                  AND e.claim_token=p_token AND e.claimed_by=p_instance
                  AND a.claim_token<>p_token AND a.publish_started_at IS NOT NULL
                  AND a.publish_result IN ('PUBLISHED','PUBLISH_UNKNOWN','FAILED_CONFIRMED')
            )
        $fn$
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {_PRIOR_DISPATCH} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_PRIOR_DISPATCH} TO relay_service")
    op.execute("RESET ROLE")
    op.execute("SET LOCAL ROLE relay_resolver_owner")
    op.execute("""
        CREATE FUNCTION dispatch_api.resolve_outbox(p_event uuid)
        RETURNS TABLE (tenant_id uuid, aggregate_id uuid, event_type text,
            aggregate_type text, schema_version integer, eligible boolean)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $fn$
            SELECT e.tenant_id, e.aggregate_id, e.kind::text, e.aggregate_type::text,
                e.schema_version, true
            FROM public.outbox_events e
            WHERE e.id = p_event AND e.kind = 'task.created' AND e.aggregate_type = 'TASK'
              AND e.schema_version = 1
              AND (e.status = 'PUBLISHED' OR relay_api.has_dispatch_proof(e.tenant_id, e.id))
        $fn$
    """)
    op.execute("REVOKE ALL ON FUNCTION dispatch_api.resolve_outbox(uuid) FROM PUBLIC")
    op.execute(
        "GRANT EXECUTE ON FUNCTION dispatch_api.resolve_outbox(uuid) TO worker_dispatch_service"
    )
    op.execute("RESET ROLE")


def downgrade() -> None:
    """撤销读取接口，不删除业务或派发记录。"""
    op.execute("SET LOCAL ROLE relay_resolver_owner")
    op.execute("DROP FUNCTION dispatch_api.resolve_outbox(uuid)")
    op.execute("RESET ROLE")
    op.execute("SET LOCAL ROLE relay_function_owner")
    op.execute(f"DROP FUNCTION {_PRIOR_DISPATCH}")
    op.execute("DROP FUNCTION relay_api.outbox_stats()")
    op.execute("DROP FUNCTION relay_api.has_dispatch_proof(uuid, uuid)")
    op.execute("REVOKE USAGE ON SCHEMA relay_api FROM relay_resolver_owner")
    op.execute("RESET ROLE")
    op.execute(
        f"REVOKE SELECT ({_OUTBOX_LOOKUP}) ON public.outbox_events FROM relay_resolver_owner"
    )
    op.execute("DROP POLICY outbox_resolver_select ON public.outbox_events")

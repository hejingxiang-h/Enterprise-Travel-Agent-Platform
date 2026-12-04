BEGIN;

-- Running upgrade 20261203_17 -> 20261203_18

GRANT SELECT (tenant_id, task_id, login_name) ON public.worker_intent_task_grants TO attempt_function_owner;

CREATE POLICY attempt_api_read ON public.worker_intent_task_grants
            FOR SELECT TO attempt_function_owner USING (tenant_id::text = pg_catalog.current_setting('app.tenant_id', true) AND login_name = session_user);

GRANT SELECT (tenant_id, task_id, id, current_generation, effect_status) ON public.worker_side_effects TO attempt_function_owner;

CREATE POLICY attempt_api_read ON public.worker_side_effects
            FOR SELECT TO attempt_function_owner USING (tenant_id::text = pg_catalog.current_setting('app.tenant_id', true));

GRANT SELECT (tenant_id, ledger_id, generation, permit_id, gateway_id, task_fence, gateway_fence, permit_state, reserved_at, lease_until, dispatch_authorized_at, closed_at, close_reason) ON public.worker_side_effect_attempts TO attempt_function_owner;

CREATE POLICY attempt_api_read ON public.worker_side_effect_attempts
            FOR SELECT TO attempt_function_owner USING (tenant_id::text = pg_catalog.current_setting('app.tenant_id', true));

SET LOCAL ROLE attempt_function_owner;

CREATE FUNCTION attempt_api.read_attempt(p_tenant uuid,p_task uuid,p_ledger uuid,p_permit uuid,p_generation bigint)
            RETURNS SETOF jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER
            SET search_path=pg_catalog,pg_temp AS $fn$
            BEGIN
                IF p_tenant::text IS DISTINCT FROM pg_catalog.current_setting('app.tenant_id',true)
                   OR NOT EXISTS (
                       SELECT 1 FROM public.worker_intent_task_grants g
                       WHERE g.login_name=session_user AND g.tenant_id=p_tenant AND g.task_id=p_task
                   )
                THEN
                    RAISE EXCEPTION USING ERRCODE='42501', MESSAGE='Attempt task scope denied';
                END IF;
                RETURN QUERY
                SELECT pg_catalog.jsonb_build_object('ledger_id', a.ledger_id, 'generation', a.generation, 'permit_id', a.permit_id, 'gateway_id', a.gateway_id, 'task_fence', a.task_fence, 'gateway_fence', a.gateway_fence, 'permit_state', a.permit_state, 'reserved_at', a.reserved_at, 'lease_until', a.lease_until, 'dispatch_authorized_at', a.dispatch_authorized_at, 'closed_at', a.closed_at, 'close_reason', a.close_reason)
                FROM public.worker_side_effects l
                JOIN public.worker_side_effect_attempts a
                  ON a.tenant_id=l.tenant_id AND a.ledger_id=l.id
                WHERE l.tenant_id=p_tenant AND l.task_id=p_task AND l.id=p_ledger
                AND ((p_permit IS NOT NULL AND p_generation IS NULL AND a.permit_id=p_permit)
             OR (p_permit IS NULL AND p_generation IS NOT NULL AND a.generation=p_generation))
                ORDER BY a.generation DESC
                LIMIT 1;
            END
            $fn$;

REVOKE ALL ON FUNCTION attempt_api.read_attempt(uuid,uuid,uuid,uuid,bigint) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION attempt_api.read_attempt(uuid,uuid,uuid,uuid,bigint) TO worker_attempt_reader;

CREATE FUNCTION attempt_api.list_attempts(p_tenant uuid,p_task uuid,p_ledger uuid,p_before bigint,p_state text,p_limit integer)
            RETURNS SETOF jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER
            SET search_path=pg_catalog,pg_temp AS $fn$
            BEGIN
                IF p_tenant::text IS DISTINCT FROM pg_catalog.current_setting('app.tenant_id',true)
                   OR NOT EXISTS (
                       SELECT 1 FROM public.worker_intent_task_grants g
                       WHERE g.login_name=session_user AND g.tenant_id=p_tenant AND g.task_id=p_task
                   )
                THEN
                    RAISE EXCEPTION USING ERRCODE='42501', MESSAGE='Attempt task scope denied';
                END IF;
                RETURN QUERY
                SELECT pg_catalog.jsonb_build_object('ledger_id', a.ledger_id, 'generation', a.generation, 'permit_id', a.permit_id, 'gateway_id', a.gateway_id, 'task_fence', a.task_fence, 'gateway_fence', a.gateway_fence, 'permit_state', a.permit_state, 'reserved_at', a.reserved_at, 'lease_until', a.lease_until, 'dispatch_authorized_at', a.dispatch_authorized_at, 'closed_at', a.closed_at, 'close_reason', a.close_reason)
                FROM public.worker_side_effects l
                JOIN public.worker_side_effect_attempts a
                  ON a.tenant_id=l.tenant_id AND a.ledger_id=l.id
                WHERE l.tenant_id=p_tenant AND l.task_id=p_task AND l.id=p_ledger
                AND (p_before IS NULL OR a.generation < p_before)
           AND (p_state IS NULL OR a.permit_state=p_state)
                ORDER BY a.generation DESC
                LIMIT greatest(1,least(coalesce(p_limit,100),100));
            END
            $fn$;

REVOKE ALL ON FUNCTION attempt_api.list_attempts(uuid,uuid,uuid,bigint,text,integer) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION attempt_api.list_attempts(uuid,uuid,uuid,bigint,text,integer) TO worker_attempt_reader;

CREATE FUNCTION attempt_api.read_current_attempt(p_tenant uuid,p_task uuid,p_ledger uuid)
            RETURNS SETOF jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER
            SET search_path=pg_catalog,pg_temp AS $fn$
            BEGIN
                IF p_tenant::text IS DISTINCT FROM pg_catalog.current_setting('app.tenant_id',true)
                   OR NOT EXISTS (
                       SELECT 1 FROM public.worker_intent_task_grants g
                       WHERE g.login_name=session_user AND g.tenant_id=p_tenant AND g.task_id=p_task
                   )
                THEN
                    RAISE EXCEPTION USING ERRCODE='42501', MESSAGE='Attempt task scope denied';
                END IF;
                RETURN QUERY
                SELECT pg_catalog.jsonb_build_object('ledger_id', a.ledger_id, 'generation', a.generation, 'permit_id', a.permit_id, 'gateway_id', a.gateway_id, 'task_fence', a.task_fence, 'gateway_fence', a.gateway_fence, 'permit_state', a.permit_state, 'reserved_at', a.reserved_at, 'lease_until', a.lease_until, 'dispatch_authorized_at', a.dispatch_authorized_at, 'closed_at', a.closed_at, 'close_reason', a.close_reason)
                FROM public.worker_side_effects l
                JOIN public.worker_side_effect_attempts a
                  ON a.tenant_id=l.tenant_id AND a.ledger_id=l.id
                WHERE l.tenant_id=p_tenant AND l.task_id=p_task AND l.id=p_ledger
                AND a.generation=l.current_generation
           AND a.lease_until > pg_catalog.statement_timestamp()
           AND ((a.permit_state='RESERVED' AND l.effect_status='PENDING')
             OR (a.permit_state='AUTHORIZED' AND l.effect_status='EXECUTING'))
                ORDER BY a.generation DESC
                LIMIT 1;
            END
            $fn$;

REVOKE ALL ON FUNCTION attempt_api.read_current_attempt(uuid,uuid,uuid) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION attempt_api.read_current_attempt(uuid,uuid,uuid) TO worker_attempt_reader;

RESET ROLE;

UPDATE alembic_version SET version_num='20261203_18' WHERE alembic_version.version_num = '20261203_17';

COMMIT;


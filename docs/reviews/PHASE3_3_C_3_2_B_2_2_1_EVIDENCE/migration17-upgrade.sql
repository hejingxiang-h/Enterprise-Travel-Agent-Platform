BEGIN;

-- Running upgrade 20261203_16 -> 20261203_17

GRANT SELECT (tenant_id,id,task_id), UPDATE (status) ON public.outbox_events TO ledger_function_owner;

CREATE POLICY ledger_parent_read ON public.outbox_events
            FOR SELECT TO ledger_function_owner USING (tenant_id = nullif(pg_catalog.current_setting('app.tenant_id',true),'')::uuid);

CREATE POLICY ledger_parent_lock ON public.outbox_events
            FOR UPDATE TO ledger_function_owner USING (tenant_id = nullif(pg_catalog.current_setting('app.tenant_id',true),'')::uuid) WITH CHECK (false);

GRANT SELECT (tenant_id,id,task_id,event_id,status), UPDATE (status) ON public.worker_receipts TO ledger_function_owner;

CREATE POLICY ledger_parent_read ON public.worker_receipts
            FOR SELECT TO ledger_function_owner USING (tenant_id = nullif(pg_catalog.current_setting('app.tenant_id',true),'')::uuid);

CREATE POLICY ledger_parent_lock ON public.worker_receipts
            FOR UPDATE TO ledger_function_owner USING (tenant_id = nullif(pg_catalog.current_setting('app.tenant_id',true),'')::uuid) WITH CHECK (false);

GRANT SELECT (tenant_id,id,status,cancel_requested), UPDATE (status) ON public.agent_tasks TO ledger_function_owner;

CREATE POLICY ledger_parent_read ON public.agent_tasks
            FOR SELECT TO ledger_function_owner USING (tenant_id = nullif(pg_catalog.current_setting('app.tenant_id',true),'')::uuid);

CREATE POLICY ledger_parent_lock ON public.agent_tasks
            FOR UPDATE TO ledger_function_owner USING (tenant_id = nullif(pg_catalog.current_setting('app.tenant_id',true),'')::uuid) WITH CHECK (false);

GRANT SELECT (tenant_id,task_id,origin_event_id,operation_id,registry_id,operation_type,operation_scope,key_version,request_fingerprint,parameter_contract_version,parameter_snapshot_version), UPDATE (registry_id) ON public.worker_operation_intents TO ledger_function_owner;

CREATE POLICY ledger_parent_read ON public.worker_operation_intents
            FOR SELECT TO ledger_function_owner USING (tenant_id = nullif(pg_catalog.current_setting('app.tenant_id',true),'')::uuid);

CREATE POLICY ledger_parent_lock ON public.worker_operation_intents
            FOR UPDATE TO ledger_function_owner USING (tenant_id = nullif(pg_catalog.current_setting('app.tenant_id',true),'')::uuid) WITH CHECK (false);

GRANT SELECT (tenant_id,id,owner_task_id,owner_event_id,key_digest,retired_at,expires_at,operation_type,operation_scope,key_version), UPDATE (retired_at) ON public.worker_idempotency_keys TO ledger_function_owner;

CREATE POLICY ledger_parent_read ON public.worker_idempotency_keys
            FOR SELECT TO ledger_function_owner USING (tenant_id = nullif(pg_catalog.current_setting('app.tenant_id',true),'')::uuid);

CREATE POLICY ledger_parent_lock ON public.worker_idempotency_keys
            FOR UPDATE TO ledger_function_owner USING (tenant_id = nullif(pg_catalog.current_setting('app.tenant_id',true),'')::uuid) WITH CHECK (false);

CREATE POLICY ledger_task_binding ON public.worker_intent_task_grants
        FOR SELECT TO ledger_function_owner USING (login_name = session_user AND tenant_id = nullif(pg_catalog.current_setting('app.tenant_id',true),'')::uuid);

GRANT SELECT ON public.worker_intent_task_grants TO ledger_function_owner;

CREATE POLICY ledger_row_read ON public.worker_side_effects
        FOR SELECT TO ledger_function_owner USING (tenant_id = nullif(pg_catalog.current_setting('app.tenant_id',true),'')::uuid);

CREATE POLICY ledger_row_create ON public.worker_side_effects
        FOR INSERT TO ledger_function_owner
        WITH CHECK (tenant_id = nullif(pg_catalog.current_setting('app.tenant_id',true),'')::uuid AND effect_status='PENDING' AND version=1 AND current_generation=0);

CREATE POLICY ledger_initial_audit ON public.worker_side_effect_events
        FOR INSERT TO ledger_function_owner
        WITH CHECK (tenant_id = nullif(pg_catalog.current_setting('app.tenant_id',true),'')::uuid AND sequence=1 AND generation IS NULL AND previous_status IS NULL
                    AND new_status='PENDING' AND event_type='CREATED');

GRANT SELECT, INSERT ON public.worker_side_effects TO ledger_function_owner;

GRANT INSERT ON public.worker_side_effect_events TO ledger_function_owner;

SET LOCAL ROLE ledger_function_owner;

CREATE FUNCTION ledger_api.require_task(p_tenant uuid, p_task uuid)
        RETURNS void LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $fn$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM public.worker_intent_task_grants g
                WHERE g.login_name=session_user AND g.tenant_id=p_tenant AND g.task_id=p_task
            ) THEN
                RAISE EXCEPTION USING ERRCODE='42501', MESSAGE='Ledger task scope denied';
            END IF;
        END
        $fn$;

CREATE FUNCTION ledger_api.summary(r public.worker_side_effects) RETURNS jsonb
        LANGUAGE sql SET search_path=pg_catalog,pg_temp AS $fn$
            SELECT jsonb_build_object('id',r.id,'task_id',r.task_id,'event_id',r.event_id,
                'operation_id',r.operation_id,'registry_id',r.idempotency_key_id,
                'effect_type',r.effect_type,'provider',r.provider,'effect_status',r.effect_status,
                'version',r.version,'current_generation',r.current_generation,
                'created_at',r.created_at)
        $fn$;

CREATE FUNCTION ledger_api.create_or_read_ledger(
            p_tenant uuid,p_task uuid,p_event uuid,p_receipt uuid,p_operation uuid,p_registry uuid,
            p_fingerprint bytea,p_contract text,p_snapshot bigint,p_details jsonb
        ) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog,pg_temp AS $fn$
        DECLARE
            intent record;
            registration record;
            ledger public.worker_side_effects;
            receipt_status text;
            task_status text;
            task_cancelled boolean;
            derived_digest bytea;
        BEGIN
            PERFORM ledger_api.require_task(p_tenant,p_task);
            -- 父 FK 锁提前按既定顺序取得，事务不调用其他服务。
            PERFORM 1 FROM public.outbox_events o WHERE o.tenant_id=p_tenant
                AND o.task_id=p_task AND o.id=p_event FOR KEY SHARE;
            IF NOT FOUND THEN
                RAISE EXCEPTION USING ERRCODE='P3701', MESSAGE='Ledger origin unavailable';
            END IF;
            SELECT r.status INTO receipt_status FROM public.worker_receipts r
                WHERE r.tenant_id=p_tenant AND r.task_id=p_task AND r.event_id=p_event
                  AND r.id=p_receipt FOR SHARE;
            IF NOT FOUND THEN
                RAISE EXCEPTION USING ERRCODE='P3701', MESSAGE='Ledger receipt unavailable';
            END IF;
            SELECT t.status,t.cancel_requested INTO task_status,task_cancelled
                FROM public.agent_tasks t WHERE t.tenant_id=p_tenant AND t.id=p_task
                FOR NO KEY UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION USING ERRCODE='P3701', MESSAGE='Ledger task unavailable';
            END IF;
            SELECT i.registry_id,i.request_fingerprint,i.parameter_contract_version,
                   i.parameter_snapshot_version,i.operation_type,i.operation_scope,i.key_version
            INTO intent FROM public.worker_operation_intents i
                WHERE i.tenant_id=p_tenant AND i.task_id=p_task AND i.origin_event_id=p_event
                  AND i.operation_id=p_operation FOR SHARE;
            IF NOT FOUND OR p_registry IS NULL OR intent.registry_id IS DISTINCT FROM p_registry
            THEN
                RAISE EXCEPTION USING ERRCODE='P3701', MESSAGE='Ledger intent binding unavailable';
            END IF;
            IF intent.request_fingerprint IS DISTINCT FROM p_fingerprint
               OR intent.parameter_contract_version IS DISTINCT FROM p_contract
               OR intent.parameter_snapshot_version IS DISTINCT FROM p_snapshot
            THEN
                RAISE EXCEPTION USING ERRCODE='P3702', MESSAGE='Ledger request proof mismatch';
            END IF;
            -- 已持久的绑定来自 Migration 16，其受限接口已分别验证两套 HMAC。
            -- 这里重建 Registry 摘要并确认其身份，允许两条记录使用不同历史密钥版本。
            derived_digest := sha256(convert_to(
                'v1:' || encode(sha256(convert_to('travel-operation:1:' || p_tenant::text
                    || ':' || intent.operation_type || ':' || intent.operation_scope
                    || ':' || p_operation::text, 'UTF8')), 'hex'), 'UTF8'));
            SELECT r.key_digest,r.retired_at,r.expires_at,r.operation_type,r.operation_scope,
                   r.key_version INTO registration
            FROM public.worker_idempotency_keys r WHERE r.tenant_id=p_tenant
              AND r.owner_task_id=p_task AND r.owner_event_id=p_event AND r.id=p_registry FOR SHARE;
            IF NOT FOUND OR intent.key_version <> 1
               OR registration.key_version <> intent.key_version
               OR registration.key_digest IS DISTINCT FROM derived_digest
               OR registration.operation_type <> intent.operation_type
               OR registration.operation_scope <> intent.operation_scope
            THEN
                RAISE EXCEPTION USING ERRCODE='P3701', MESSAGE='Ledger Registry unavailable';
            END IF;
            SELECT l.* INTO ledger FROM public.worker_side_effects l
                WHERE l.tenant_id=p_tenant AND l.idempotency_key_id=p_registry;
            IF NOT FOUND THEN
                IF registration.retired_at IS NOT NULL
                   OR registration.expires_at <= clock_timestamp()
                   OR task_cancelled OR task_status NOT IN ('PENDING','RUNNING')
                   OR receipt_status NOT IN ('RECEIVED','PROCESSING')
                THEN
                    RAISE EXCEPTION USING ERRCODE='P3701', MESSAGE='Ledger creation unavailable';
                END IF;
                INSERT INTO public.worker_side_effects AS l (
                    tenant_id,id,task_id,event_id,receipt_id,operation_id,idempotency_key_id,
                    effect_type,provider,provider_account_ref,connector_version,
                    provider_contract_version
                ) VALUES (
                    p_tenant,gen_random_uuid(),p_task,p_event,p_receipt,p_operation,p_registry,
                    p_details->>'effect_type',p_details->>'provider',p_details->>'provider_account',
                    p_details->>'connector_version',p_details->>'provider_contract_version'
                ) ON CONFLICT ON CONSTRAINT uq_side_effects_registry DO NOTHING
                RETURNING l.* INTO ledger;
                IF FOUND THEN
                    INSERT INTO public.worker_side_effect_events
                        (tenant_id,ledger_id,sequence,new_status,event_type,actor_role,observed_at)
                    VALUES (p_tenant,ledger.id,1,'PENDING','CREATED','LEDGER_REGISTRATION',now());
                ELSE
                    SELECT l.* INTO STRICT ledger FROM public.worker_side_effects l
                    WHERE l.tenant_id=p_tenant AND l.idempotency_key_id=p_registry;
                END IF;
            END IF;
            IF ROW(ledger.task_id,ledger.event_id,ledger.receipt_id,ledger.operation_id,
                   ledger.idempotency_key_id,ledger.effect_type,ledger.provider,
                   ledger.provider_account_ref,ledger.connector_version,
                   ledger.provider_contract_version,ledger.parent_id)
               IS DISTINCT FROM ROW(p_task,p_event,p_receipt,p_operation,p_registry,
                   p_details->>'effect_type',p_details->>'provider',p_details->>'provider_account',
                   p_details->>'connector_version',p_details->>'provider_contract_version',
                   NULL::uuid)
            THEN
                RAISE EXCEPTION USING ERRCODE='P3701', MESSAGE='Ledger identity mismatch';
            END IF;
            RETURN ledger_api.summary(ledger);
        END
        $fn$;

CREATE FUNCTION ledger_api.read_ledger(
            p_tenant uuid,p_task uuid,p_id uuid,p_operation uuid,p_event uuid,p_registry uuid,
            p_status text,p_limit integer
        ) RETURNS SETOF jsonb LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog,pg_temp AS $fn$
        BEGIN
            PERFORM ledger_api.require_task(p_tenant,p_task);
            RETURN QUERY SELECT ledger_api.summary(l) FROM public.worker_side_effects l
            WHERE l.tenant_id=p_tenant AND l.task_id=p_task
              AND (p_id IS NULL OR l.id=p_id)
              AND (p_operation IS NULL OR l.operation_id=p_operation)
              AND (p_event IS NULL OR l.event_id=p_event)
              AND (p_registry IS NULL OR l.idempotency_key_id=p_registry)
              AND (p_status IS NULL OR l.effect_status=p_status)
            ORDER BY l.created_at,l.id LIMIT greatest(1,least(coalesce(p_limit,1),100));
        END
        $fn$;

REVOKE ALL ON FUNCTION ledger_api.require_task(uuid,uuid) FROM PUBLIC;

REVOKE ALL ON FUNCTION ledger_api.summary(public.worker_side_effects) FROM PUBLIC;

REVOKE ALL ON FUNCTION ledger_api.create_or_read_ledger(uuid,uuid,uuid,uuid,uuid,uuid,bytea,text,bigint,jsonb) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION ledger_api.create_or_read_ledger(uuid,uuid,uuid,uuid,uuid,uuid,bytea,text,bigint,jsonb) TO worker_ledger_writer;

REVOKE ALL ON FUNCTION ledger_api.read_ledger(uuid,uuid,uuid,uuid,uuid,uuid,text,integer) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION ledger_api.read_ledger(uuid,uuid,uuid,uuid,uuid,uuid,text,integer) TO worker_ledger_writer;

RESET ROLE;

UPDATE alembic_version SET version_num='20261203_17' WHERE alembic_version.version_num = '20261203_16';

COMMIT;


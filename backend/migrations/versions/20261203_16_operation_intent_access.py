"""为意图仓储提供独立受限入口，保留已验收台账结构。"""

from alembic import op

revision = "20261203_16"
down_revision = "20261203_15"
branch_labels = None
depends_on = None

_SIGNATURES = (
    "ensure_intent(uuid,uuid,uuid,text,bigint,jsonb,bytea,smallint,smallint,uuid)",
    "find_intent(uuid,uuid,uuid,text,bigint)",
    "registry_versions(uuid,uuid,uuid,uuid,bytea)",
    "bind_registry(uuid,uuid,uuid,uuid,bytea,bytea,bytea,smallint,smallint)",
)
_PARENTS = (
    ("outbox_events", "(tenant_id, id, task_id)", "status"),
    ("agent_tasks", "(tenant_id, id)", "status"),
    ("worker_idempotency_keys", "", "retired_at"),
)
_SCOPE = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    """运行账号只取得限定 Task 的函数调用权限。"""
    op.execute("""
        CREATE TABLE public.worker_intent_task_grants (
            login_name name NOT NULL,
            tenant_id uuid NOT NULL,
            task_id uuid NOT NULL,
            PRIMARY KEY (login_name, tenant_id, task_id),
            FOREIGN KEY (tenant_id, task_id) REFERENCES public.agent_tasks(tenant_id, id)
                ON DELETE RESTRICT
        )
    """)
    op.execute("ALTER TABLE public.worker_intent_task_grants ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.worker_intent_task_grants FORCE ROW LEVEL SECURITY")
    op.execute(f"""
        CREATE POLICY intent_actor_grant ON public.worker_intent_task_grants
        FOR SELECT TO intent_function_owner USING (login_name = session_user AND {_SCOPE})
    """)
    op.execute("GRANT SELECT ON public.worker_intent_task_grants TO intent_function_owner")
    for table, columns, lock_column in _PARENTS:
        op.execute(
            f"GRANT SELECT {columns}, UPDATE ({lock_column}) "
            f"ON public.{table} TO intent_function_owner"
        )
        op.execute(f"""
            CREATE POLICY intent_parent_read ON public.{table}
            FOR SELECT TO intent_function_owner USING ({_SCOPE})
        """)
        # PostgreSQL 取行锁要求 UPDATE 权限。false 写入检查限制此策略仅用于行锁。
        op.execute(f"""
            CREATE POLICY intent_parent_lock ON public.{table}
            FOR UPDATE TO intent_function_owner USING ({_SCOPE}) WITH CHECK (false)
        """)
    op.execute(f"""
        CREATE POLICY intent_repository_scope ON public.worker_operation_intents
        TO intent_function_owner USING ({_SCOPE}) WITH CHECK ({_SCOPE})
    """)
    op.execute("""
        GRANT SELECT, INSERT, UPDATE (registry_id)
        ON public.worker_operation_intents TO intent_function_owner
    """)
    op.execute("SET LOCAL ROLE intent_function_owner")
    op.execute("""
        CREATE FUNCTION intent_api.require_task(p_tenant uuid, p_task uuid)
        RETURNS void LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $fn$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM public.worker_intent_task_grants
                WHERE login_name=session_user AND tenant_id=p_tenant AND task_id=p_task
            ) THEN
                RAISE EXCEPTION USING ERRCODE='42501', MESSAGE='Intent task scope denied';
            END IF;
        END
        $fn$
    """)
    op.execute("""
        CREATE FUNCTION intent_api.ensure_intent(
            p_tenant uuid, p_task uuid, p_event uuid, p_slot text, p_revision bigint,
            p_details jsonb, p_digest bytea, p_alg smallint, p_key smallint, p_previous uuid
        ) RETURNS TABLE(intent public.worker_operation_intents, created boolean)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $fn$
        DECLARE head public.worker_operation_intents;
        BEGIN
            PERFORM intent_api.require_task(p_tenant,p_task);
            PERFORM 1 FROM public.outbox_events e
                WHERE e.tenant_id=p_tenant AND e.id=p_event AND e.task_id=p_task FOR KEY SHARE;
            IF NOT FOUND THEN
                RAISE EXCEPTION USING ERRCODE='42501', MESSAGE='Intent origin unavailable';
            END IF;
            PERFORM 1 FROM public.agent_tasks t
                WHERE t.tenant_id=p_tenant AND t.id=p_task FOR NO KEY UPDATE;
            SELECT i.* INTO intent FROM public.worker_operation_intents i
            WHERE i.tenant_id=p_tenant AND i.task_id=p_task AND i.action_slot=p_slot
                AND i.intent_revision=p_revision;
            IF FOUND THEN
                created := false;
                RETURN NEXT;
                RETURN;
            END IF;
            SELECT i.* INTO head FROM public.worker_operation_intents i
            WHERE i.tenant_id=p_tenant AND i.task_id=p_task AND i.action_slot=p_slot
            ORDER BY i.intent_revision DESC LIMIT 1;
            IF (NOT FOUND AND (p_revision <> 1 OR p_previous IS NOT NULL))
                OR (FOUND AND (p_revision <> head.intent_revision+1
                    OR p_previous IS DISTINCT FROM head.operation_id))
            THEN
                RAISE EXCEPTION USING ERRCODE='P3601', MESSAGE='Intent revision conflict';
            END IF;
            INSERT INTO public.worker_operation_intents AS i
                (tenant_id,operation_id,task_id,origin_event_id,action_slot,intent_revision,
                 operation_type,operation_scope,key_version,parameter_contract_version,
                 parameter_snapshot_ref,authorization_ref,parameter_snapshot_version,
                 request_fingerprint,fingerprint_version,fingerprint_key_version,
                 supersedes_operation_id)
            VALUES
                (p_tenant,gen_random_uuid(),p_task,p_event,p_slot,p_revision,
                 p_details->>'kind',p_details->>'scope',1,p_details->>'contract_version',
                 p_details->>'snapshot_ref',p_details->>'authorization_ref',
                 (p_details->>'snapshot_version')::bigint,p_digest,p_alg,p_key,p_previous)
            ON CONFLICT ON CONSTRAINT uq_operation_intents_slot_revision DO NOTHING
            RETURNING i.* INTO intent;
            created := FOUND;
            IF NOT created THEN
                SELECT i.* INTO STRICT intent FROM public.worker_operation_intents i
                WHERE i.tenant_id=p_tenant AND i.task_id=p_task AND i.action_slot=p_slot
                  AND i.intent_revision=p_revision;
            END IF;
            RETURN NEXT;
        END
        $fn$
    """)
    op.execute("""
        CREATE FUNCTION intent_api.find_intent(
            p_tenant uuid, p_task uuid, p_operation uuid, p_slot text, p_revision bigint
        ) RETURNS SETOF public.worker_operation_intents
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $fn$
        BEGIN
            PERFORM intent_api.require_task(p_tenant,p_task);
            RETURN QUERY SELECT i.* FROM public.worker_operation_intents i
            WHERE i.tenant_id=p_tenant AND i.task_id=p_task
              AND ((p_operation IS NOT NULL AND i.operation_id=p_operation)
                OR (p_operation IS NULL AND i.action_slot=p_slot AND i.intent_revision=p_revision));
        END
        $fn$
    """)
    op.execute("""
        CREATE FUNCTION intent_api.registry_versions(
            p_tenant uuid, p_task uuid, p_event uuid, p_registry uuid, p_key_digest bytea
        ) RETURNS TABLE(algorithm smallint, key_version smallint)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $fn$
        BEGIN
            PERFORM intent_api.require_task(p_tenant,p_task);
            RETURN QUERY SELECT r.fingerprint_version,r.fingerprint_key_version
            FROM public.worker_idempotency_keys r
            WHERE r.tenant_id=p_tenant AND r.owner_task_id=p_task AND r.owner_event_id=p_event
              AND r.id=p_registry AND r.key_digest=p_key_digest;
        END
        $fn$
    """)
    op.execute("""
        CREATE FUNCTION intent_api.bind_registry(
            p_tenant uuid, p_task uuid, p_operation uuid, p_registry uuid, p_key_digest bytea,
            p_intent_proof bytea, p_registry_proof bytea, p_algorithm smallint, p_key smallint
        ) RETURNS SETOF public.worker_operation_intents
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $fn$
        DECLARE
            target public.worker_operation_intents;
            candidate public.worker_idempotency_keys;
        BEGIN
            PERFORM intent_api.require_task(p_tenant,p_task);
            SELECT i.* INTO target FROM public.worker_operation_intents i
            WHERE i.tenant_id=p_tenant AND i.task_id=p_task AND i.operation_id=p_operation
            FOR NO KEY UPDATE;
            IF NOT FOUND OR p_registry IS NULL
                OR (target.registry_id IS NOT NULL AND target.registry_id <> p_registry)
            THEN
                RAISE EXCEPTION USING ERRCODE='P3602', MESSAGE='Intent binding conflict';
            END IF;
            -- 绑定必须属于原操作，不允许调用者选择同来源的其他 key_digest。
            IF p_key_digest IS DISTINCT FROM sha256(convert_to(
                'v1:' || encode(sha256(convert_to(
                    'travel-operation:1:' || p_tenant::text || ':' || target.operation_type
                    || ':' || target.operation_scope || ':' || target.operation_id::text,
                    'UTF8')), 'hex'), 'UTF8'))
            THEN
                RAISE EXCEPTION USING ERRCODE='P3602', MESSAGE='Intent key mismatch';
            END IF;
            SELECT r.* INTO candidate FROM public.worker_idempotency_keys r
            WHERE r.tenant_id=p_tenant AND r.owner_task_id=p_task
              AND r.owner_event_id=target.origin_event_id AND r.id=p_registry FOR SHARE;
            IF NOT FOUND OR candidate.key_digest IS DISTINCT FROM p_key_digest
                OR candidate.operation_type <> target.operation_type
                OR candidate.operation_scope <> target.operation_scope
                OR candidate.key_version <> target.key_version
                OR candidate.retired_at IS NOT NULL OR candidate.expires_at <= clock_timestamp()
            THEN
                RAISE EXCEPTION USING ERRCODE='P3602', MESSAGE='Registry unavailable for intent';
            END IF;
            IF target.request_fingerprint IS DISTINCT FROM p_intent_proof
                OR candidate.request_fingerprint IS DISTINCT FROM p_registry_proof
                OR candidate.fingerprint_version IS DISTINCT FROM p_algorithm
                OR candidate.fingerprint_key_version IS DISTINCT FROM p_key
            THEN
                RAISE EXCEPTION USING ERRCODE='P3603', MESSAGE='Intent fingerprint conflict';
            END IF;
            IF target.registry_id IS NULL THEN
                UPDATE public.worker_operation_intents i SET registry_id=p_registry
                WHERE i.tenant_id=p_tenant AND i.operation_id=p_operation
                RETURNING i.* INTO target;
            END IF;
            RETURN NEXT target;
        END
        $fn$
    """)
    op.execute("REVOKE ALL ON FUNCTION intent_api.require_task(uuid,uuid) FROM PUBLIC")
    for signature in _SIGNATURES:
        op.execute(f"REVOKE ALL ON FUNCTION intent_api.{signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION intent_api.{signature} TO worker_intent_writer")
    op.execute("RESET ROLE")


def downgrade() -> None:
    """撤销仓储权限，保留业务意图区及历史绑定。"""
    op.execute("SET LOCAL ROLE intent_function_owner")
    for signature in reversed(_SIGNATURES):
        op.execute(f"DROP FUNCTION intent_api.{signature}")
    op.execute("DROP FUNCTION intent_api.require_task(uuid,uuid)")
    op.execute("RESET ROLE")
    for table, columns, lock_column in _PARENTS:
        op.execute(f"DROP POLICY intent_parent_lock ON public.{table}")
        op.execute(f"DROP POLICY intent_parent_read ON public.{table}")
        op.execute(
            f"REVOKE SELECT {columns}, UPDATE ({lock_column}) "
            f"ON public.{table} FROM intent_function_owner"
        )
    op.execute("DROP POLICY intent_repository_scope ON public.worker_operation_intents")
    op.execute("""
        REVOKE SELECT, INSERT, UPDATE (registry_id)
        ON public.worker_operation_intents FROM intent_function_owner
    """)
    op.execute("DROP TABLE public.worker_intent_task_grants")

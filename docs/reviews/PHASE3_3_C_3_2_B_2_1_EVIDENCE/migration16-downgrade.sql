BEGIN;

-- Running downgrade 20261203_16 -> 20261203_15

SET LOCAL ROLE intent_function_owner;

DROP FUNCTION intent_api.bind_registry(uuid,uuid,uuid,uuid,bytea,bytea,bytea,smallint,smallint);

DROP FUNCTION intent_api.registry_versions(uuid,uuid,uuid,uuid,bytea);

DROP FUNCTION intent_api.find_intent(uuid,uuid,uuid,text,bigint);

DROP FUNCTION intent_api.ensure_intent(uuid,uuid,uuid,text,bigint,jsonb,bytea,smallint,smallint,uuid);

DROP FUNCTION intent_api.require_task(uuid,uuid);

RESET ROLE;

DROP POLICY intent_parent_lock ON public.outbox_events;

DROP POLICY intent_parent_read ON public.outbox_events;

REVOKE SELECT (tenant_id, id, task_id), UPDATE (status) ON public.outbox_events FROM intent_function_owner;

DROP POLICY intent_parent_lock ON public.agent_tasks;

DROP POLICY intent_parent_read ON public.agent_tasks;

REVOKE SELECT (tenant_id, id), UPDATE (status) ON public.agent_tasks FROM intent_function_owner;

DROP POLICY intent_parent_lock ON public.worker_idempotency_keys;

DROP POLICY intent_parent_read ON public.worker_idempotency_keys;

REVOKE SELECT , UPDATE (retired_at) ON public.worker_idempotency_keys FROM intent_function_owner;

DROP POLICY intent_repository_scope ON public.worker_operation_intents;

REVOKE SELECT, INSERT, UPDATE (registry_id)
        ON public.worker_operation_intents FROM intent_function_owner;

DROP TABLE public.worker_intent_task_grants;

UPDATE alembic_version SET version_num='20261203_15' WHERE alembic_version.version_num = '20261203_16';

COMMIT;


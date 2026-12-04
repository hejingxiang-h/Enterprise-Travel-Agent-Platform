BEGIN;

-- Running downgrade 20261203_17 -> 20261203_16

SET LOCAL ROLE ledger_function_owner;

DROP FUNCTION ledger_api.read_ledger(uuid,uuid,uuid,uuid,uuid,uuid,text,integer);

DROP FUNCTION ledger_api.create_or_read_ledger(uuid,uuid,uuid,uuid,uuid,uuid,bytea,text,bigint,jsonb);

DROP FUNCTION ledger_api.summary(public.worker_side_effects);

DROP FUNCTION ledger_api.require_task(uuid,uuid);

RESET ROLE;

DROP POLICY ledger_initial_audit ON public.worker_side_effect_events;

DROP POLICY ledger_row_create ON public.worker_side_effects;

DROP POLICY ledger_row_read ON public.worker_side_effects;

DROP POLICY ledger_task_binding ON public.worker_intent_task_grants;

REVOKE SELECT ON public.worker_intent_task_grants FROM ledger_function_owner;

REVOKE SELECT, INSERT ON public.worker_side_effects FROM ledger_function_owner;

REVOKE INSERT ON public.worker_side_effect_events FROM ledger_function_owner;

DROP POLICY ledger_parent_lock ON public.worker_idempotency_keys;

DROP POLICY ledger_parent_read ON public.worker_idempotency_keys;

REVOKE SELECT (tenant_id,id,owner_task_id,owner_event_id,key_digest,retired_at,expires_at,operation_type,operation_scope,key_version), UPDATE (retired_at) ON public.worker_idempotency_keys FROM ledger_function_owner;

DROP POLICY ledger_parent_lock ON public.worker_operation_intents;

DROP POLICY ledger_parent_read ON public.worker_operation_intents;

REVOKE SELECT (tenant_id,task_id,origin_event_id,operation_id,registry_id,operation_type,operation_scope,key_version,request_fingerprint,parameter_contract_version,parameter_snapshot_version), UPDATE (registry_id) ON public.worker_operation_intents FROM ledger_function_owner;

DROP POLICY ledger_parent_lock ON public.agent_tasks;

DROP POLICY ledger_parent_read ON public.agent_tasks;

REVOKE SELECT (tenant_id,id,status,cancel_requested), UPDATE (status) ON public.agent_tasks FROM ledger_function_owner;

DROP POLICY ledger_parent_lock ON public.worker_receipts;

DROP POLICY ledger_parent_read ON public.worker_receipts;

REVOKE SELECT (tenant_id,id,task_id,event_id,status), UPDATE (status) ON public.worker_receipts FROM ledger_function_owner;

DROP POLICY ledger_parent_lock ON public.outbox_events;

DROP POLICY ledger_parent_read ON public.outbox_events;

REVOKE SELECT (tenant_id,id,task_id), UPDATE (status) ON public.outbox_events FROM ledger_function_owner;

UPDATE alembic_version SET version_num='20261203_16' WHERE alembic_version.version_num = '20261203_17';

COMMIT;


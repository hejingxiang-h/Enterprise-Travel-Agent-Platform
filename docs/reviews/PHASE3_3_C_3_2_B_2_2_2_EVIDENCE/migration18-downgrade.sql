BEGIN;

-- Running downgrade 20261203_18 -> 20261203_17

SET LOCAL ROLE attempt_function_owner;

DROP FUNCTION attempt_api.read_attempt(uuid,uuid,uuid,uuid,bigint);

DROP FUNCTION attempt_api.list_attempts(uuid,uuid,uuid,bigint,text,integer);

DROP FUNCTION attempt_api.read_current_attempt(uuid,uuid,uuid);

RESET ROLE;

DROP POLICY attempt_api_read ON public.worker_side_effect_attempts;

REVOKE SELECT (tenant_id, ledger_id, generation, permit_id, gateway_id, task_fence, gateway_fence, permit_state, reserved_at, lease_until, dispatch_authorized_at, closed_at, close_reason) ON public.worker_side_effect_attempts FROM attempt_function_owner;

DROP POLICY attempt_api_read ON public.worker_side_effects;

REVOKE SELECT (tenant_id, task_id, id, current_generation, effect_status) ON public.worker_side_effects FROM attempt_function_owner;

DROP POLICY attempt_api_read ON public.worker_intent_task_grants;

REVOKE SELECT (tenant_id, task_id, login_name) ON public.worker_intent_task_grants FROM attempt_function_owner;

UPDATE alembic_version SET version_num='20261203_17' WHERE alembic_version.version_num = '20261203_18';

COMMIT;


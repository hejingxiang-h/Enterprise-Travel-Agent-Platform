BEGIN;

-- Running downgrade 20261203_15 -> 20261203_14

LOCK TABLE public.outbox_events IN ACCESS EXCLUSIVE MODE;

LOCK TABLE public.worker_receipts IN ACCESS EXCLUSIVE MODE;

LOCK TABLE public.worker_idempotency_keys IN ACCESS EXCLUSIVE MODE;

LOCK TABLE public.worker_operation_intents IN ACCESS EXCLUSIVE MODE;

LOCK TABLE public.worker_side_effects IN ACCESS EXCLUSIVE MODE;

LOCK TABLE public.worker_gateway_principals IN ACCESS EXCLUSIVE MODE;

LOCK TABLE public.worker_gateway_leases IN ACCESS EXCLUSIVE MODE;

LOCK TABLE public.worker_side_effect_attempts IN ACCESS EXCLUSIVE MODE;

LOCK TABLE public.worker_side_effect_events IN ACCESS EXCLUSIVE MODE;

CREATE POLICY ledger_m15_preflight ON public.worker_operation_intents FOR SELECT TO CURRENT_USER USING (true);

DO $guard$
            BEGIN
                IF EXISTS (SELECT 1 FROM public.worker_operation_intents) THEN
                    RAISE EXCEPTION USING ERRCODE='55000',
                        MESSAGE='Migration 15 downgrade blocked by nonempty worker_operation_intents';
                END IF;
            END
            $guard$;

CREATE POLICY ledger_m15_preflight ON public.worker_side_effects FOR SELECT TO CURRENT_USER USING (true);

DO $guard$
            BEGIN
                IF EXISTS (SELECT 1 FROM public.worker_side_effects) THEN
                    RAISE EXCEPTION USING ERRCODE='55000',
                        MESSAGE='Migration 15 downgrade blocked by nonempty worker_side_effects';
                END IF;
            END
            $guard$;

CREATE POLICY ledger_m15_preflight ON public.worker_gateway_principals FOR SELECT TO CURRENT_USER USING (true);

DO $guard$
            BEGIN
                IF EXISTS (SELECT 1 FROM public.worker_gateway_principals) THEN
                    RAISE EXCEPTION USING ERRCODE='55000',
                        MESSAGE='Migration 15 downgrade blocked by nonempty worker_gateway_principals';
                END IF;
            END
            $guard$;

CREATE POLICY ledger_m15_preflight ON public.worker_gateway_leases FOR SELECT TO CURRENT_USER USING (true);

DO $guard$
            BEGIN
                IF EXISTS (SELECT 1 FROM public.worker_gateway_leases) THEN
                    RAISE EXCEPTION USING ERRCODE='55000',
                        MESSAGE='Migration 15 downgrade blocked by nonempty worker_gateway_leases';
                END IF;
            END
            $guard$;

CREATE POLICY ledger_m15_preflight ON public.worker_side_effect_attempts FOR SELECT TO CURRENT_USER USING (true);

DO $guard$
            BEGIN
                IF EXISTS (SELECT 1 FROM public.worker_side_effect_attempts) THEN
                    RAISE EXCEPTION USING ERRCODE='55000',
                        MESSAGE='Migration 15 downgrade blocked by nonempty worker_side_effect_attempts';
                END IF;
            END
            $guard$;

CREATE POLICY ledger_m15_preflight ON public.worker_side_effect_events FOR SELECT TO CURRENT_USER USING (true);

DO $guard$
            BEGIN
                IF EXISTS (SELECT 1 FROM public.worker_side_effect_events) THEN
                    RAISE EXCEPTION USING ERRCODE='55000',
                        MESSAGE='Migration 15 downgrade blocked by nonempty worker_side_effect_events';
                END IF;
            END
            $guard$;

DROP TABLE public.worker_side_effect_events;

DROP TABLE public.worker_side_effect_attempts;

DROP TABLE public.worker_gateway_leases;

DROP TABLE public.worker_gateway_principals;

DROP TABLE public.worker_side_effects;

DROP TABLE public.worker_operation_intents;

ALTER TABLE public.worker_idempotency_keys DROP CONSTRAINT fk_worker_idem_outbox_task;

ALTER TABLE public.worker_receipts DROP CONSTRAINT fk_worker_receipts_outbox_task;

ALTER TABLE public.worker_idempotency_keys DROP CONSTRAINT uq_worker_idem_tenant_owner_task_event_id;

ALTER TABLE public.worker_idempotency_keys DROP CONSTRAINT uq_worker_idem_tenant_owner_task_id;

ALTER TABLE public.worker_receipts DROP CONSTRAINT uq_worker_receipts_tenant_task_event_id;

ALTER TABLE public.outbox_events DROP CONSTRAINT uq_outbox_events_tenant_task_id;

UPDATE alembic_version SET version_num='20261203_14' WHERE alembic_version.version_num = '20261203_15';

COMMIT;


"""对账成功的受限状态归约。证据不足、冲突及未确认拒绝继续冻结。"""

# ruff: noqa: E501
from importlib import import_module

from alembic import op

revision = "20261203_35"
down_revision = "20261203_34"
branch_labels = None
depends_on = None

_PREVIOUS = import_module("migrations.versions.20261203_34_recovery_observation")
_OWNER = "reconciliation_function_owner"
_TENANT = "tenant_id::text=pg_catalog.current_setting('app.tenant_id',true)"
_SHARED_LOCALS = """
 r public.worker_recovery_principals%ROWTYPE;
 g public.worker_recovery_task_grants%ROWTYPE;
 f public.worker_attempt_evidence_facts%ROWTYPE;
 n timestamptz;
 v_sequence bigint;
"""
_RETURN = """
 SELECT x.event_sequence INTO v_sequence FROM public.worker_reconciliation_receipts x
 WHERE (x.tenant_id,x.task_id,x.ledger_id,x.observation_id)=
       (p_tenant,p_task,p_ledger,p_observation);
"""
_READ = f"""
CREATE FUNCTION reconciliation_api.read_receipt(
 p_tenant uuid,p_task uuid,p_ledger uuid,p_observation uuid
) RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp SET lock_timeout='2s' AS $body$
DECLARE {_SHARED_LOCALS}
BEGIN
 {_PREVIOUS._BOUNDARY}
 {_PREVIOUS._AUTH}
 {_PREVIOUS._LOCATE}
 {_PREVIOUS._GRANT}
 {_PREVIOUS._TIME}
 {_RETURN}
 RETURN v_sequence;
EXCEPTION WHEN no_data_found THEN RAISE insufficient_privilege;
END
$body$
"""
_SUCCESS = f"""
CREATE FUNCTION reconciliation_api.resolve_success(
 p_tenant uuid,p_task uuid,p_ledger uuid,p_observation uuid,p_expected_version bigint
) RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp SET lock_timeout='2s' AS $body$
DECLARE {_SHARED_LOCALS}
 k public.worker_provider_trust_keys%ROWTYPE;
 l public.worker_side_effects%ROWTYPE;
 a public.worker_side_effect_attempts%ROWTYPE;
BEGIN
 {_PREVIOUS._BOUNDARY}
 {_PREVIOUS._LOCATE}
 {_PREVIOUS._AUTH}
 SELECT x.* INTO STRICT k FROM public.worker_provider_trust_keys x
 WHERE (x.tenant_id,x.signing_key_id)=(p_tenant,f.signing_key_id) FOR SHARE;
 {_PREVIOUS._GRANT}
 -- 10 → 13 → 15。已采纳证据及其回执均不可变。
 SELECT x.* INTO STRICT l FROM public.worker_side_effects x
 WHERE (x.tenant_id,x.task_id,x.id)=(p_tenant,p_task,p_ledger) FOR NO KEY UPDATE;
 SELECT x.* INTO STRICT a FROM public.worker_side_effect_attempts x
 WHERE (x.tenant_id,x.task_id,x.ledger_id,x.generation,x.permit_id)=
       (p_tenant,p_task,p_ledger,f.generation,f.permit_id) FOR KEY SHARE;
 PERFORM 1 FROM public.worker_attempt_evidence_facts x
 WHERE (x.tenant_id,x.ledger_id,x.observation_id)=(p_tenant,p_ledger,p_observation) FOR KEY SHARE;
 {_PREVIOUS._TIME}
 {_RETURN}
 IF FOUND THEN RETURN v_sequence; END IF;
 IF l.version IS DISTINCT FROM p_expected_version OR l.current_generation<>f.generation
 OR l.effect_status NOT IN ('UNKNOWN','RECONCILIATION_REQUIRED')
 OR a.permit_state<>'CLOSED' OR a.dispatch_authorized_at IS NULL
 OR f.outcome<>'SUCCEEDED' OR f.observed_at<n-interval '15 minutes'
 OR (k.provider,k.provider_account_ref,k.verifier_id) IS DISTINCT FROM
    (f.provider,f.provider_account_ref,f.verifier_id)
 OR f.signed_at<k.not_before OR f.signed_at>=k.expires_at
 OR (k.revoked_at IS NOT NULL AND f.signed_at>=k.revoked_at)
 OR (k.untrusted_from IS NOT NULL AND f.signed_at>=k.untrusted_from)
 THEN RAISE insufficient_privilege; END IF;
 PERFORM 1 FROM public.worker_evidence_processing_receipts x
 WHERE (x.tenant_id,x.ledger_id,x.observation_id,x.purpose,x.generation)=
       (p_tenant,p_ledger,p_observation,'OBSERVE',f.generation);
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 -- Ledger 及 Task 的锁使并发证据登记不能穿过冲突检查。
 IF EXISTS (
   SELECT 1 FROM public.worker_attempt_evidence_facts x
   WHERE (x.tenant_id,x.ledger_id,x.generation)=(p_tenant,p_ledger,f.generation)
     AND (x.outcome='FAILED_CONFIRMED' OR
          (x.outcome='SUCCEEDED' AND x.external_reference IS DISTINCT FROM f.external_reference))
 ) THEN RAISE insufficient_privilege; END IF;

 v_sequence:=l.version;
 IF l.effect_status='UNKNOWN' THEN
   UPDATE public.worker_side_effects x SET effect_status='RECONCILIATION_REQUIRED',
        version=x.version+1,updated_at=n
   WHERE (x.tenant_id,x.id,x.version)=(p_tenant,p_ledger,v_sequence)
   RETURNING x.version INTO STRICT v_sequence;
   INSERT INTO public.worker_side_effect_events
   (tenant_id,ledger_id,sequence,generation,previous_status,new_status,event_type,actor_id,
    actor_role,observed_at,evidence_kind,evidence_ref)
   VALUES(p_tenant,p_ledger,v_sequence,f.generation,'UNKNOWN','RECONCILIATION_REQUIRED',
    'RECONCILIATION_STARTED',r.recovery_id,'RECONCILIATION',n,'VERIFIED_PROVIDER_FACT',p_observation::text);
 END IF;
 UPDATE public.worker_side_effects x SET effect_status='SUCCEEDED',version=x.version+1,
   updated_at=n,completed_at=n,next_reconcile_at=NULL,external_reference=f.external_reference
 WHERE (x.tenant_id,x.id,x.version,x.effect_status)=
       (p_tenant,p_ledger,v_sequence,'RECONCILIATION_REQUIRED')
 RETURNING x.version INTO STRICT v_sequence;
 INSERT INTO public.worker_side_effect_events
 (tenant_id,ledger_id,sequence,generation,previous_status,new_status,event_type,actor_id,
  actor_role,observed_at,evidence_kind,evidence_ref)
 VALUES(p_tenant,p_ledger,v_sequence,f.generation,'RECONCILIATION_REQUIRED','SUCCEEDED',
  'RECONCILIATION_RESOLVED',r.recovery_id,'RECONCILIATION',n,'VERIFIED_PROVIDER_FACT',p_observation::text);
 INSERT INTO public.worker_reconciliation_receipts
 VALUES(p_tenant,p_task,p_ledger,p_observation,f.generation,v_sequence,n);
 RETURN v_sequence;
EXCEPTION WHEN no_data_found THEN RAISE insufficient_privilege;
END
$body$
"""


def upgrade() -> None:
    """分离所有者，仅为确认成功的合法状态边授予有限更新列。"""
    op.execute("""
      CREATE TABLE public.worker_reconciliation_receipts(
        tenant_id uuid NOT NULL,task_id uuid NOT NULL,ledger_id uuid NOT NULL,
        observation_id uuid NOT NULL,generation bigint NOT NULL,event_sequence bigint NOT NULL,
        resolved_at timestamptz NOT NULL,
        PRIMARY KEY (tenant_id,ledger_id,observation_id),
        UNIQUE (tenant_id,ledger_id,generation),
        FOREIGN KEY (tenant_id,task_id,ledger_id) REFERENCES
          public.worker_side_effects (tenant_id,task_id,id) ON DELETE RESTRICT,
        FOREIGN KEY (tenant_id,ledger_id,observation_id,generation) REFERENCES
          public.worker_attempt_evidence_facts(tenant_id,ledger_id,observation_id,generation) ON DELETE RESTRICT,
        FOREIGN KEY (tenant_id,ledger_id,event_sequence,generation) REFERENCES
          public.worker_side_effect_events(tenant_id,ledger_id,sequence,generation) ON DELETE RESTRICT
      )
    """)
    op.execute("ALTER TABLE public.worker_reconciliation_receipts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.worker_reconciliation_receipts FORCE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON TABLE public.worker_reconciliation_receipts FROM PUBLIC")
    for table, columns, writable in (
        ("worker_recovery_principals", "status", False),
        ("worker_recovery_task_grants", "status", False),
        ("agent_tasks", "status", False),
        ("worker_provider_trust_keys", "revoked_at", False),
        (
            "worker_side_effects",
            "effect_status,version,updated_at,completed_at,next_reconcile_at,external_reference",
            True,
        ),
        ("worker_side_effect_attempts", "permit_state", False),
        ("worker_attempt_evidence_facts", "fact_digest", False),
        ("worker_evidence_processing_receipts", None, False),
        ("worker_reconciliation_receipts", None, False),
    ):
        op.execute(f"GRANT SELECT ON public.{table} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY reconciliation_select ON public.{table} "
            f"FOR SELECT TO {_OWNER} USING ({_TENANT})"
        )
        if columns:
            op.execute(f"GRANT UPDATE ({columns}) ON public.{table} TO {_OWNER}")
            op.execute(
                f"CREATE POLICY reconciliation_update ON public.{table} FOR UPDATE TO {_OWNER} "
                f"USING ({_TENANT}) WITH CHECK ({_TENANT if writable else 'false'})"
            )
    for table in ("worker_side_effect_events", "worker_reconciliation_receipts"):
        op.execute(f"GRANT INSERT ON public.{table} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY reconciliation_insert ON public.{table} "
            f"FOR INSERT TO {_OWNER} WITH CHECK ({_TENANT})"
        )
    op.execute(f"SET LOCAL ROLE {_OWNER}")
    for ddl, name in (
        (_READ, "read_receipt(uuid,uuid,uuid,uuid)"),
        (_SUCCESS, "resolve_success(uuid,uuid,uuid,uuid,bigint)"),
    ):
        op.execute(ddl)
        op.execute(f"REVOKE ALL ON FUNCTION reconciliation_api.{name} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION reconciliation_api.{name} TO worker_recovery")
    op.execute("RESET ROLE")


def downgrade() -> None:
    """保留已形成的对账审计和回执。"""
    raise RuntimeError("Reconciliation history is forward-only")

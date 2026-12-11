"""隔离 Verifier 的受限登记入口，原子写入证据和观察待办。"""

# ruff: noqa: E501
from alembic import op

revision = "20261203_33"
down_revision = "20261203_32"
branch_labels = None
depends_on = None

_OWNER = "evidence_function_owner"
_TENANT = "tenant_id::text=pg_catalog.current_setting('app.tenant_id',true)"
_REGISTER = """
CREATE FUNCTION evidence_api.register_fact(p_fact jsonb, p_key bytea)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp SET lock_timeout='2s' AS $body$
DECLARE
 v public.worker_attempt_evidence_facts%ROWTYPE;
 principal public.worker_evidence_verifier_principals%ROWTYPE;
 key_row public.worker_provider_trust_keys%ROWTYPE;
 grant_row public.worker_evidence_verifier_task_grants%ROWTYPE;
 attempt public.worker_side_effect_attempts%ROWTYPE;
 ledger public.worker_side_effects%ROWTYPE;
 existing public.worker_attempt_evidence_facts%ROWTYPE;
 t_now timestamptz;
BEGIN
 SELECT * INTO v FROM pg_catalog.jsonb_populate_record(NULL::public.worker_attempt_evidence_facts,p_fact);
 IF left(current_database(),11)<>'relay_test_' OR v.tenant_id IS NULL OR
    v.tenant_id::text IS DISTINCT FROM current_setting('app.tenant_id',true)
 THEN RAISE insufficient_privilege; END IF;

 -- 01 → 02：与主体及 Key 撤销共用锁，Verifier 身份只来自真实会话。
 SELECT x.* INTO STRICT principal FROM public.worker_evidence_verifier_principals x
  WHERE x.login_name=session_user AND x.tenant_id=v.tenant_id FOR SHARE;
 IF v.verifier_id IS DISTINCT FROM principal.verifier_id THEN RAISE insufficient_privilege; END IF;
 PERFORM 1 FROM public.worker_provider_trust_accounts x
  WHERE (x.tenant_id,x.provider,x.provider_account_ref)=
        (v.tenant_id,v.provider,v.provider_account_ref) FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT x.* INTO STRICT key_row FROM public.worker_provider_trust_keys x
  WHERE (x.tenant_id,x.signing_key_id,x.provider,x.provider_account_ref,x.verifier_id)=
        (v.tenant_id,v.signing_key_id,v.provider,v.provider_account_ref,principal.verifier_id) FOR SHARE;
 IF key_row.public_key IS DISTINCT FROM p_key THEN RAISE insufficient_privilege; END IF;

 -- 06 → 10 → 13 → 14：先保护所有已有 FK 父键，再读 Grant。
 PERFORM 1 FROM public.agent_tasks x WHERE (x.tenant_id,x.id)=(v.tenant_id,v.task_id)
  FOR UPDATE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT x.* INTO STRICT ledger FROM public.worker_side_effects x
  WHERE (x.tenant_id,x.task_id,x.id,x.provider,x.provider_account_ref)=
        (v.tenant_id,v.task_id,v.ledger_id,v.provider,v.provider_account_ref) FOR KEY SHARE;
 SELECT x.* INTO STRICT attempt FROM public.worker_side_effect_attempts x
  WHERE (x.tenant_id,x.task_id,x.ledger_id,x.generation,x.permit_id)=
        (v.tenant_id,v.task_id,v.ledger_id,v.generation,v.permit_id) FOR KEY SHARE;
 SELECT x.* INTO STRICT grant_row FROM public.worker_evidence_verifier_task_grants x
  WHERE (x.tenant_id,x.verifier_id,x.task_id,x.ledger_id,x.generation,x.status)=
        (v.tenant_id,principal.verifier_id,v.task_id,v.ledger_id,v.generation,'ACTIVE') FOR SHARE;

 t_now:=clock_timestamp();
 IF principal.status<>'ACTIVE' OR principal.expires_at<=t_now
 OR grant_row.not_before>t_now OR grant_row.expires_at<=t_now
 OR (grant_row.provider,grant_row.provider_account_ref) IS DISTINCT FROM (v.provider,v.provider_account_ref)
 OR grant_row.purpose IS DISTINCT FROM (CASE v.source_kind
     WHEN 'SIGNED_PROVIDER_FACT' THEN 'VERIFY_SIGNED_PROVIDER_FACT'
     WHEN 'AUTHENTICATED_PROVIDER_QUERY' THEN 'VERIFY_AUTHENTICATED_PROVIDER_QUERY' END)
 OR key_row.revoked_at IS NOT NULL OR key_row.not_before>v.signed_at OR key_row.expires_at<=t_now
 OR ledger.effect_status NOT IN ('EXECUTING','UNKNOWN','RECONCILIATION_REQUIRED')
 OR ledger.connector_version IS DISTINCT FROM v.contract_version
 OR v.observed_at<attempt.dispatch_authorized_at OR attempt.dispatch_authorized_at IS NULL
 OR v.signed_at>t_now OR v.observed_at<t_now-interval '15 minutes'
 OR attempt.provider_request_id IS DISTINCT FROM v.provider_request_id
 THEN RAISE insufficient_privilege; END IF;
 -- Decision 和消费回执均不可变；晚到证据可登记，归约须另审当前 Ledger 代次。
 PERFORM 1 FROM public.execution_consumption_receipts c
 JOIN public.execution_decisions d ON (d.tenant_id,d.task_id,d.ledger_id,d.generation,d.permit_id)=
                                      (c.tenant_id,c.task_id,c.ledger_id,c.generation,c.permit_id)
 WHERE (c.tenant_id,c.task_id,c.ledger_id,c.generation,c.permit_id,d.request_digest)=
       (v.tenant_id,v.task_id,v.ledger_id,v.generation,v.permit_id,v.request_digest);
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;

 INSERT INTO public.worker_attempt_evidence_facts SELECT (v).*
 ON CONFLICT DO NOTHING;
 IF NOT FOUND THEN
   SELECT x.* INTO existing FROM public.worker_attempt_evidence_facts x
    WHERE (x.tenant_id,x.ledger_id,x.observation_id)=(v.tenant_id,v.ledger_id,v.observation_id);
   IF NOT FOUND OR (to_jsonb(existing)-'signed_at'-'signature')
      IS DISTINCT FROM (to_jsonb(v)-'signed_at'-'signature') THEN
     RAISE unique_violation USING MESSAGE='Conflicting evidence identity';
   END IF;
   RETURN existing.observation_id;
 END IF;
 INSERT INTO public.worker_evidence_processing_todos
 (tenant_id,ledger_id,observation_id,generation,purpose)
 VALUES(v.tenant_id,v.ledger_id,v.observation_id,v.generation,'OBSERVE');
 RETURN v.observation_id;
EXCEPTION WHEN no_data_found THEN RAISE insufficient_privilege;
END
$body$
"""


def upgrade() -> None:
    """给专用所有者授予最小锁权限，运行身份只获得指定入口。"""
    for table, column in (
        ("worker_evidence_verifier_principals", "status"),
        ("worker_provider_trust_accounts", "provider"),
        ("worker_provider_trust_keys", "revoked_at"),
        ("agent_tasks", "status"),
        ("worker_side_effects", "version"),
        ("worker_side_effect_attempts", "permit_state"),
        ("worker_evidence_verifier_task_grants", "status"),
        ("execution_consumption_receipts", None),
        ("execution_decisions", None),
        ("worker_attempt_evidence_facts", None),
    ):
        op.execute(f"GRANT SELECT ON public.{table} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY evidence_select ON public.{table} FOR SELECT TO {_OWNER} USING ({_TENANT})"
        )
        if column:
            op.execute(f"GRANT UPDATE ({column}) ON public.{table} TO {_OWNER}")
            op.execute(
                f"CREATE POLICY evidence_lock ON public.{table} FOR UPDATE TO {_OWNER} "
                f"USING ({_TENANT}) WITH CHECK (false)"
            )
    for table in ("worker_attempt_evidence_facts", "worker_evidence_processing_todos"):
        op.execute(f"GRANT INSERT ON public.{table} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY evidence_insert ON public.{table} FOR INSERT TO {_OWNER} WITH CHECK ({_TENANT})"
        )
    op.execute(f"SET LOCAL ROLE {_OWNER}")
    op.execute(_REGISTER)
    op.execute("REVOKE ALL ON FUNCTION evidence_api.register_fact(jsonb,bytea) FROM PUBLIC")
    op.execute(
        "GRANT EXECUTE ON FUNCTION evidence_api.register_fact(jsonb,bytea) TO worker_evidence_verifier"
    )
    op.execute("RESET ROLE")


def downgrade() -> None:
    """仅允许向前修复，保护已验签事实。"""
    raise RuntimeError("Evidence registration is forward-only")

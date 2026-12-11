"""隔离恢复观察领取、代次栅栏与原子审计回执。"""

# ruff: noqa: E501
from alembic import op

revision = "20261203_34"
down_revision = "20261203_33"
branch_labels = None
depends_on = None

_OWNER = "recovery_observation_owner"
_TENANT = "tenant_id::text=pg_catalog.current_setting('app.tenant_id',true)"
_BOUNDARY = """
 IF left(current_database(),11)<>'relay_test_' OR p_tenant IS NULL OR
    p_tenant::text IS DISTINCT FROM current_setting('app.tenant_id',true)
 THEN RAISE insufficient_privilege; END IF;
"""
_CLAIM = f"""
CREATE FUNCTION recovery_observation_api.claim(p_tenant uuid,p_task uuid,p_ledger uuid,p_observation uuid)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp SET lock_timeout='2s' AS $body$
DECLARE token bigint;
BEGIN
 {_BOUNDARY}
 -- 17：领取事务只锁待办。主体和授权快照仅作筛选，不能授权实际处理。
 UPDATE public.worker_evidence_processing_todos todo
 SET claim_owner=r.recovery_id, claim_generation=todo.claim_generation+1,
     claim_until=clock_timestamp()+interval '30 seconds'
 FROM public.worker_recovery_principals r, public.worker_recovery_task_grants g,
      public.worker_attempt_evidence_facts f
 WHERE (todo.tenant_id,todo.ledger_id,todo.observation_id,todo.purpose)=
       (p_tenant,p_ledger,p_observation,'OBSERVE')
   AND (r.tenant_id,r.login_name,r.status)=(p_tenant,session_user,'ACTIVE')
   AND r.expires_at>clock_timestamp()
   AND (g.tenant_id,g.recovery_id,g.task_id,g.status)=(p_tenant,r.recovery_id,p_task,'ACTIVE')
   AND 'RECONCILE'=ANY(g.purposes) AND g.not_before<=clock_timestamp() AND g.expires_at>clock_timestamp()
   AND (f.tenant_id,f.task_id,f.ledger_id,f.observation_id)=(p_tenant,p_task,p_ledger,p_observation)
   AND todo.completed_at IS NULL AND todo.dead_letter_at IS NULL
   AND todo.next_retry_at<=clock_timestamp()
   AND (todo.claim_until IS NULL OR todo.claim_until<=clock_timestamp())
   AND NOT EXISTS (
     SELECT 1 FROM public.worker_evidence_processing_receipts rr
      WHERE (rr.tenant_id,rr.ledger_id,rr.observation_id,rr.purpose)=
            (p_tenant,p_ledger,p_observation,'OBSERVE')
   )
 RETURNING todo.claim_generation INTO token;
 RETURN token;
END
$body$
"""

_AUTH = """
 -- 01：按真实登录锁 Recovery Principal，与撤销入口采用相同顺序。
 SELECT x.* INTO STRICT r FROM public.worker_recovery_principals x
  WHERE (x.tenant_id,x.login_name)=(p_tenant,session_user) FOR SHARE;
"""
_GRANT = """
 -- 06 → 07：处理事务先保护 Task，再锁该主体的有效授权。
 PERFORM 1 FROM public.agent_tasks x WHERE (x.tenant_id,x.id)=(p_tenant,p_task) FOR UPDATE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT x.* INTO STRICT g FROM public.worker_recovery_task_grants x
  WHERE (x.tenant_id,x.task_id,x.recovery_id,x.status)=(p_tenant,p_task,r.recovery_id,'ACTIVE')
  FOR SHARE;
"""
_TIME = """
 n:=clock_timestamp();
 IF r.status<>'ACTIVE' OR r.expires_at<=n OR g.not_before>n OR g.expires_at<=n
    OR NOT ('RECONCILE'=ANY(g.purposes))
 THEN RAISE insufficient_privilege; END IF;
"""
_LOCATE = """
 SELECT x.* INTO STRICT f FROM public.worker_attempt_evidence_facts x
 WHERE (x.tenant_id,x.task_id,x.ledger_id,x.observation_id)=
       (p_tenant,p_task,p_ledger,p_observation);
"""
_RECEIPT = """
 SELECT x.event_sequence INTO sequence_number FROM public.worker_evidence_processing_receipts x
 WHERE (x.tenant_id,x.ledger_id,x.observation_id,x.purpose)=
       (p_tenant,p_ledger,p_observation,'OBSERVE');
"""
_READ = f"""
CREATE FUNCTION recovery_observation_api.read_receipt(
 p_tenant uuid,p_task uuid,p_ledger uuid,p_observation uuid
) RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp SET lock_timeout='2s' AS $body$
DECLARE
 r public.worker_recovery_principals%ROWTYPE;
 g public.worker_recovery_task_grants%ROWTYPE;
 f public.worker_attempt_evidence_facts%ROWTYPE;
 n timestamptz;
 sequence_number bigint;
BEGIN
 {_BOUNDARY}
 {_AUTH}
 {_LOCATE}
 {_GRANT}
 {_TIME}
 {_RECEIPT}
 RETURN sequence_number;
EXCEPTION WHEN no_data_found THEN RAISE insufficient_privilege;
END
$body$
"""
_OBSERVE = f"""
CREATE FUNCTION recovery_observation_api.adopt(
 p_tenant uuid,p_task uuid,p_ledger uuid,p_observation uuid,p_claim bigint,p_expected_version bigint
) RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp SET lock_timeout='2s' AS $body$
DECLARE
 r public.worker_recovery_principals%ROWTYPE;
 g public.worker_recovery_task_grants%ROWTYPE;
 f public.worker_attempt_evidence_facts%ROWTYPE;
 k public.worker_provider_trust_keys%ROWTYPE;
 l public.worker_side_effects%ROWTYPE;
 a public.worker_side_effect_attempts%ROWTYPE;
 todo public.worker_evidence_processing_todos%ROWTYPE;
 n timestamptz;
 sequence_number bigint;
BEGIN
 {_BOUNDARY}
 {_LOCATE}
 {_AUTH}
 -- 02：Fact 不可变，允许以已提交事实定位 Key。锁内检查信任状态。
 SELECT x.* INTO STRICT k FROM public.worker_provider_trust_keys x
 WHERE (x.tenant_id,x.signing_key_id)=(p_tenant,f.signing_key_id) FOR SHARE;
 {_GRANT}
 -- 10 → 13 → 15 → 17：在碰触待办之前取得全部业务父键。
 SELECT x.* INTO STRICT l FROM public.worker_side_effects x
 WHERE (x.tenant_id,x.task_id,x.id)=(p_tenant,p_task,p_ledger) FOR NO KEY UPDATE;
 SELECT x.* INTO STRICT a FROM public.worker_side_effect_attempts x
 WHERE (x.tenant_id,x.task_id,x.ledger_id,x.generation,x.permit_id)=
       (p_tenant,p_task,p_ledger,f.generation,f.permit_id) FOR KEY SHARE;
 PERFORM 1 FROM public.worker_attempt_evidence_facts x
 WHERE (x.tenant_id,x.ledger_id,x.observation_id)=(p_tenant,p_ledger,p_observation)
 FOR KEY SHARE;
 SELECT x.* INTO STRICT todo FROM public.worker_evidence_processing_todos x
 WHERE (x.tenant_id,x.ledger_id,x.observation_id,x.purpose)=(p_tenant,p_ledger,p_observation,'OBSERVE')
 FOR NO KEY UPDATE;
 {_TIME}
 {_RECEIPT}
 IF FOUND THEN RETURN sequence_number; END IF;
 IF todo.claim_owner IS DISTINCT FROM r.recovery_id OR todo.claim_generation IS DISTINCT FROM p_claim
 OR todo.claim_until IS NULL OR todo.claim_until<=n OR todo.dead_letter_at IS NOT NULL
 OR todo.completed_at IS NOT NULL OR l.current_generation<>f.generation
 OR l.version IS DISTINCT FROM p_expected_version OR l.effect_status NOT IN ('UNKNOWN','RECONCILIATION_REQUIRED')
 OR a.permit_state<>'CLOSED' OR a.dispatch_authorized_at IS NULL
 OR (k.provider,k.provider_account_ref,k.verifier_id) IS DISTINCT FROM
    (f.provider,f.provider_account_ref,f.verifier_id)
 OR f.signed_at<k.not_before OR f.signed_at>=k.expires_at
 OR (k.revoked_at IS NOT NULL AND f.signed_at>=k.revoked_at)
 OR (k.untrusted_from IS NOT NULL AND f.signed_at>=k.untrusted_from)
 THEN RAISE insufficient_privilege; END IF;

 UPDATE public.worker_side_effects x SET version=x.version+1,updated_at=n
 WHERE (x.tenant_id,x.id,x.version,x.current_generation)=(p_tenant,p_ledger,p_expected_version,f.generation)
 RETURNING x.version INTO STRICT sequence_number;
 INSERT INTO public.worker_side_effect_events
 (tenant_id,ledger_id,sequence,generation,previous_status,new_status,event_type,actor_id,
  actor_role,observed_at,evidence_kind,evidence_ref,observation_id)
 VALUES(p_tenant,p_ledger,sequence_number,f.generation,l.effect_status,l.effect_status,
 'EVIDENCE_OBSERVED',r.recovery_id,'RECONCILIATION',n,'VERIFIED_PROVIDER_FACT',
 f.observation_id::text,f.observation_id::text);
 INSERT INTO public.worker_evidence_processing_receipts
 (tenant_id,ledger_id,observation_id,purpose,generation,event_sequence,processed_at)
 VALUES(p_tenant,p_ledger,p_observation,'OBSERVE',f.generation,sequence_number,n);
 UPDATE public.worker_evidence_processing_todos x SET completed_at=n,claim_owner=NULL,claim_until=NULL
 WHERE (x.tenant_id,x.ledger_id,x.observation_id,x.purpose)=(p_tenant,p_ledger,p_observation,'OBSERVE');
 RETURN sequence_number;
EXCEPTION WHEN no_data_found THEN RAISE insufficient_privilege;
END
$body$
"""


def upgrade() -> None:
    """只向受限 Recovery 登录暴露观察领取与回执入口。"""
    for table, columns, writable in (
        ("worker_recovery_principals", "status", False),
        ("worker_recovery_task_grants", "status", False),
        ("agent_tasks", "status", False),
        ("worker_provider_trust_keys", "revoked_at", False),
        ("worker_side_effects", "version,updated_at", True),
        ("worker_side_effect_attempts", "permit_state", False),
        ("worker_attempt_evidence_facts", "fact_digest", False),
        (
            "worker_evidence_processing_todos",
            "claim_owner,claim_generation,claim_until,completed_at",
            True,
        ),
        ("worker_evidence_processing_receipts", None, False),
    ):
        op.execute(f"GRANT SELECT ON public.{table} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY recovery_observation_select ON public.{table} "
            f"FOR SELECT TO {_OWNER} USING ({_TENANT})"
        )
        if columns:
            op.execute(f"GRANT UPDATE ({columns}) ON public.{table} TO {_OWNER}")
            op.execute(
                f"CREATE POLICY recovery_observation_update ON public.{table} FOR UPDATE TO {_OWNER} "
                f"USING ({_TENANT}) WITH CHECK ({_TENANT if writable else 'false'})"
            )
    for table in ("worker_side_effect_events", "worker_evidence_processing_receipts"):
        op.execute(f"GRANT INSERT ON public.{table} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY recovery_observation_insert ON public.{table} "
            f"FOR INSERT TO {_OWNER} WITH CHECK ({_TENANT})"
        )
    op.execute(f"SET LOCAL ROLE {_OWNER}")
    for ddl, name in (
        (_CLAIM, "claim(uuid,uuid,uuid,uuid)"),
        (_READ, "read_receipt(uuid,uuid,uuid,uuid)"),
        (_OBSERVE, "adopt(uuid,uuid,uuid,uuid,bigint,bigint)"),
    ):
        op.execute(ddl)
        op.execute(f"REVOKE ALL ON FUNCTION recovery_observation_api.{name} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION recovery_observation_api.{name} TO worker_recovery")
    op.execute("RESET ROLE")


def downgrade() -> None:
    """观察审计已写入历史，避免降级绕过最小权限。"""
    raise RuntimeError("Recovery observation history is forward-only")

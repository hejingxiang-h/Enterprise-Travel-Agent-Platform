"""一次性隔离发送资格、发送事实及网关关闭。"""

# ruff: noqa: E501
from alembic import op

revision = "20261203_31"
down_revision = "20261203_30"
branch_labels = None
depends_on = None

_OWNER = "isolated_dispatch_owner"
_TENANT = "tenant_id::text=pg_catalog.current_setting('app.tenant_id',true)"
_DDL = (
    """CREATE TABLE public.isolated_sender_scopes (
      tenant_id uuid NOT NULL, task_id uuid NOT NULL, login_name name NOT NULL, sender_id uuid NOT NULL,
      account text NOT NULL, expires_at timestamptz NOT NULL, revoked_at timestamptz,
      PRIMARY KEY(tenant_id,task_id,login_name),
      FOREIGN KEY(tenant_id,task_id) REFERENCES public.agent_tasks(tenant_id,id) ON DELETE RESTRICT
    )""",
    """CREATE TABLE public.isolated_execution_dispatches (
      tenant_id uuid NOT NULL, proof_id uuid NOT NULL, send_id uuid NOT NULL, sender_id uuid NOT NULL,
      sender_login name NOT NULL, provider_account text NOT NULL, operation_id uuid NOT NULL,
      request_digest bytea NOT NULL CHECK(octet_length(request_digest)=32), claimed_at timestamptz NOT NULL,
      PRIMARY KEY(tenant_id,proof_id), UNIQUE(tenant_id,proof_id,send_id),
      FOREIGN KEY(tenant_id,proof_id) REFERENCES public.execution_consumption_receipts(tenant_id,proof_id) ON DELETE RESTRICT
    )""",
    """CREATE TABLE public.isolated_dispatch_observations (
      tenant_id uuid NOT NULL, proof_id uuid NOT NULL, send_id uuid NOT NULL,
      outcome text NOT NULL CHECK(outcome IN ('SUCCEEDED','FAILED_CONFIRMED','UNKNOWN')),
      provider_reference uuid, observed_at timestamptz NOT NULL,
      PRIMARY KEY(tenant_id,proof_id), CHECK((outcome='SUCCEEDED')=(provider_reference IS NOT NULL)),
      FOREIGN KEY(tenant_id,proof_id,send_id) REFERENCES public.isolated_execution_dispatches(tenant_id,proof_id,send_id) ON DELETE RESTRICT
    )""",
    """CREATE TABLE public.isolated_attempt_closures (
      tenant_id uuid NOT NULL, proof_id uuid NOT NULL, ledger_id uuid NOT NULL, event_sequence bigint NOT NULL,
      outcome text NOT NULL CHECK(outcome IN ('SUCCEEDED','FAILED_CONFIRMED','UNKNOWN')),
      closed_at timestamptz NOT NULL, PRIMARY KEY(tenant_id,proof_id),
      FOREIGN KEY(tenant_id,proof_id) REFERENCES public.execution_consumption_receipts(tenant_id,proof_id) ON DELETE RESTRICT,
      FOREIGN KEY(tenant_id,ledger_id,event_sequence) REFERENCES public.worker_side_effect_events(tenant_id,ledger_id,sequence) ON DELETE RESTRICT
    )""",
)

_BOUNDARY = """
 IF left(current_database(),11)<>'relay_test_' OR
 p_tenant::text IS DISTINCT FROM current_setting('app.tenant_id',true) THEN RAISE insufficient_privilege; END IF;
 SELECT x.* INTO r FROM public.execution_consumption_receipts x
 WHERE (x.tenant_id,x.task_id,x.proof_id)=(p_tenant,p_task,p_proof);
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
"""

_SENDER = """
 SELECT x.* INTO s FROM public.isolated_sender_scopes x
 WHERE (x.tenant_id,x.task_id,x.login_name)=(p_tenant,p_task,session_user) FOR SHARE;
 IF NOT FOUND OR s.revoked_at IS NOT NULL OR s.expires_at<=clock_timestamp() THEN RAISE insufficient_privilege; END IF;
"""

_GATEWAY = """
 SELECT x.* INTO g FROM public.worker_gateway_principals x
 WHERE (x.tenant_id,x.gateway_id,x.credential_version)=(p_tenant,r.gateway_id,r.gateway_epoch) FOR SHARE;
 IF NOT FOUND OR g.status<>'ACTIVE' THEN RAISE insufficient_privilege; END IF;
"""

_LOCK = """
 SELECT x.* INTO t FROM public.agent_tasks x WHERE (x.tenant_id,x.id)=(p_tenant,p_task) FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT x.* INTO l FROM public.worker_side_effects x WHERE (x.tenant_id,x.task_id,x.id)=(p_tenant,p_task,r.ledger_id) FOR NO KEY UPDATE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT x.* INTO q FROM public.worker_gateway_leases x WHERE (x.tenant_id,x.ledger_id)=(p_tenant,r.ledger_id) FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT x.* INTO a FROM public.worker_side_effect_attempts x
 WHERE (x.tenant_id,x.task_id,x.ledger_id,x.generation,x.permit_id)=(p_tenant,p_task,r.ledger_id,r.generation,r.permit_id)
 FOR NO KEY UPDATE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 n:=clock_timestamp();
 IF g.expires_at<=n OR q.released_at IS NOT NULL OR q.lease_until<=n OR a.lease_until<=n
 OR (a.gateway_id,a.gateway_fence,a.task_fence) IS DISTINCT FROM (q.gateway_id,q.gateway_fence,t.fence)
 OR a.gateway_id<>g.gateway_id THEN RAISE insufficient_privilege; END IF;
"""

_LOCALS = """
 r public.execution_consumption_receipts%ROWTYPE;
 s public.isolated_sender_scopes%ROWTYPE;
 g public.worker_gateway_principals%ROWTYPE;
 t public.agent_tasks%ROWTYPE;
 l public.worker_side_effects%ROWTYPE;
 q public.worker_gateway_leases%ROWTYPE;
 a public.worker_side_effect_attempts%ROWTYPE;
 n timestamptz;
"""

_CLAIM = f"""
CREATE FUNCTION isolated_dispatch_api.claim(p_tenant uuid,p_task uuid,p_proof uuid,p_digest bytea)
RETURNS TABLE(send_id uuid,provider_account text,operation_id uuid) LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp SET lock_timeout='2s' AS $body$
DECLARE {_LOCALS}
 p public.execution_proofs%ROWTYPE;
 d public.execution_decisions%ROWTYPE;
 v_id uuid;
BEGIN
 {_BOUNDARY}
 {_GATEWAY}
 {_SENDER}
 {_LOCK}
 SELECT x.* INTO p FROM public.execution_proofs x WHERE (x.tenant_id,x.task_id,x.proof_id)=(p_tenant,p_task,p_proof) FOR SHARE;
 IF NOT FOUND OR EXISTS(SELECT 1 FROM public.execution_proof_revocations x WHERE (x.tenant_id,x.proof_id)=(p_tenant,p_proof))
 THEN RAISE insufficient_privilege; END IF;
 SELECT x.* INTO d FROM public.execution_decisions x WHERE (x.tenant_id,x.task_id,x.decision_id)=(p_tenant,p_task,p.decision_id);
 n:=clock_timestamp();
 IF NOT FOUND OR d.request_digest IS DISTINCT FROM p_digest OR a.permit_state<>'AUTHORIZED'
 OR l.effect_status<>'EXECUTING' OR l.version<>r.event_sequence OR l.current_generation<>r.generation
 OR l.provider<>'mock-flight' OR l.provider_account_ref<>s.account OR t.status<>'RUNNING' OR t.cancel_requested
 OR t.deadline<=n OR t.lease_until IS NULL OR t.lease_until<=n OR p.expires_at<=n OR s.expires_at<=n
 THEN RAISE insufficient_privilege; END IF;
 v_id := gen_random_uuid();
 INSERT INTO public.isolated_execution_dispatches VALUES
 (p_tenant,p_proof,v_id,s.sender_id,session_user,s.account,l.operation_id,p_digest,n)
 ON CONFLICT(tenant_id,proof_id) DO NOTHING;
 IF NOT FOUND THEN RETURN; END IF;
 RETURN QUERY SELECT v_id,s.account,l.operation_id;
END
$body$
"""

_OBSERVE = f"""
CREATE FUNCTION isolated_dispatch_api.observe(p_tenant uuid,p_task uuid,p_proof uuid,p_send uuid,p_outcome text,p_reference uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp SET lock_timeout='2s' AS $body$
DECLARE {_LOCALS}
 sent public.isolated_execution_dispatches%ROWTYPE;
 observed public.isolated_dispatch_observations%ROWTYPE;
BEGIN
 {_BOUNDARY}
 {_SENDER}
 SELECT x.* INTO sent FROM public.isolated_execution_dispatches x
 WHERE (x.tenant_id,x.proof_id,x.send_id,x.sender_id,x.sender_login)=(p_tenant,p_proof,p_send,s.sender_id,session_user) FOR SHARE;
 IF NOT FOUND OR sent.provider_account<>s.account OR s.expires_at<=clock_timestamp() THEN RAISE insufficient_privilege; END IF;
 INSERT INTO public.isolated_dispatch_observations VALUES(p_tenant,p_proof,p_send,p_outcome,p_reference,clock_timestamp())
 ON CONFLICT(tenant_id,proof_id) DO NOTHING;
 IF FOUND THEN RETURN; END IF;
 SELECT x.* INTO observed FROM public.isolated_dispatch_observations x WHERE (x.tenant_id,x.proof_id)=(p_tenant,p_proof);
 IF (observed.outcome,observed.provider_reference) IS DISTINCT FROM (p_outcome,p_reference)
 THEN RAISE unique_violation USING MESSAGE='Dispatch observation conflict'; END IF;
END
$body$
"""

_CLOSE = f"""
CREATE FUNCTION isolated_dispatch_api.close_attempt(p_tenant uuid,p_task uuid,p_proof uuid)
RETURNS TABLE(outcome text,event_sequence bigint) LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp SET lock_timeout='2s' AS $body$
DECLARE {_LOCALS}
 before_close public.isolated_attempt_closures%ROWTYPE;
 evidence public.isolated_dispatch_observations%ROWTYPE;
 v_sequence bigint;
 v_event text;
BEGIN
 {_BOUNDARY}
 {_GATEWAY}
 IF g.login_name<>session_user OR g.expires_at<=clock_timestamp() THEN RAISE insufficient_privilege; END IF;
 SELECT x.* INTO before_close FROM public.isolated_attempt_closures x WHERE (x.tenant_id,x.proof_id)=(p_tenant,p_proof);
 IF FOUND THEN RETURN QUERY SELECT before_close.outcome,before_close.event_sequence; RETURN; END IF;
 {_LOCK}
 -- 另一个事务可能在等待 Ledger 锁期间已经提交关闭。
 SELECT x.* INTO before_close FROM public.isolated_attempt_closures x WHERE (x.tenant_id,x.proof_id)=(p_tenant,p_proof);
 IF FOUND THEN RETURN QUERY SELECT before_close.outcome,before_close.event_sequence; RETURN; END IF;
 SELECT x.* INTO evidence FROM public.isolated_dispatch_observations x WHERE (x.tenant_id,x.proof_id)=(p_tenant,p_proof) FOR KEY SHARE;
 IF NOT FOUND OR a.permit_state<>'AUTHORIZED' OR l.effect_status<>'EXECUTING'
 OR l.version<>r.event_sequence OR l.current_generation<>r.generation
 THEN RAISE insufficient_privilege; END IF;
 v_event := CASE evidence.outcome WHEN 'SUCCEEDED' THEN 'ATTEMPT_CLOSED_SUCCEEDED'
 WHEN 'FAILED_CONFIRMED' THEN 'ATTEMPT_CLOSED_FAILED' ELSE 'ATTEMPT_UNKNOWN_HANDOFF' END;
 UPDATE public.worker_side_effects x SET effect_status=evidence.outcome,version=x.version+1,updated_at=n,
 completed_at=CASE WHEN evidence.outcome='UNKNOWN' THEN NULL ELSE n END,
 external_reference=evidence.provider_reference::text
 WHERE (x.tenant_id,x.id,x.version,x.current_generation)=(p_tenant,r.ledger_id,r.event_sequence,r.generation)
 RETURNING x.version INTO v_sequence;
 IF NOT FOUND THEN RAISE serialization_failure; END IF;
 UPDATE public.worker_side_effect_attempts x SET permit_state='CLOSED',closed_at=n,close_reason=evidence.outcome
 WHERE (x.tenant_id,x.ledger_id,x.generation,x.permit_id,x.permit_state)=
 (p_tenant,r.ledger_id,r.generation,r.permit_id,'AUTHORIZED');
 IF NOT FOUND THEN RAISE serialization_failure; END IF;
 INSERT INTO public.worker_side_effect_events
 (tenant_id,ledger_id,sequence,generation,previous_status,new_status,event_type,actor_id,actor_role,observed_at,evidence_kind,evidence_ref)
 VALUES(p_tenant,r.ledger_id,v_sequence,r.generation,'EXECUTING',evidence.outcome,v_event,g.gateway_id,'GATEWAY',n,
 'ISOLATED_HTTP_OBSERVATION',evidence.send_id::text);
 INSERT INTO public.isolated_attempt_closures VALUES(p_tenant,p_proof,r.ledger_id,v_sequence,evidence.outcome,n);
 RETURN QUERY SELECT evidence.outcome,v_sequence;
END
$body$
"""


def upgrade() -> None:
    """独立 Sender 可写入观察，只有原 Gateway 可提交合法关闭。"""
    for ddl in _DDL:
        op.execute(ddl)
    for table in (
        "isolated_sender_scopes",
        "isolated_execution_dispatches",
        "isolated_dispatch_observations",
        "isolated_attempt_closures",
    ):
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
    for table, col in (
        ("execution_consumption_receipts", None),
        ("execution_proofs", "expires_at"),
        ("execution_decisions", None),
        ("execution_proof_revocations", None),
        ("isolated_sender_scopes", "revoked_at"),
        ("worker_gateway_principals", "status"),
        ("agent_tasks", "status"),
        ("worker_gateway_leases", "lease_until"),
        ("worker_side_effects", "effect_status,version,updated_at,completed_at,external_reference"),
        ("worker_side_effect_attempts", "permit_state,closed_at,close_reason"),
        ("isolated_execution_dispatches", "claimed_at"),
        ("isolated_dispatch_observations", "observed_at"),
        ("isolated_attempt_closures", None),
    ):
        op.execute(f"GRANT SELECT ON public.{table} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY dispatch_read ON public.{table} FOR SELECT TO {_OWNER} USING ({_TENANT})"
        )
        if col:
            check = (
                _TENANT
                if table in ("worker_side_effects", "worker_side_effect_attempts")
                else "false"
            )
            op.execute(f"GRANT UPDATE ({col}) ON public.{table} TO {_OWNER}")
            op.execute(
                f"CREATE POLICY dispatch_lock ON public.{table} FOR UPDATE TO {_OWNER} USING ({_TENANT}) WITH CHECK ({check})"
            )
    for table in (
        "isolated_execution_dispatches",
        "isolated_dispatch_observations",
        "isolated_attempt_closures",
        "worker_side_effect_events",
    ):
        op.execute(f"GRANT INSERT ON public.{table} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY dispatch_append ON public.{table} FOR INSERT TO {_OWNER} WITH CHECK ({_TENANT})"
        )
    op.execute(f"SET LOCAL ROLE {_OWNER}")
    for ddl, signature, role in (
        (_CLAIM, "claim(uuid,uuid,uuid,bytea)", "isolated_execution_sender"),
        (_OBSERVE, "observe(uuid,uuid,uuid,uuid,text,uuid)", "isolated_execution_sender"),
        (_CLOSE, "close_attempt(uuid,uuid,uuid)", "gateway_reservation_runtime"),
    ):
        op.execute(ddl)
        op.execute(f"REVOKE ALL ON FUNCTION isolated_dispatch_api.{signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION isolated_dispatch_api.{signature} TO {role}")
    op.execute("RESET ROLE")


def downgrade() -> None:
    """防止抹除已经发生的发送与关闭。"""
    raise RuntimeError("Isolated dispatch history is forward-only")

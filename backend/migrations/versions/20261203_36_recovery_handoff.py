"""将失去有效执行资格的已消费 Attempt 原子交接为 UNKNOWN。"""

# ruff: noqa: E501
from alembic import op

revision = "20261203_36"
down_revision = "20261203_35"
branch_labels = None
depends_on = None

_OWNER = "recovery_handoff_owner"
_TENANT = "tenant_id::text=pg_catalog.current_setting('app.tenant_id',true)"
_HANDOFF = """
CREATE FUNCTION recovery_handoff_api.handoff_unknown(
 p_tenant uuid,p_task uuid,p_ledger uuid,p_generation bigint,p_version bigint
) RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp SET lock_timeout='2s' AS $body$
DECLARE
 c public.execution_consumption_receipts%ROWTYPE;
 historical public.worker_gateway_principals%ROWTYPE;
 recovery public.worker_recovery_principals%ROWTYPE;
 auth public.worker_recovery_task_grants%ROWTYPE;
 task_row public.agent_tasks%ROWTYPE;
 ledger public.worker_side_effects%ROWTYPE;
 lease public.worker_gateway_leases%ROWTYPE;
 attempt public.worker_side_effect_attempts%ROWTYPE;
 n timestamptz;
 seq bigint;
BEGIN
 IF left(current_database(),11)<>'relay_test_' OR p_tenant IS NULL OR
    p_tenant::text IS DISTINCT FROM current_setting('app.tenant_id',true)
 THEN RAISE insufficient_privilege; END IF;
 -- 消费回执是只读定位线索；从数据库派生历史 Gateway 后取得完整主体锁集合。
 SELECT x.* INTO STRICT c FROM public.execution_consumption_receipts x
 WHERE (x.tenant_id,x.task_id,x.ledger_id,x.generation)=(p_tenant,p_task,p_ledger,p_generation);
 SELECT x.* INTO STRICT historical FROM public.worker_gateway_principals x
 WHERE (x.tenant_id,x.gateway_id)=(p_tenant,c.gateway_id) FOR SHARE;
 SELECT x.* INTO STRICT recovery FROM public.worker_recovery_principals x
 WHERE (x.tenant_id,x.login_name)=(p_tenant,session_user) FOR SHARE;
 SELECT x.* INTO STRICT task_row FROM public.agent_tasks x
 WHERE (x.tenant_id,x.id)=(p_tenant,p_task) FOR UPDATE;
 SELECT x.* INTO STRICT auth FROM public.worker_recovery_task_grants x
 WHERE (x.tenant_id,x.task_id,x.recovery_id,x.status)=(p_tenant,p_task,recovery.recovery_id,'ACTIVE')
 FOR SHARE;
 SELECT x.* INTO STRICT ledger FROM public.worker_side_effects x
 WHERE (x.tenant_id,x.task_id,x.id)=(p_tenant,p_task,p_ledger) FOR NO KEY UPDATE;
 SELECT x.* INTO STRICT lease FROM public.worker_gateway_leases x
 WHERE (x.tenant_id,x.ledger_id)=(p_tenant,p_ledger) FOR SHARE;
 SELECT x.* INTO STRICT attempt FROM public.worker_side_effect_attempts x
 WHERE (x.tenant_id,x.task_id,x.ledger_id,x.generation,x.permit_id)=
       (p_tenant,p_task,p_ledger,p_generation,c.permit_id) FOR NO KEY UPDATE;

 n:=clock_timestamp();
 IF recovery.status<>'ACTIVE' OR recovery.expires_at<=n OR auth.not_before>n
 OR auth.expires_at<=n OR NOT ('UNKNOWN_HANDOFF'=ANY(auth.purposes))
 THEN RAISE insufficient_privilege; END IF;
 SELECT x.event_sequence INTO seq FROM public.worker_recovery_handoffs x
 WHERE (x.tenant_id,x.task_id,x.ledger_id,x.generation)=(p_tenant,p_task,p_ledger,p_generation);
 IF FOUND THEN RETURN seq; END IF;
 IF ledger.effect_status<>'EXECUTING' OR ledger.version IS DISTINCT FROM p_version
 OR ledger.current_generation IS DISTINCT FROM p_generation OR attempt.permit_state<>'AUTHORIZED'
 OR attempt.gateway_id IS DISTINCT FROM c.gateway_id OR attempt.dispatch_authorized_at IS NULL
 OR (historical.status='ACTIVE' AND historical.expires_at>n
     AND historical.credential_version=c.gateway_epoch
     AND lease.released_at IS NULL AND lease.lease_until>n AND attempt.lease_until>n
     AND (lease.gateway_id,lease.gateway_fence,task_row.fence)=
         (attempt.gateway_id,attempt.gateway_fence,attempt.task_fence))
 THEN RAISE insufficient_privilege; END IF;

 -- 接管只冻结外发，无法撤销已出站的网络请求。此入口没有发送或消费能力。
 UPDATE public.worker_side_effects x SET effect_status='UNKNOWN',version=x.version+1,
 updated_at=n,next_reconcile_at=n
 WHERE (x.tenant_id,x.id,x.version,x.current_generation)=(p_tenant,p_ledger,p_version,p_generation)
 RETURNING x.version INTO STRICT seq;
 UPDATE public.worker_side_effect_attempts x SET permit_state='CLOSED',closed_at=n,
 close_reason='UNKNOWN_HANDOFF'
 WHERE (x.tenant_id,x.ledger_id,x.generation,x.permit_id,x.permit_state)=
       (p_tenant,p_ledger,p_generation,c.permit_id,'AUTHORIZED');
 IF NOT FOUND THEN RAISE serialization_failure; END IF;
 INSERT INTO public.worker_side_effect_events
 (tenant_id,ledger_id,sequence,generation,previous_status,new_status,event_type,actor_id,
  actor_role,observed_at,evidence_kind,evidence_ref)
 VALUES(p_tenant,p_ledger,seq,p_generation,'EXECUTING','UNKNOWN','ATTEMPT_UNKNOWN_HANDOFF',
 recovery.recovery_id,'RECOVERY',n,'CONSUMPTION_RECEIPT',c.proof_id::text);
 INSERT INTO public.worker_recovery_handoffs VALUES
   (p_tenant,p_task,p_ledger,p_generation,c.permit_id,seq,n);
 RETURN seq;
EXCEPTION WHEN no_data_found THEN RAISE insufficient_privilege;
END
$body$
"""


def upgrade() -> None:
    """只为 Recovery 开放 UNKNOWN 交接，保留双方历史身份、许可和 Event。"""
    op.execute("""
      CREATE TABLE public.worker_recovery_handoffs(
        tenant_id uuid NOT NULL,task_id uuid NOT NULL,ledger_id uuid NOT NULL,
        generation bigint NOT NULL,permit_id uuid NOT NULL,event_sequence bigint NOT NULL,
        handed_off_at timestamptz NOT NULL,
        PRIMARY KEY (tenant_id,ledger_id,generation),
        FOREIGN KEY (tenant_id,task_id,ledger_id) REFERENCES
          public.worker_side_effects (tenant_id,task_id,id) ON DELETE RESTRICT,
        FOREIGN KEY (tenant_id,ledger_id,generation,permit_id) REFERENCES
          public.worker_side_effect_attempts(tenant_id,ledger_id,generation,permit_id) ON DELETE RESTRICT,
        FOREIGN KEY (tenant_id,ledger_id,event_sequence,generation) REFERENCES
          public.worker_side_effect_events(tenant_id,ledger_id,sequence,generation) ON DELETE RESTRICT
      )
    """)
    op.execute("ALTER TABLE public.worker_recovery_handoffs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.worker_recovery_handoffs FORCE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON TABLE public.worker_recovery_handoffs FROM PUBLIC")
    for table, columns, writable in (
        ("execution_consumption_receipts", None, False),
        ("worker_gateway_principals", "status", False),
        ("worker_recovery_principals", "status", False),
        ("worker_recovery_task_grants", "status", False),
        ("agent_tasks", "status", False),
        ("worker_side_effects", "effect_status,version,updated_at,next_reconcile_at", True),
        ("worker_gateway_leases", "lease_until", False),
        ("worker_side_effect_attempts", "permit_state,closed_at,close_reason", True),
        ("worker_recovery_handoffs", None, False),
    ):
        op.execute(f"GRANT SELECT ON public.{table} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY recovery_handoff_select ON public.{table} "
            f"FOR SELECT TO {_OWNER} USING ({_TENANT})"
        )
        if columns:
            op.execute(f"GRANT UPDATE ({columns}) ON public.{table} TO {_OWNER}")
            op.execute(
                f"CREATE POLICY recovery_handoff_update ON public.{table} FOR UPDATE TO {_OWNER} "
                f"USING ({_TENANT}) WITH CHECK ({_TENANT if writable else 'false'})"
            )
    for table in ("worker_side_effect_events", "worker_recovery_handoffs"):
        op.execute(f"GRANT INSERT ON public.{table} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY recovery_handoff_insert ON public.{table} "
            f"FOR INSERT TO {_OWNER} WITH CHECK ({_TENANT})"
        )
    op.execute(f"SET LOCAL ROLE {_OWNER}")
    op.execute(_HANDOFF)
    name = "recovery_handoff_api.handoff_unknown(uuid,uuid,uuid,bigint,bigint)"
    op.execute(f"REVOKE ALL ON FUNCTION {name} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {name} TO worker_recovery")
    op.execute("RESET ROLE")


def downgrade() -> None:
    """历史接管和审计受向前迁移约束保护。"""
    raise RuntimeError("Recovery handoff history is forward-only")

# ruff: noqa: E501
"""Gateway 权威租约与只产生 RESERVED 的预约事务。"""

from alembic import op

revision = "20261203_22"
down_revision = "20261203_21"
branch_labels = None
depends_on = None

_OWNER = "gateway_reservation_owner"
_SCOPE = "tenant_id::text=pg_catalog.current_setting('app.tenant_id',true)"
# 锁用 UPDATE 列权限，但 RLS WITH CHECK 拒绝写入这些父行。
_ACCESS = {
    "worker_gateway_principals": ("status", "", False),
    "agent_tasks": ("status", "", False),
    "worker_operation_intents": ("registry_id", "", False),
    "worker_idempotency_keys": ("retired_at", "", False),
    "outbox_events": ("status", "", False),
    "worker_receipts": ("status", "", False),
    "worker_side_effects": ("", "version,current_generation,updated_at", False),
    "worker_permit_commands": ("", "status,applied_generation,applied_sequence,resolved_at", False),
    "worker_gateway_leases": (
        "",
        "gateway_id,gateway_fence,acquired_at,renewed_at,lease_until,released_at",
        True,
    ),
    "worker_side_effect_attempts": ("", "", True),
    "worker_side_effect_events": ("", "", True),
}

_AUTH = """
 IF p_tenant::text IS DISTINCT FROM current_setting('app.tenant_id',true) THEN
   RAISE insufficient_privilege;
 END IF;
 SELECT * INTO g FROM public.worker_gateway_principals
 WHERE login_name=session_user AND tenant_id=p_tenant AND status='ACTIVE' FOR SHARE;
 IF NOT FOUND OR g.expires_at<=clock_timestamp() THEN RAISE insufficient_privilege; END IF;
"""

_PARENTS = """
 -- 定位只使用既有不可变业务键；权威判断在按序获取锁后重做。
 SELECT * INTO l FROM public.worker_side_effects
   WHERE tenant_id=p_tenant AND task_id=p_task AND id=p_ledger;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 PERFORM 1 FROM public.outbox_events WHERE tenant_id=p_tenant AND task_id=p_task
   AND id=l.event_id AND status='PUBLISHED' FOR KEY SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 PERFORM 1 FROM public.worker_receipts WHERE tenant_id=p_tenant AND task_id=p_task
   AND event_id=l.event_id AND id=l.receipt_id AND status IN ('RECEIVED','PROCESSING','COMPLETED') FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT * INTO t FROM public.agent_tasks WHERE tenant_id=p_tenant AND id=p_task FOR NO KEY UPDATE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT * INTO i FROM public.worker_operation_intents WHERE tenant_id=p_tenant AND task_id=p_task
   AND operation_id=l.operation_id AND registry_id=l.idempotency_key_id
   AND origin_event_id=l.event_id FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT * INTO r FROM public.worker_idempotency_keys WHERE tenant_id=p_tenant
   AND owner_task_id=p_task AND owner_event_id=l.event_id AND id=l.idempotency_key_id FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT * INTO l FROM public.worker_side_effects WHERE tenant_id=p_tenant AND task_id=p_task
   AND id=p_ledger AND operation_id=i.operation_id AND idempotency_key_id=r.id
   AND event_id=i.origin_event_id FOR NO KEY UPDATE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT * INTO c FROM public.worker_permit_commands WHERE tenant_id=p_tenant AND task_id=p_task
   AND ledger_id=p_ledger AND permit_id=p_permit FOR NO KEY UPDATE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
"""

_ELIGIBLE = """
 n := clock_timestamp();
 IF g.expires_at<=n THEN RAISE insufficient_privilege; END IF;
 IF c.status<>'ISSUED' OR c.expires_at<=n OR t.status<>'RUNNING' OR t.cancel_requested
   OR t.deadline<=n OR t.lease_until IS NULL OR t.lease_until<=n OR t.fence IS DISTINCT FROM p_task_fence
   OR l.effect_status<>'PENDING' OR l.version<>c.expected_version
   OR r.retired_at IS NOT NULL OR r.expires_at<=n
   OR i.request_fingerprint IS DISTINCT FROM r.request_fingerprint
 THEN RAISE object_not_in_prerequisite_state USING MESSAGE='Reservation is not eligible'; END IF;
 -- v1 摘要包含原 Task 版本。版本变更即拒绝，不接受调用方补填旧版本或 Gateway ID。
 IF c.request_digest IS DISTINCT FROM sha256(convert_to(
   format('permit:v1|%s|%s|%s|%s|%s|%s|%s|%s|%s',p_tenant,p_task,p_ledger,i.operation_id,
     r.id,g.gateway_id,t.version,c.expected_version,
     floor(extract(epoch FROM c.expires_at)*1000000)::numeric(30,0)), 'UTF8'))
 THEN RAISE insufficient_privilege USING MESSAGE='Original permit binding mismatch'; END IF;
"""

_DECL = """
 g public.worker_gateway_principals%ROWTYPE;
 t public.agent_tasks%ROWTYPE;
 i public.worker_operation_intents%ROWTYPE;
 r public.worker_idempotency_keys%ROWTYPE;
 l public.worker_side_effects%ROWTYPE;
 c public.worker_permit_commands%ROWTYPE;
 q public.worker_gateway_leases%ROWTYPE;
 n timestamptz;
"""

_CLAIM = f"""
CREATE FUNCTION reservation_api.claim_gateway_lease(
 p_tenant uuid,p_task uuid,p_ledger uuid,p_permit uuid,p_task_fence bigint
) RETURNS SETOF public.worker_gateway_leases
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp SET lock_timeout='2s'
AS $lease$
DECLARE {_DECL}
BEGIN
 {_AUTH}
 {_PARENTS}
 SELECT * INTO q FROM public.worker_gateway_leases WHERE tenant_id=p_tenant
   AND ledger_id=p_ledger FOR NO KEY UPDATE;
 {_ELIGIBLE}
 IF q.lease_until>n AND q.released_at IS NULL THEN
   IF q.gateway_id<>g.gateway_id THEN RAISE insufficient_privilege; END IF;
   RETURN NEXT q;
   RETURN;
 END IF;
 RETURN QUERY INSERT INTO public.worker_gateway_leases AS old
   (tenant_id,ledger_id,gateway_id,gateway_fence,acquired_at,renewed_at,lease_until)
   VALUES (p_tenant,p_ledger,g.gateway_id,1,n,n,
     least(n+interval '30 seconds',g.expires_at,t.lease_until,c.expires_at,t.deadline))
 ON CONFLICT (tenant_id,ledger_id) DO UPDATE SET
   gateway_id=excluded.gateway_id,gateway_fence=old.gateway_fence+1,acquired_at=n,renewed_at=n,
   lease_until=excluded.lease_until,released_at=NULL RETURNING old.*;
END
$lease$
"""

_RENEW = f"""
CREATE FUNCTION reservation_api.renew_gateway_lease(
 p_tenant uuid,p_ledger uuid,p_gateway_fence bigint
) RETURNS SETOF public.worker_gateway_leases
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp SET lock_timeout='2s'
AS $lease$
DECLARE g public.worker_gateway_principals%ROWTYPE; q public.worker_gateway_leases%ROWTYPE; n timestamptz;
BEGIN
 {_AUTH}
 SELECT * INTO q FROM public.worker_gateway_leases WHERE tenant_id=p_tenant
   AND ledger_id=p_ledger AND gateway_id=g.gateway_id FOR NO KEY UPDATE;
 n := clock_timestamp();
 IF NOT FOUND OR q.released_at IS NOT NULL OR q.lease_until<=n
    OR g.expires_at<=n OR q.gateway_fence IS DISTINCT FROM p_gateway_fence
 THEN RAISE object_not_in_prerequisite_state USING MESSAGE='Lease cannot be renewed'; END IF;
 RETURN QUERY UPDATE public.worker_gateway_leases SET
   renewed_at=n,lease_until=least(n+interval '30 seconds',g.expires_at)
   WHERE tenant_id=p_tenant AND ledger_id=p_ledger RETURNING *;
END
$lease$
"""

_RESERVE = f"""
CREATE FUNCTION reservation_api.reserve_attempt(
 p_tenant uuid,p_task uuid,p_ledger uuid,p_permit uuid,p_task_fence bigint,p_gateway_fence bigint,
 p_trace uuid DEFAULT NULL
) RETURNS SETOF public.worker_side_effect_attempts
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp SET lock_timeout='2s'
AS $reserve$
DECLARE {_DECL}
 a public.worker_side_effect_attempts%ROWTYPE;
 v_generation bigint; v_sequence bigint;
BEGIN
 {_AUTH}
 {_PARENTS}
 IF c.status='APPLIED' THEN
   IF g.expires_at<=clock_timestamp() THEN RAISE insufficient_privilege; END IF;
   SELECT * INTO a FROM public.worker_side_effect_attempts WHERE tenant_id=p_tenant
     AND task_id=p_task AND ledger_id=p_ledger AND generation=c.applied_generation
     AND command_permit_id=c.permit_id AND permit_id=c.permit_id AND NOT legacy_without_command
     AND gateway_id=g.gateway_id AND task_fence=p_task_fence AND gateway_fence=p_gateway_fence;
   IF NOT FOUND OR NOT EXISTS (SELECT 1 FROM public.worker_side_effect_events
      WHERE tenant_id=p_tenant AND ledger_id=p_ledger AND sequence=c.applied_sequence
        AND generation=c.applied_generation AND event_type='ATTEMPT_RESERVED'
        AND actor_id=g.gateway_id AND evidence_ref=c.permit_id::text)
   THEN RAISE insufficient_privilege; END IF;
   RETURN NEXT a;
   RETURN;
 END IF;
 SELECT * INTO q FROM public.worker_gateway_leases WHERE tenant_id=p_tenant
   AND ledger_id=p_ledger AND gateway_id=g.gateway_id FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 {_ELIGIBLE}
 IF q.released_at IS NOT NULL OR q.lease_until<=n
   OR q.gateway_fence IS DISTINCT FROM p_gateway_fence
   OR EXISTS (SELECT 1 FROM public.worker_side_effect_attempts
      WHERE tenant_id=p_tenant AND (permit_id=p_permit OR
        (ledger_id=p_ledger AND permit_state IN ('RESERVED','AUTHORIZED'))))
 THEN RAISE object_not_in_prerequisite_state USING MESSAGE='Reservation lease or permit conflict'; END IF;
 -- Ledger CAS、Attempt、Event 与命令结果一起提交；任何失败都会回滚整组。
 UPDATE public.worker_side_effects SET version=version+1,current_generation=current_generation+1,updated_at=n
   WHERE tenant_id=p_tenant AND id=p_ledger AND effect_status='PENDING'
     AND version=c.expected_version AND current_generation=l.current_generation
   RETURNING current_generation,version INTO v_generation,v_sequence;
 IF NOT FOUND THEN RAISE serialization_failure; END IF;
 INSERT INTO public.worker_side_effect_attempts
   (tenant_id,task_id,ledger_id,generation,permit_id,command_permit_id,gateway_id,
    task_fence,gateway_fence,permit_state,reserved_at,lease_until,provider_request_id)
   VALUES (p_tenant,p_task,p_ledger,v_generation,c.permit_id,c.permit_id,g.gateway_id,
     t.fence,q.gateway_fence,'RESERVED',n,least(q.lease_until,c.expires_at,t.lease_until,
     t.deadline,g.expires_at),gen_random_uuid()::text)
   RETURNING * INTO a;
 INSERT INTO public.worker_side_effect_events
   (tenant_id,ledger_id,sequence,generation,previous_status,new_status,event_type,
    actor_id,actor_role,trace_id,observed_at,evidence_kind,evidence_ref)
   VALUES (p_tenant,p_ledger,v_sequence,v_generation,'PENDING','PENDING','ATTEMPT_RESERVED',
     g.gateway_id,'GATEWAY',p_trace,n,'INTERNAL_RESERVATION',c.permit_id::text);
 UPDATE public.worker_permit_commands SET status='APPLIED',applied_generation=v_generation,
   applied_sequence=v_sequence,resolved_at=n
   WHERE tenant_id=p_tenant AND permit_id=c.permit_id AND status='ISSUED';
 IF NOT FOUND THEN RAISE serialization_failure; END IF;
 RETURN NEXT a;
END
$reserve$
"""


# 读回权限不同于预约权限。未应用旧命令只能从当前 Task 版本重新证明 scope，
# 已应用命令用原子生成的 Attempt 确认 Gateway，不依赖之后的 Task 版本。
_PERMIT_READ = """
CREATE OR REPLACE FUNCTION permit_api.read(p_tenant uuid,p_task uuid,p_ledger uuid,p_expected bigint)
 RETURNS SETOF public.worker_permit_commands
 LANGUAGE SQL SECURITY DEFINER SET search_path=pg_catalog,pg_temp
 AS $read$
 SELECT c.* FROM public.worker_permit_commands c
 JOIN public.worker_side_effects l ON (l.tenant_id,l.task_id,l.id)=(c.tenant_id,c.task_id,c.ledger_id)
 JOIN public.agent_tasks t ON (t.tenant_id,t.id)=(c.tenant_id,c.task_id)
 WHERE c.tenant_id=p_tenant AND c.task_id=p_task AND c.ledger_id=p_ledger
   AND c.expected_version=p_expected AND p_tenant::text=current_setting('app.tenant_id',true)
   AND EXISTS (SELECT 1 FROM public.worker_permit_issuer_scopes s
     WHERE s.tenant_id=p_tenant AND s.task_id=p_task AND s.login_name=session_user
       AND s.actor_id=c.issued_by AND s.expires_at>clock_timestamp()
       AND CASE WHEN c.status='APPLIED' THEN EXISTS (
         SELECT 1 FROM public.worker_side_effect_attempts a
         WHERE a.tenant_id=c.tenant_id AND a.ledger_id=c.ledger_id
           AND a.command_permit_id=c.permit_id AND a.generation=c.applied_generation
           AND a.gateway_id=s.gateway_id)
       ELSE c.request_digest=sha256(convert_to(
         format('permit:v1|%s|%s|%s|%s|%s|%s|%s|%s|%s',p_tenant,p_task,p_ledger,l.operation_id,
           l.idempotency_key_id,s.gateway_id,t.version,c.expected_version,
           floor(extract(epoch FROM c.expires_at)*1000000)::numeric(30,0)), 'UTF8'))
       END)
 $read$
"""


def upgrade() -> None:
    """只给 NOLOGIN 所有者固定列权限，运行会话仅能执行受限函数。"""
    op.execute(
        "GRANT SELECT (command_permit_id,generation,gateway_id) "
        "ON public.worker_side_effect_attempts TO permit_command_owner"
    )
    op.execute("SET LOCAL ROLE permit_command_owner")
    op.execute(_PERMIT_READ)
    op.execute("RESET ROLE")
    for table, (lock, update, insert) in _ACCESS.items():
        columns = {
            "outbox_events": " (tenant_id,id,task_id,status)",
            "worker_receipts": " (tenant_id,id,task_id,event_id,status)",
            "worker_side_effect_events": (
                " (tenant_id,ledger_id,sequence,generation,event_type,actor_id,evidence_ref)"
            ),
        }.get(table, "")
        op.execute(f"GRANT SELECT{columns} ON public.{table} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY reservation_read ON public.{table} FOR SELECT TO {_OWNER} USING ({_SCOPE})"
        )
        if lock or update:
            op.execute(f"GRANT UPDATE ({lock or update}) ON public.{table} TO {_OWNER}")
            op.execute(
                f"CREATE POLICY reservation_update ON public.{table} FOR UPDATE TO {_OWNER} "
                f"USING ({_SCOPE}) WITH CHECK ({_SCOPE if update else 'false'})"
            )
        if insert:
            op.execute(f"GRANT INSERT ON public.{table} TO {_OWNER}")
            op.execute(
                f"CREATE POLICY reservation_insert ON public.{table} FOR INSERT TO {_OWNER} "
                f"WITH CHECK ({_SCOPE})"
            )
    op.execute(f"SET LOCAL ROLE {_OWNER}")
    for definition, signature in (
        (_CLAIM, "claim_gateway_lease(uuid,uuid,uuid,uuid,bigint)"),
        (_RENEW, "renew_gateway_lease(uuid,uuid,bigint)"),
        (_RESERVE, "reserve_attempt(uuid,uuid,uuid,uuid,bigint,bigint,uuid)"),
    ):
        op.execute(definition)
        op.execute(f"REVOKE ALL ON FUNCTION reservation_api.{signature} FROM PUBLIC")
        op.execute(
            f"GRANT EXECUTE ON FUNCTION reservation_api.{signature} TO gateway_reservation_runtime"
        )
    op.execute("RESET ROLE")


def downgrade() -> None:
    """原子预约记录只能以前向迁移维护。"""
    raise RuntimeError("Gateway reservation is forward-only")

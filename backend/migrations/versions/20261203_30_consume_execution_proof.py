"""一次性消费已验证 Proof，原子变更 Attempt、Ledger 和审计事件。"""

# ruff: noqa: E501
from importlib import import_module

from alembic import op

revision = "20261203_30"
down_revision = "20261203_29"
branch_labels = None
depends_on = None

_OWNER = "execution_consumption_owner"
_PREVIOUS = import_module("migrations.versions.20261203_29_execution_proofs")


def _validation() -> str:
    """复用已验收的固定前序校验，替换会话授权及本事务需要的锁。"""
    source = _PREVIOUS._VALIDATE
    start = source.index(" IF p_verify THEN")
    end = source.index(" -- 02：", start)
    source = (
        source[:start]
        + """
 IF gateway.login_name<>session_user THEN RAISE insufficient_privilege; END IF;
 SELECT x.* INTO caller FROM public.execution_proof_principals x
 WHERE (x.tenant_id,x.task_id,x.principal_id,x.credential_epoch,x.purpose)=
 (p_tenant,p_task,verification.verifier_id,verification.verifier_epoch,'VERIFIER') FOR SHARE;
 IF NOT FOUND OR caller.principal_id=issuer.principal_id THEN RAISE insufficient_privilege; END IF;
"""
        + source[end:]
    )
    marker = " -- 06 →"
    assert source.count(marker) == 1
    source = source.replace(
        marker,
        """
 -- 03/04：发布状态可能被维护 UPDATE 修改，首次取 SHARE，拒绝撤销发布。
 PERFORM 1 FROM public.outbox_events x WHERE (x.tenant_id,x.task_id,x.id)=
   (p_tenant,p_task,ledger.event_id) AND x.status='PUBLISHED' FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 PERFORM 1 FROM public.worker_receipts x WHERE (x.tenant_id,x.task_id,x.id,x.event_id)=
   (p_tenant,p_task,ledger.receipt_id,ledger.event_id) AND x.status IN ('RECEIVED','PROCESSING','COMPLETED') FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
"""
        + marker,
    )
    for anchor in (
        "(p_tenant,p_task,d.ledger_id,intent_row.operation_id,registry_row.id,registry_row.owner_event_id) FOR SHARE;",
        "(p_tenant,p_task,d.ledger_id,d.generation,d.permit_id) FOR SHARE;",
    ):
        assert source.count(anchor) == 1
        source = source.replace(anchor, anchor.replace("FOR SHARE", "FOR NO KEY UPDATE"))
    return source


_DDL = """
CREATE TABLE public.execution_consumption_receipts (
 tenant_id uuid NOT NULL, task_id uuid NOT NULL, proof_id uuid NOT NULL, body_digest bytea NOT NULL,
 permit_id uuid NOT NULL, ledger_id uuid NOT NULL, generation bigint NOT NULL,
 gateway_id uuid NOT NULL, gateway_epoch bigint NOT NULL, approval_id uuid,
 event_sequence bigint NOT NULL, consumed_at timestamptz NOT NULL,
 PRIMARY KEY (tenant_id,proof_id), UNIQUE (tenant_id,permit_id),
 UNIQUE (tenant_id,ledger_id,generation), UNIQUE (tenant_id,approval_id),
 FOREIGN KEY (tenant_id,task_id,proof_id,body_digest)
   REFERENCES public.execution_proofs(tenant_id,task_id,proof_id,body_digest) ON DELETE RESTRICT,
 FOREIGN KEY (tenant_id,ledger_id,generation,permit_id)
   REFERENCES public.worker_side_effect_attempts(tenant_id,ledger_id,generation,permit_id) ON DELETE RESTRICT,
 FOREIGN KEY (tenant_id,approval_id) REFERENCES public.execution_approvals(tenant_id,approval_id) ON DELETE RESTRICT,
 FOREIGN KEY (tenant_id,ledger_id,event_sequence)
   REFERENCES public.worker_side_effect_events(tenant_id,ledger_id,sequence) ON DELETE RESTRICT
)
"""

_CONSUME = f"""
CREATE FUNCTION execution_consumption_api.consume_permit(p_tenant uuid,p_task uuid,p_proof uuid)
RETURNS TABLE(event_sequence bigint,consumed_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp SET lock_timeout='2s' AS $body$
DECLARE {_PREVIOUS._LOCALS}
 p_body bytea;
 verification public.execution_proof_verifications%ROWTYPE;
 next_seq bigint;
BEGIN
 {_PREVIOUS._BOUNDARY}
 SELECT x.* INTO saved FROM public.execution_proofs x
 WHERE (x.tenant_id,x.task_id,x.proof_id)=(p_tenant,p_task,p_proof);
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT x.* INTO verification FROM public.execution_proof_verifications x
 WHERE (x.tenant_id,x.task_id,x.proof_id,x.body_digest)=(p_tenant,p_task,p_proof,saved.body_digest);
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 p_body := saved.body;
 {_validation()}
 -- 16b/16c：防止撤销穿透已完成的锁外签发或验签。
 PERFORM 1 FROM public.execution_proofs x WHERE (x.tenant_id,x.task_id,x.proof_id,x.body_digest)=
   (p_tenant,p_task,p_proof,saved.body_digest) FOR SHARE;
 IF NOT FOUND OR EXISTS(SELECT 1 FROM public.execution_proof_revocations r
   WHERE (r.tenant_id,r.proof_id)=(p_tenant,p_proof)) THEN RAISE insufficient_privilege; END IF;
 n:=clock_timestamp();
 IF n>=expires THEN RAISE insufficient_privilege; END IF;
 UPDATE public.worker_side_effects x SET effect_status='EXECUTING',version=x.version+1,
   updated_at=n,started_at=coalesce(x.started_at,n)
 WHERE (x.tenant_id,x.task_id,x.id,x.version,x.current_generation,x.effect_status)=
 (p_tenant,p_task,d.ledger_id,d.ledger_version,d.generation,'PENDING') RETURNING x.version INTO next_seq;
 IF NOT FOUND THEN RAISE serialization_failure; END IF;
 UPDATE public.worker_side_effect_attempts x SET permit_state='AUTHORIZED',dispatch_authorized_at=n
 WHERE (x.tenant_id,x.ledger_id,x.generation,x.permit_id,x.permit_state)=
 (p_tenant,d.ledger_id,d.generation,d.permit_id,'RESERVED');
 IF NOT FOUND THEN RAISE serialization_failure; END IF;
 INSERT INTO public.worker_side_effect_events
 (tenant_id,ledger_id,sequence,generation,previous_status,new_status,event_type,actor_id,actor_role,observed_at,evidence_kind,evidence_ref)
 VALUES(p_tenant,d.ledger_id,next_seq,d.generation,'PENDING','EXECUTING','ATTEMPT_AUTHORIZED',
 gateway.gateway_id,'GATEWAY',n,'EXECUTION_PROOF',p_proof::text);
 INSERT INTO public.execution_consumption_receipts VALUES(p_tenant,p_task,p_proof,saved.body_digest,d.permit_id,
 d.ledger_id,d.generation,gateway.gateway_id,gateway.credential_version,d.approval_id,next_seq,n);
 RETURN QUERY SELECT next_seq,n;
END
$body$
"""

_READ = f"""
CREATE FUNCTION execution_consumption_api.read_receipt(p_tenant uuid,p_task uuid,p_proof uuid)
RETURNS TABLE(event_sequence bigint,consumed_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $body$
BEGIN
 {_PREVIOUS._BOUNDARY}
 RETURN QUERY SELECT r.event_sequence,r.consumed_at FROM public.execution_consumption_receipts r
 JOIN public.worker_gateway_principals g ON (g.tenant_id,g.gateway_id,g.credential_version)=
 (r.tenant_id,r.gateway_id,r.gateway_epoch)
 WHERE (r.tenant_id,r.task_id,r.proof_id)=(p_tenant,p_task,p_proof)
 AND g.login_name=session_user AND g.status='ACTIVE' AND g.expires_at>clock_timestamp();
END
$body$
"""


def upgrade() -> None:
    """仅向 Gateway 开放消费及历史回执查询。"""
    op.execute(_DDL)
    op.execute("ALTER TABLE public.execution_consumption_receipts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.execution_consumption_receipts FORCE ROW LEVEL SECURITY")
    tenant = _PREVIOUS._TENANT
    for table, lock_col in (
        ("worker_gateway_principals", "status"),
        ("execution_proof_principals", "revoked_at"),
        ("execution_proof_keys", "expires_at"),
        ("worker_connector_bindings", "revoked_at"),
        ("execution_authority_current", "revoked_at"),
        ("execution_authority_facts", "expires_at"),
        ("outbox_events", "status"),
        ("worker_receipts", "status"),
        ("agent_tasks", "status"),
        ("worker_operation_intents", "registry_id"),
        ("worker_idempotency_keys", "retired_at"),
        ("worker_side_effects", "version,effect_status,updated_at,started_at"),
        ("business_execution_snapshots", "captured_at"),
        ("compiled_provider_requests", "compiled_at"),
        ("worker_permit_commands", "status"),
        ("worker_gateway_leases", "lease_until"),
        ("worker_side_effect_attempts", "permit_state,dispatch_authorized_at"),
        ("execution_approvals", "expires_at"),
        ("execution_decisions", "expires_at"),
        ("execution_proofs", "expires_at"),
        ("execution_proof_revocations", None),
        ("execution_proof_verifications", None),
        ("execution_proof_key_revocations", None),
        ("execution_decision_revocations", None),
        ("execution_approval_revocations", None),
        ("execution_decision_fact_versions", None),
        ("execution_consumption_receipts", None),
    ):
        op.execute(f"GRANT SELECT ON public.{table} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY consumption_read ON public.{table} FOR SELECT TO {_OWNER} USING ({tenant})"
        )
        if lock_col:
            condition = (
                tenant
                if table in ("worker_side_effects", "worker_side_effect_attempts")
                else "false"
            )
            op.execute(f"GRANT UPDATE ({lock_col}) ON public.{table} TO {_OWNER}")
            op.execute(
                f"CREATE POLICY consumption_lock ON public.{table} FOR UPDATE TO {_OWNER} USING ({tenant}) WITH CHECK ({condition})"
            )
    for table in ("worker_side_effect_events", "execution_consumption_receipts"):
        op.execute(f"GRANT INSERT ON public.{table} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY consumption_insert ON public.{table} FOR INSERT TO {_OWNER} WITH CHECK ({tenant})"
        )
    op.execute(f"SET LOCAL ROLE {_OWNER}")
    for ddl, sig in ((_CONSUME, "consume_permit"), (_READ, "read_receipt")):
        op.execute(ddl)
        op.execute(
            f"REVOKE ALL ON FUNCTION execution_consumption_api.{sig}(uuid,uuid,uuid) FROM PUBLIC"
        )
        op.execute(
            f"GRANT EXECUTE ON FUNCTION execution_consumption_api.{sig}(uuid,uuid,uuid) TO gateway_reservation_runtime"
        )
    op.execute("RESET ROLE")


def downgrade() -> None:
    """禁止丢弃一次性消费回执。"""
    raise RuntimeError("Execution consumption is forward-only")

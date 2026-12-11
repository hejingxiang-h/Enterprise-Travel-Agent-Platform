"""持久 Proof、独立验签回执及追加式撤销。"""

# ruff: noqa: E501
from alembic import op

revision = "20261203_29"
down_revision = "20261203_28"
branch_labels = None
depends_on = None

_OWNER = "execution_proof_owner"
_TENANT = "tenant_id::text=pg_catalog.current_setting('app.tenant_id',true)"
_DDL = (
    """CREATE TABLE public.execution_proofs (
      tenant_id uuid NOT NULL, task_id uuid NOT NULL, proof_id uuid NOT NULL, decision_id uuid NOT NULL,
      key_id text NOT NULL, key_version bigint NOT NULL, issuer_id uuid NOT NULL,
      issuer_epoch bigint NOT NULL, issued_at timestamptz NOT NULL, not_before timestamptz NOT NULL,
      expires_at timestamptz NOT NULL, body bytea NOT NULL, body_digest bytea NOT NULL, signature bytea NOT NULL,
      PRIMARY KEY(tenant_id,proof_id), UNIQUE(tenant_id,task_id,proof_id,body_digest),
      CHECK(issued_at<=not_before AND not_before<expires_at),
      CHECK(octet_length(signature)=64 AND octet_length(body)<=8192 AND body_digest=sha256(body)),
      FOREIGN KEY(tenant_id,task_id,decision_id) REFERENCES public.execution_decisions(tenant_id,task_id,decision_id) ON DELETE RESTRICT,
      FOREIGN KEY(tenant_id,task_id,key_id,key_version) REFERENCES public.execution_proof_keys(tenant_id,task_id,key_id,key_version) ON DELETE RESTRICT
    )""",
    """CREATE TABLE public.execution_proof_verifications (
      tenant_id uuid NOT NULL, task_id uuid NOT NULL, proof_id uuid NOT NULL, body_digest bytea NOT NULL,
      verifier_id uuid NOT NULL, verifier_epoch bigint NOT NULL,
      verifier_purpose text NOT NULL DEFAULT 'VERIFIER' CHECK(verifier_purpose='VERIFIER'),
      verified_at timestamptz NOT NULL,
      PRIMARY KEY(tenant_id,proof_id),
      FOREIGN KEY(tenant_id,task_id,proof_id,body_digest)
        REFERENCES public.execution_proofs(tenant_id,task_id,proof_id,body_digest) ON DELETE RESTRICT,
      FOREIGN KEY(tenant_id,task_id,verifier_id,verifier_epoch,verifier_purpose)
        REFERENCES public.execution_proof_principals(tenant_id,task_id,principal_id,credential_epoch,purpose) ON DELETE RESTRICT
    )""",
    """CREATE TABLE public.execution_proof_revocations (
      tenant_id uuid NOT NULL, proof_id uuid NOT NULL, revoked_by uuid NOT NULL, revoked_at timestamptz NOT NULL,
      PRIMARY KEY(tenant_id,proof_id),
      FOREIGN KEY(tenant_id,proof_id) REFERENCES public.execution_proofs(tenant_id,proof_id) ON DELETE RESTRICT
    )""",
)

_LOCALS = """
 caller public.execution_proof_principals%ROWTYPE;
 issuer public.execution_proof_principals%ROWTYPE;
 key_row public.execution_proof_keys%ROWTYPE;
 gateway public.worker_gateway_principals%ROWTYPE;
 d public.execution_decisions%ROWTYPE;
 f record;
 t public.agent_tasks%ROWTYPE;
 snapshot public.business_execution_snapshots%ROWTYPE;
 artifact public.compiled_provider_requests%ROWTYPE;
 intent_row public.worker_operation_intents%ROWTYPE;
 registry_row public.worker_idempotency_keys%ROWTYPE;
 ledger public.worker_side_effects%ROWTYPE;
 lease public.worker_gateway_leases%ROWTYPE;
 attempt public.worker_side_effect_attempts%ROWTYPE;
 permit public.worker_permit_commands%ROWTYPE;
 saved public.execution_proofs%ROWTYPE;
 connector public.worker_connector_bindings%ROWTYPE;
 payload jsonb;
 prefix bytea := convert_to('enterprise-travel/execution-authorization-proof/v2','UTF8')||decode('00','hex');
 fact_rows json[] := ARRAY[]::json[];
 fact_digest bytea;
 edge_start timestamptz := '-infinity'; edge_end timestamptz := 'infinity';
 n timestamptz;
 expires timestamptz;
 start_at timestamptz;
 issued timestamptz;
 quote_version bigint;
 quote_business_version bigint;
"""

_BOUNDARY = """
 IF left(current_database(),11)<>'relay_test_' OR
 p_tenant::text IS DISTINCT FROM current_setting('app.tenant_id',true)
 THEN RAISE insufficient_privilege; END IF;
"""

_VALIDATE = """
 -- 仅作不可变定位，所有会影响授权的条件都在有锁行上重验。
 IF p_body IS NULL OR octet_length(p_body)>8192 OR
    substring(p_body,1,octet_length(prefix)) IS DISTINCT FROM prefix THEN RAISE invalid_parameter_value; END IF;
 payload := convert_from(substring(p_body,octet_length(prefix)+1),'UTF8')::jsonb;
 IF payload->>'algorithm' IS DISTINCT FROM 'Ed25519' OR payload->'version' IS DISTINCT FROM '2'::jsonb
 THEN RAISE invalid_parameter_value; END IF;
 payload := payload->'payload';
 IF payload->>'tenant_id' IS DISTINCT FROM p_tenant::text OR payload->>'task_id' IS DISTINCT FROM p_task::text
 THEN RAISE insufficient_privilege; END IF;
 SELECT x.* INTO d FROM public.execution_decisions x
 WHERE (x.tenant_id,x.task_id,x.decision_id)=(p_tenant,p_task,(payload->>'decision_id')::uuid);
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT x.* INTO ledger FROM public.worker_side_effects x
 WHERE (x.tenant_id,x.task_id,x.id)=(p_tenant,p_task,d.ledger_id);
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 -- 01：Gateway → Proof ISSUER → Proof VERIFIER。
 SELECT x.* INTO gateway FROM public.worker_gateway_principals x
 WHERE (x.tenant_id,x.gateway_id)=(p_tenant,(payload->>'gateway_id')::uuid) FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT x.* INTO issuer FROM public.execution_proof_principals x
 WHERE (x.tenant_id,x.task_id,x.principal_id,x.credential_epoch,x.purpose)=
    (p_tenant,p_task,(payload->>'issuer_id')::uuid,(payload->>'issuer_credential_epoch')::bigint,'ISSUER') FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 IF p_verify THEN
   SELECT x.* INTO caller FROM public.execution_proof_principals x
   WHERE (x.tenant_id,x.task_id,x.login_name,x.purpose)=(p_tenant,p_task,session_user,'VERIFIER') FOR SHARE;
   IF NOT FOUND OR caller.principal_id=issuer.principal_id THEN RAISE insufficient_privilege; END IF;
 ELSE
   IF issuer.login_name<>session_user THEN RAISE insufficient_privilege; END IF;
   caller := issuer;
 END IF;
 -- 02：公钥 → 连接器 → 权威事实锚。Artifact 身份不可变，10b 再保护父行。
 SELECT x.* INTO key_row FROM public.execution_proof_keys x
 WHERE (x.tenant_id,x.task_id,x.key_id,x.key_version)=
   (p_tenant,p_task,payload->>'signing_key_id',(payload->>'signing_key_version')::bigint) FOR SHARE;
 IF NOT FOUND OR (key_row.issuer_id,key_row.issuer_credential_epoch) IS DISTINCT FROM
    (issuer.principal_id,issuer.credential_epoch)
 THEN RAISE insufficient_privilege; END IF;
 SELECT x.* INTO connector FROM public.worker_connector_bindings x
 WHERE (x.tenant_id,x.connector_id,x.connector_version,x.provider,x.provider_account_ref,x.operation_type)=
   (p_tenant,payload->>'connector_id',payload->>'connector_version',payload->>'provider_id',
    payload->>'provider_account_id',payload->>'operation_type') FOR SHARE;
 IF NOT FOUND OR connector.revoked_at IS NOT NULL THEN RAISE insufficient_privilege; END IF;
 FOR f IN SELECT r.fact_kind,r.subject_id,r.fact_version,c.revoked_at,c.fact_version AS current_version,
                v.source_id,v.content_digest,v.not_before,v.expires_at,v.body
 FROM public.execution_decision_fact_versions r
 JOIN public.execution_authority_current c ON (c.tenant_id,c.task_id,c.fact_kind,c.subject_id)=
    (r.tenant_id,r.task_id,r.fact_kind,r.subject_id)
 JOIN public.execution_authority_facts v ON (v.tenant_id,v.task_id,v.fact_kind,v.subject_id,v.fact_version)=
    (r.tenant_id,r.task_id,r.fact_kind,r.subject_id,r.fact_version)
 WHERE (r.tenant_id,r.task_id,r.decision_id)=(p_tenant,p_task,d.decision_id)
 ORDER BY r.fact_kind,r.subject_id FOR SHARE OF c FOR KEY SHARE OF v
 LOOP
   IF f.revoked_at IS NOT NULL OR f.fact_version<>f.current_version THEN RAISE insufficient_privilege; END IF;
   edge_start := greatest(edge_start,f.not_before); edge_end := least(edge_end,f.expires_at);
   IF f.fact_kind='QUOTE' THEN
      quote_version := f.fact_version;
      quote_business_version := (f.body->>'quote_version')::bigint;
   END IF;
   fact_rows := array_append(fact_rows,json_build_array(f.fact_kind,f.subject_id,f.fact_version,
                  f.source_id,encode(f.content_digest,'hex')));
 END LOOP;
 IF cardinality(fact_rows)<>(CASE WHEN d.approval_id IS NULL THEN 5 ELSE 6 END)
 THEN RAISE insufficient_privilege; END IF;
 fact_digest := sha256(convert_to('enterprise-travel/decision-authority-facts/v1','UTF8')||decode('00','hex')||
   convert_to(replace(array_to_json(fact_rows)::text,' ',''),'UTF8'));
 -- 06 → 08 → 09 → 10 → 10a → 10b → 11 → 12 → 13 → 16 Approval → 16 Decision。
 SELECT x.* INTO t FROM public.agent_tasks x WHERE (x.tenant_id,x.id)=(p_tenant,p_task) FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT x.* INTO intent_row FROM public.worker_operation_intents x
 WHERE (x.tenant_id,x.task_id,x.operation_id,x.registry_id,x.origin_event_id)=
       (p_tenant,p_task,ledger.operation_id,ledger.idempotency_key_id,ledger.event_id) FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT x.* INTO registry_row FROM public.worker_idempotency_keys x
 WHERE (x.tenant_id,x.owner_task_id,x.id,x.owner_event_id)=(p_tenant,p_task,intent_row.registry_id,intent_row.origin_event_id)
 FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT x.* INTO ledger FROM public.worker_side_effects x
 WHERE (x.tenant_id,x.task_id,x.id,x.operation_id,x.idempotency_key_id,x.event_id)=
       (p_tenant,p_task,d.ledger_id,intent_row.operation_id,registry_row.id,registry_row.owner_event_id) FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT x.* INTO snapshot FROM public.business_execution_snapshots x
 WHERE (x.tenant_id,x.task_id,x.ledger_id,x.snapshot_id)=(p_tenant,p_task,d.ledger_id,d.snapshot_id) FOR KEY SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 IF (snapshot.business_fingerprint,snapshot.fingerprint_version,snapshot.fingerprint_key_version,
     snapshot.parameter_contract_version,snapshot.snapshot_version,snapshot.object_version_ref)
    IS DISTINCT FROM (intent_row.request_fingerprint,intent_row.fingerprint_version,intent_row.fingerprint_key_version,
        intent_row.parameter_contract_version,intent_row.parameter_snapshot_version,intent_row.parameter_snapshot_ref)
    OR snapshot.business_fingerprint<>registry_row.request_fingerprint
 THEN RAISE insufficient_privilege; END IF;
 SELECT x.* INTO artifact FROM public.compiled_provider_requests x
 WHERE (x.tenant_id,x.task_id,x.ledger_id,x.snapshot_id,x.artifact_id)=
   (p_tenant,p_task,d.ledger_id,d.snapshot_id,d.artifact_id) FOR KEY SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT x.* INTO permit FROM public.worker_permit_commands x
 WHERE (x.tenant_id,x.task_id,x.ledger_id,x.permit_id)=(p_tenant,p_task,d.ledger_id,d.permit_id) FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT x.* INTO lease FROM public.worker_gateway_leases x
 WHERE (x.tenant_id,x.ledger_id)=(p_tenant,d.ledger_id) FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT x.* INTO attempt FROM public.worker_side_effect_attempts x
 WHERE (x.tenant_id,x.task_id,x.ledger_id,x.generation,x.permit_id)=
 (p_tenant,p_task,d.ledger_id,d.generation,d.permit_id) FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 IF d.approval_id IS NOT NULL THEN
   PERFORM 1 FROM public.execution_approvals x
   WHERE (x.tenant_id,x.approval_id)=(p_tenant,d.approval_id) AND x.expires_at>clock_timestamp() FOR SHARE;
   IF NOT FOUND OR EXISTS(SELECT 1 FROM public.execution_approval_revocations r
        WHERE (r.tenant_id,r.approval_id)=(p_tenant,d.approval_id)) THEN RAISE insufficient_privilege; END IF;
 END IF;
 PERFORM 1 FROM public.execution_decisions x WHERE (x.tenant_id,x.decision_id)=(p_tenant,d.decision_id) FOR SHARE;
 IF NOT FOUND OR EXISTS(SELECT 1 FROM public.execution_decision_revocations r
       WHERE (r.tenant_id,r.decision_id)=(p_tenant,d.decision_id)) THEN RAISE insufficient_privilege; END IF;
 n := clock_timestamp();
 issued := (payload->>'issued_at')::timestamptz;
 start_at := (payload->>'not_before')::timestamptz;
 expires := (payload->>'expires_at')::timestamptz;
 IF issued IS NULL OR start_at IS NULL OR expires IS NULL OR NOT (d.decided_at<=issued AND issued<=start_at AND start_at<=n AND n<expires)
   OR expires>least(d.expires_at,issuer.expires_at,caller.expires_at,key_row.expires_at,
        gateway.expires_at,lease.lease_until,attempt.lease_until,t.deadline,t.lease_until,permit.expires_at,registry_row.expires_at,edge_end)
   OR caller.revoked_at IS NOT NULL OR issuer.revoked_at IS NOT NULL OR gateway.status<>'ACTIVE'
   OR issued<key_row.not_before OR n<edge_start OR lease.released_at IS NOT NULL
   OR t.lease_until IS NULL OR t.status<>'RUNNING' OR t.cancel_requested OR t.actor_id<>d.requester_id
   OR registry_row.retired_at IS NOT NULL
   OR ledger.effect_status<>'PENDING' OR (ledger.version,ledger.current_generation) IS DISTINCT FROM (d.ledger_version,d.generation)
   OR permit.status<>'APPLIED' OR permit.applied_generation IS DISTINCT FROM d.generation
   OR attempt.legacy_without_command OR attempt.command_permit_id IS DISTINCT FROM d.permit_id
   OR attempt.permit_state<>'RESERVED' OR attempt.task_fence<>t.fence
   OR (attempt.gateway_id,attempt.gateway_fence) IS DISTINCT FROM (lease.gateway_id,lease.gateway_fence)
   OR gateway.gateway_id<>lease.gateway_id
   OR EXISTS(SELECT 1 FROM public.execution_proof_key_revocations r WHERE
       (r.tenant_id,r.task_id,r.key_id,r.key_version)=(p_tenant,p_task,key_row.key_id,key_row.key_version))
 THEN RAISE insufficient_privilege; END IF;
 IF ROW(payload->>'ledger_id',payload->>'snapshot_id',payload->>'artifact_id',payload->>'permit_id',
        payload->>'generation',payload->>'expected_ledger_version',payload->>'task_fence',payload->>'gateway_fence',
        payload->>'gateway_credential_epoch',payload->>'policy_version',payload->>'decision_kind',payload->>'approval_id',
        payload->>'authority_facts_digest',payload->>'authorized_amount_minor',payload->>'authorized_currency',
        payload->>'quote_fact_version',payload->>'authorized_quote_version') IS DISTINCT FROM
    ROW(d.ledger_id::text,d.snapshot_id::text,d.artifact_id::text,d.permit_id::text,d.generation::text,
        d.ledger_version::text,t.fence::text,lease.gateway_fence::text,gateway.credential_version::text,d.policy_version::text,
        d.decision_kind,d.approval_id::text,encode(fact_digest,'hex'),d.amount_minor::text,d.currency,
        quote_version::text,quote_business_version::text) OR quote_business_version IS NULL
    OR ROW(payload->>'business_fingerprint',payload->>'fingerprint_version',payload->>'fingerprint_key_version',
           payload->>'operation_type',payload->>'operation_scope',payload->>'provider_request_digest',
           payload->>'artifact_envelope_digest',payload->>'connector_id',payload->>'connector_version',
           payload->>'connector_build_digest',payload->>'canonical_version',payload->>'provider_id',payload->>'provider_account_id')
       IS DISTINCT FROM ROW(encode(snapshot.business_fingerprint,'hex'),snapshot.fingerprint_version::text,
           snapshot.fingerprint_key_version::text,snapshot.operation_type,snapshot.operation_scope,
           encode(artifact.request_digest,'hex'),encode(artifact.envelope_digest,'hex'),artifact.connector_id,
           artifact.connector_version,encode(artifact.build_digest,'hex'),artifact.canonical_version::text,
           artifact.provider,artifact.provider_account_ref)
    OR connector.build_digest<>artifact.build_digest OR payload->>'policy_id' IS DISTINCT FROM d.ledger_id::text
 THEN RAISE insufficient_privilege; END IF;
"""

_CORE = f"""
CREATE FUNCTION execution_proof_api.write_bound(
 p_tenant uuid,p_task uuid,p_body bytea,p_signature bytea,p_verify boolean,p_observed_key_digest bytea
) RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp SET lock_timeout='2s' AS $body$
DECLARE {_LOCALS}
 p_id uuid;
 prior public.execution_proof_verifications%ROWTYPE;
BEGIN
 {_BOUNDARY}
 {_VALIDATE}
 p_id := (payload->>'proof_id')::uuid;
 IF octet_length(p_signature) IS DISTINCT FROM 64 OR p_id IS NULL THEN RAISE invalid_parameter_value; END IF;
 IF NOT p_verify THEN
   INSERT INTO public.execution_proofs VALUES(p_tenant,p_task,p_id,d.decision_id,key_row.key_id,key_row.key_version,
     issuer.principal_id,issuer.credential_epoch,issued,start_at,expires,p_body,sha256(p_body),p_signature)
   ON CONFLICT(tenant_id,proof_id) DO NOTHING;
   IF FOUND THEN RETURN p_id; END IF;
 END IF;
 SELECT p.* INTO saved FROM public.execution_proofs p
 WHERE (p.tenant_id,p.task_id,p.proof_id)=(p_tenant,p_task,p_id) FOR SHARE;
 IF NOT FOUND OR (saved.body,saved.signature) IS DISTINCT FROM (p_body,p_signature)
 THEN RAISE unique_violation USING MESSAGE='Proof content conflict'; END IF;
 IF EXISTS(SELECT 1 FROM public.execution_proof_revocations r WHERE (r.tenant_id,r.proof_id)=(p_tenant,p_id))
 THEN RAISE insufficient_privilege; END IF;
 IF p_verify THEN
   -- 真实 Ed25519 验签在独立 verifier 内完成，登记锁定同一正文及公钥版本。
   IF p_observed_key_digest IS DISTINCT FROM sha256(key_row.public_key) THEN RAISE insufficient_privilege; END IF;
   INSERT INTO public.execution_proof_verifications
     (tenant_id,task_id,proof_id,body_digest,verifier_id,verifier_epoch,verified_at)
   VALUES(p_tenant,p_task,p_id,saved.body_digest,caller.principal_id,caller.credential_epoch,n)
   ON CONFLICT(tenant_id,proof_id) DO NOTHING;
   IF NOT FOUND THEN
     SELECT v.* INTO prior FROM public.execution_proof_verifications v WHERE (v.tenant_id,v.proof_id)=(p_tenant,p_id);
     IF NOT FOUND OR (prior.verifier_id,prior.verifier_epoch) IS DISTINCT FROM (caller.principal_id,caller.credential_epoch)
     THEN RAISE unique_violation USING MESSAGE='Proof verification conflict'; END IF;
   END IF;
 END IF;
 RETURN p_id;
END
$body$
"""

_REVOKE = f"""
CREATE FUNCTION execution_proof_api.revoke(p_tenant uuid,p_task uuid,p_proof uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp SET lock_timeout='2s' AS $body$
DECLARE caller public.execution_proof_principals%ROWTYPE; n timestamptz;
BEGIN
 {_BOUNDARY}
 SELECT x.* INTO caller FROM public.execution_proof_principals x
 WHERE (x.tenant_id,x.task_id,x.login_name,x.purpose)=(p_tenant,p_task,session_user,'KEY_ADMIN') FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 PERFORM 1 FROM public.execution_proofs x WHERE (x.tenant_id,x.task_id,x.proof_id)=(p_tenant,p_task,p_proof)
 FOR NO KEY UPDATE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 n:=clock_timestamp();
 IF caller.revoked_at IS NOT NULL OR caller.expires_at<=n THEN RAISE insufficient_privilege; END IF;
 INSERT INTO public.execution_proof_revocations VALUES(p_tenant,p_proof,caller.principal_id,n)
 ON CONFLICT DO NOTHING;
END
$body$
"""


_MATERIAL = f"""
CREATE FUNCTION execution_proof_api.read_material(p_tenant uuid,p_task uuid,p_decision uuid)
RETURNS TABLE(snapshot_ref text,artifact_ref text,registry_fingerprint bytea,
 registry_fingerprint_version smallint,registry_fingerprint_key_version smallint,bound_facts jsonb)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp SET lock_timeout='2s' AS $body$
BEGIN
 {_BOUNDARY}
 -- 只定位待复核资料。发行者结束此事务后执行 I/O，正式登记重新取锁。
 PERFORM 1 FROM public.execution_proof_principals x WHERE
 (x.tenant_id,x.task_id,x.login_name,x.purpose)=(p_tenant,p_task,session_user,'ISSUER')
 AND x.expires_at>clock_timestamp() AND x.revoked_at IS NULL;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 RETURN QUERY SELECT s.object_version_ref,a.artifact_version_ref,k.request_fingerprint,
   k.fingerprint_version,k.fingerprint_key_version,
   (SELECT jsonb_agg(jsonb_build_object('kind',f.fact_kind,'subject_id',f.subject_id,
               'version',f.fact_version,'source_id',f.source_id,'content_digest',encode(f.content_digest,'hex'))
               ORDER BY f.fact_kind,f.subject_id)
    FROM public.execution_decision_fact_versions r JOIN public.execution_authority_facts f ON
    (r.tenant_id,r.task_id,r.fact_kind,r.subject_id,r.fact_version)=
    (f.tenant_id,f.task_id,f.fact_kind,f.subject_id,f.fact_version)
    WHERE (r.tenant_id,r.task_id,r.decision_id)=(d.tenant_id,d.task_id,d.decision_id))
 FROM public.execution_decisions d
 JOIN public.business_execution_snapshots s ON
 (s.tenant_id,s.task_id,s.ledger_id,s.snapshot_id)=(d.tenant_id,d.task_id,d.ledger_id,d.snapshot_id)
 JOIN public.compiled_provider_requests a ON
 (a.tenant_id,a.task_id,a.ledger_id,a.snapshot_id,a.artifact_id)=
 (d.tenant_id,d.task_id,d.ledger_id,d.snapshot_id,d.artifact_id)
 JOIN public.worker_idempotency_keys k ON
 (k.tenant_id,k.owner_task_id,k.id)=(s.tenant_id,s.task_id,s.registry_id)
 WHERE (d.tenant_id,d.task_id,d.decision_id)=(p_tenant,p_task,p_decision)
 AND d.expires_at>clock_timestamp() AND NOT EXISTS (SELECT 1 FROM public.execution_decision_revocations r
 WHERE (r.tenant_id,r.decision_id)=(p_tenant,p_decision));
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
END
$body$
"""


def upgrade() -> None:
    """设置独立最小权限，Issuer 和 Verifier 使用不同受限函数。"""
    for ddl in _DDL:
        op.execute(ddl)
    for name in (
        "execution_proofs",
        "execution_proof_verifications",
        "execution_proof_revocations",
    ):
        op.execute(f"ALTER TABLE public.{name} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{name} FORCE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON public.{name} FROM PUBLIC")
        op.execute(f"GRANT INSERT ON public.{name} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY proof_append ON public.{name} FOR INSERT TO {_OWNER} WITH CHECK ({_TENANT})"
        )
    for name, column in (
        ("worker_gateway_principals", "status"),
        ("execution_proof_principals", "revoked_at"),
        ("execution_proof_keys", "expires_at"),
        ("worker_connector_bindings", "revoked_at"),
        ("execution_authority_current", "revoked_at"),
        ("execution_authority_facts", "expires_at"),
        ("agent_tasks", "status"),
        ("worker_operation_intents", "registry_id"),
        ("worker_idempotency_keys", "retired_at"),
        ("worker_side_effects", "version"),
        ("business_execution_snapshots", "captured_at"),
        ("compiled_provider_requests", "compiled_at"),
        ("worker_permit_commands", "status"),
        ("worker_gateway_leases", "lease_until"),
        ("worker_side_effect_attempts", "permit_state"),
        ("execution_approvals", "expires_at"),
        ("execution_decisions", "expires_at"),
        ("execution_proofs", "expires_at"),
        ("execution_proof_revocations", None),
        ("execution_proof_verifications", None),
        ("execution_proof_key_revocations", None),
        ("execution_decision_revocations", None),
        ("execution_approval_revocations", None),
        ("execution_decision_fact_versions", None),
    ):
        op.execute(f"GRANT SELECT ON public.{name} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY proof_read ON public.{name} FOR SELECT TO {_OWNER} USING ({_TENANT})"
        )
        if column is not None:
            op.execute(f"GRANT UPDATE ({column}) ON public.{name} TO {_OWNER}")
            op.execute(
                f"CREATE POLICY proof_lock ON public.{name} FOR UPDATE TO {_OWNER} USING ({_TENANT}) WITH CHECK (false)"
            )
    op.execute(f"SET LOCAL ROLE {_OWNER}")
    op.execute(_CORE)
    op.execute(
        "REVOKE ALL ON FUNCTION execution_proof_api.write_bound(uuid,uuid,bytea,bytea,boolean,bytea) FROM PUBLIC"
    )
    for name, role, params, args in (
        ("register", "execution_proof_issuer", "uuid,uuid,bytea,bytea", "$1,$2,$3,$4,false,NULL"),
        (
            "record_verification",
            "execution_proof_verifier",
            "uuid,uuid,bytea,bytea,bytea",
            "$1,$2,$3,$4,true,$5",
        ),
    ):
        op.execute(
            f"CREATE FUNCTION execution_proof_api.{name}({params}) RETURNS uuid LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$ SELECT execution_proof_api.write_bound({args}) $$"
        )
        op.execute(f"REVOKE ALL ON FUNCTION execution_proof_api.{name}({params}) FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION execution_proof_api.{name}({params}) TO {role}")
    op.execute(_REVOKE)
    op.execute("REVOKE ALL ON FUNCTION execution_proof_api.revoke(uuid,uuid,uuid) FROM PUBLIC")
    op.execute(
        "GRANT EXECUTE ON FUNCTION execution_proof_api.revoke(uuid,uuid,uuid) TO execution_proof_key_admin"
    )
    op.execute(_MATERIAL)
    op.execute(
        "REVOKE ALL ON FUNCTION execution_proof_api.read_material(uuid,uuid,uuid) FROM PUBLIC"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION execution_proof_api.read_material(uuid,uuid,uuid) TO execution_proof_issuer"
    )
    op.execute("RESET ROLE")


def downgrade() -> None:
    """已签发和撤销历史只能向前维护。"""
    raise RuntimeError("Execution proof history is forward-only")

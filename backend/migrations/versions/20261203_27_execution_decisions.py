"""原子绑定已预约许可、隔离权威事实及审批决定。"""

# ruff: noqa: E501
from alembic import op

revision = "20261203_27"
down_revision = "20261203_26"
branch_labels = None
depends_on = None

_OWNER = "execution_decision_owner"
_TENANT = "tenant_id::text=pg_catalog.current_setting('app.tenant_id',true)"

_DDL = (
    """CREATE TABLE public.execution_decisions (
      tenant_id uuid NOT NULL, decision_id uuid NOT NULL, task_id uuid NOT NULL, ledger_id uuid NOT NULL,
      snapshot_id uuid NOT NULL, artifact_id uuid NOT NULL, approval_id uuid,
      permit_id uuid NOT NULL, generation bigint NOT NULL, ledger_version bigint NOT NULL,
      requester_id uuid NOT NULL, executor_id uuid NOT NULL, decided_by uuid NOT NULL,
      policy_version bigint NOT NULL, decision_kind text NOT NULL, amount_minor bigint NOT NULL,
      currency text NOT NULL, request_digest bytea NOT NULL, business_fingerprint bytea NOT NULL,
      decided_at timestamptz NOT NULL, expires_at timestamptz NOT NULL,
      PRIMARY KEY(tenant_id,decision_id), UNIQUE(tenant_id,permit_id),
      UNIQUE(tenant_id,task_id,decision_id),
      UNIQUE(tenant_id,task_id,ledger_id,generation,permit_id,snapshot_id,artifact_id,decision_id),
      CHECK ((decision_kind='MANUAL' AND approval_id IS NOT NULL) OR
             (decision_kind='POLICY_EXEMPTION' AND approval_id IS NULL)),
      CHECK (generation>0 AND ledger_version>0 AND policy_version>0 AND amount_minor>0 AND expires_at>decided_at),
      CHECK (requester_id<>executor_id AND octet_length(request_digest)=32 AND octet_length(business_fingerprint)=32),
      FOREIGN KEY(tenant_id,task_id,ledger_id,snapshot_id,artifact_id)
        REFERENCES public.compiled_provider_requests(tenant_id,task_id,ledger_id,snapshot_id,artifact_id) ON DELETE RESTRICT,
      FOREIGN KEY(tenant_id,task_id,ledger_id,snapshot_id,artifact_id,approval_id)
        REFERENCES public.execution_approvals(tenant_id,task_id,ledger_id,snapshot_id,artifact_id,approval_id) ON DELETE RESTRICT,
      FOREIGN KEY(tenant_id,task_id,ledger_id,permit_id)
        REFERENCES public.worker_permit_commands(tenant_id,task_id,ledger_id,permit_id) ON DELETE RESTRICT,
      FOREIGN KEY(tenant_id,ledger_id,generation,permit_id)
        REFERENCES public.worker_side_effect_attempts(tenant_id,ledger_id,generation,permit_id) ON DELETE RESTRICT
    )""",
    """CREATE TABLE public.execution_decision_fact_versions (
      tenant_id uuid NOT NULL, task_id uuid NOT NULL, decision_id uuid NOT NULL,
      fact_kind text NOT NULL, subject_id uuid NOT NULL, fact_version bigint NOT NULL,
      PRIMARY KEY(tenant_id,decision_id,fact_kind,subject_id),
      FOREIGN KEY(tenant_id,task_id,decision_id)
        REFERENCES public.execution_decisions(tenant_id,task_id,decision_id) ON DELETE RESTRICT,
      FOREIGN KEY(tenant_id,task_id,fact_kind,subject_id,fact_version)
        REFERENCES public.execution_authority_facts(tenant_id,task_id,fact_kind,subject_id,fact_version) ON DELETE RESTRICT
    )""",
    """CREATE TABLE public.execution_decision_revocations (
      tenant_id uuid NOT NULL, decision_id uuid NOT NULL, revoked_by uuid NOT NULL, revoked_at timestamptz NOT NULL,
      PRIMARY KEY(tenant_id,decision_id),
      FOREIGN KEY(tenant_id,decision_id) REFERENCES public.execution_decisions(tenant_id,decision_id) ON DELETE RESTRICT
    )""",
)

_AUTH = """
 IF left(current_database(),11)<>'relay_test_' OR
    p_tenant::text IS DISTINCT FROM current_setting('app.tenant_id',true)
 THEN RAISE insufficient_privilege; END IF;
 SELECT s.* INTO scope FROM public.execution_authority_scopes s
 WHERE (s.tenant_id,s.task_id,s.login_name)=(p_tenant,p_task,session_user) FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
"""

_CREATE = f"""
CREATE FUNCTION execution_decision_api.record(
 p_tenant uuid,p_task uuid,p_ledger uuid,p_snapshot uuid,p_artifact uuid,p_permit uuid,
 p_approval uuid,p_expected_versions bigint[]
) RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp SET lock_timeout='2s' AS $body$
DECLARE
 scope public.execution_authority_scopes%ROWTYPE;
 task_row public.agent_tasks%ROWTYPE;
 ledger_row public.worker_side_effects%ROWTYPE;
 artifact public.compiled_provider_requests%ROWTYPE;
 approval public.execution_approvals%ROWTYPE;
 permit public.worker_permit_commands%ROWTYPE;
 attempt public.worker_side_effect_attempts%ROWTYPE;
 existing public.execution_decisions%ROWTYPE;
 f record;
 requester uuid;
 executor uuid;
 actor_count integer;
 identity_doc jsonb;
 role_doc jsonb;
 budget_doc jsonb;
 quote_doc jsonb;
 policy_doc jsonb;
 earliest timestamptz := '-infinity';
 latest timestamptz := 'infinity';
 fingerprint bytea;
 amount bigint;
 currency text;
 found_count integer := 0;
 v_id uuid;
 v_now timestamptz;
BEGIN
 {_AUTH}
 IF array_ndims(p_expected_versions) IS DISTINCT FROM 1 OR array_lower(p_expected_versions,1)<>1
    OR cardinality(p_expected_versions)<>5 OR array_position(p_expected_versions,NULL) IS NOT NULL
 THEN RAISE invalid_parameter_value; END IF;
 SELECT t.actor_id INTO requester FROM public.agent_tasks t WHERE (t.tenant_id,t.id)=(p_tenant,p_task);
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 executor := scope.principal_id;
 IF executor=requester THEN RAISE insufficient_privilege; END IF;
 IF p_approval IS NOT NULL THEN
   -- 定位先读已提交不可变审批；正式授权在 16 保护撤销锚后才判断。
   SELECT a.* INTO approval FROM public.execution_approvals a
   WHERE (a.tenant_id,a.task_id,a.ledger_id,a.snapshot_id,a.artifact_id,a.approval_id)=
   (p_tenant,p_task,p_ledger,p_snapshot,p_artifact,p_approval);
   IF NOT FOUND OR approval.executor_id<>executor OR approval.requester_id<>requester
   THEN RAISE insufficient_privilege; END IF;
 END IF;
 SELECT count(*) INTO actor_count FROM (
    SELECT u.id FROM public.users u WHERE u.tenant_id=p_tenant AND u.status='ACTIVE'
      AND u.id IN (requester,executor,approval.approver_id) ORDER BY u.id FOR SHARE
 ) members;
 IF actor_count<>(CASE WHEN p_approval IS NULL THEN 2 ELSE 3 END) THEN RAISE insufficient_privilege; END IF;
 -- 02：先确定完整集合，按类别、主体排序，保护锚点 S 与关联版本 K。
 FOR f IN
   SELECT c.fact_kind,c.subject_id,c.fact_version,c.revoked_at,v.body,v.not_before,v.expires_at,w.expected
   FROM (VALUES ('IDENTITY',p_ledger,p_expected_versions[1]),('ROLE',requester,p_expected_versions[2]),
      ('BUDGET',p_ledger,p_expected_versions[3]),('QUOTE',p_ledger,p_expected_versions[4]),
      ('POLICY',p_ledger,p_expected_versions[5]),('ROLE',approval.approver_id,approval.role_version)
   ) w(kind,subject,expected)
   JOIN public.execution_authority_current c ON
     (c.tenant_id,c.task_id,c.fact_kind,c.subject_id)=(p_tenant,p_task,w.kind,w.subject)
   JOIN public.execution_authority_facts v ON
     (v.tenant_id,v.task_id,v.fact_kind,v.subject_id,v.fact_version)=
     (c.tenant_id,c.task_id,c.fact_kind,c.subject_id,c.fact_version)
   ORDER BY c.fact_kind,c.subject_id FOR SHARE OF c FOR KEY SHARE OF v
 LOOP
   found_count := found_count+1;
   IF f.revoked_at IS NOT NULL OR f.fact_version IS DISTINCT FROM f.expected THEN RAISE insufficient_privilege; END IF;
   earliest := greatest(earliest,f.not_before); latest := least(latest,f.expires_at);
   CASE f.fact_kind
     WHEN 'IDENTITY' THEN identity_doc := f.body;
     WHEN 'BUDGET' THEN budget_doc := f.body;
     WHEN 'QUOTE' THEN quote_doc := f.body;
     WHEN 'POLICY' THEN policy_doc := f.body;
     WHEN 'ROLE' THEN
       IF f.subject_id=requester THEN role_doc := f.body;
       ELSIF f.body->>'role' IS DISTINCT FROM 'TRAVEL_APPROVER' THEN RAISE insufficient_privilege; END IF;
   END CASE;
 END LOOP;
 IF found_count<>(CASE WHEN p_approval IS NULL THEN 5 ELSE 6 END) THEN RAISE insufficient_privilege; END IF;
 SELECT t.* INTO task_row FROM public.agent_tasks t WHERE (t.tenant_id,t.id)=(p_tenant,p_task) FOR SHARE;
 IF NOT FOUND OR task_row.actor_id<>requester THEN RAISE insufficient_privilege; END IF;
 SELECT l.* INTO ledger_row FROM public.worker_side_effects l
 WHERE (l.tenant_id,l.task_id,l.id)=(p_tenant,p_task,p_ledger) FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT s.business_fingerprint INTO fingerprint FROM public.business_execution_snapshots s
 WHERE (s.tenant_id,s.task_id,s.ledger_id,s.snapshot_id,s.operation_id,s.registry_id)=
 (p_tenant,p_task,p_ledger,p_snapshot,ledger_row.operation_id,ledger_row.idempotency_key_id) FOR KEY SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT a.* INTO artifact FROM public.compiled_provider_requests a
 WHERE (a.tenant_id,a.task_id,a.ledger_id,a.snapshot_id,a.artifact_id)=(p_tenant,p_task,p_ledger,p_snapshot,p_artifact)
 FOR KEY SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT c.* INTO permit FROM public.worker_permit_commands c
 WHERE (c.tenant_id,c.task_id,c.ledger_id,c.permit_id)=(p_tenant,p_task,p_ledger,p_permit) FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT a.* INTO attempt FROM public.worker_side_effect_attempts a
 WHERE (a.tenant_id,a.task_id,a.ledger_id,a.generation,a.permit_id)=
 (p_tenant,p_task,p_ledger,ledger_row.current_generation,p_permit) FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 IF p_approval IS NOT NULL THEN
   PERFORM 1 FROM public.execution_approvals a WHERE (a.tenant_id,a.approval_id)=(p_tenant,p_approval) FOR SHARE;
   IF NOT FOUND OR EXISTS(SELECT 1 FROM public.execution_approval_revocations x WHERE (x.tenant_id,x.approval_id)=(p_tenant,p_approval))
      OR approval.policy_version<>p_expected_versions[5] OR approval.request_digest<>artifact.request_digest
      OR approval.business_fingerprint<>fingerprint
   THEN RAISE insufficient_privilege; END IF;
   latest := least(latest,approval.expires_at);
 END IF;
 v_now := clock_timestamp();
 latest := least(latest,scope.expires_at,task_row.deadline,task_row.lease_until,permit.expires_at,attempt.lease_until);
 IF scope.revoked_at IS NOT NULL OR v_now<earliest OR v_now>=latest
   OR task_row.status<>'RUNNING' OR task_row.cancel_requested OR task_row.lease_until IS NULL
   OR task_row.fence<>attempt.task_fence OR ledger_row.effect_status<>'PENDING'
   OR permit.status<>'APPLIED' OR permit.applied_generation IS DISTINCT FROM attempt.generation
   OR ledger_row.version<>permit.expected_version+1 OR attempt.permit_state<>'RESERVED'
   OR attempt.legacy_without_command OR attempt.command_permit_id IS DISTINCT FROM p_permit
 THEN RAISE insufficient_privilege; END IF;

 -- 不接收调用方策略结果，直接按持久事实的范围计算。
 IF identity_doc->>'requester_id' IS DISTINCT FROM requester::text
    OR identity_doc->>'executor_id' IS DISTINCT FROM executor::text
    OR role_doc->>'role' IS DISTINCT FROM 'TRAVEL_REQUESTER'
    OR artifact.operation_type<>'BOOK_FLIGHT'
    OR ROW(artifact.provider,artifact.provider_account_ref,artifact.connector_version)
       IS DISTINCT FROM ROW(ledger_row.provider,ledger_row.provider_account_ref,ledger_row.connector_version)
    OR ROW(artifact.provider_account_ref,artifact.connector_id,artifact.connector_version,encode(artifact.request_digest,'hex'))
       IS DISTINCT FROM ROW(quote_doc->>'provider_account',quote_doc->>'connector_id',quote_doc->>'connector_version',quote_doc->>'request_digest')
    OR ROW(artifact.operation_type,artifact.provider_account_ref,artifact.connector_id,artifact.connector_version)
       IS DISTINCT FROM ROW(policy_doc->>'operation',policy_doc->>'provider_account',policy_doc->>'connector_id',policy_doc->>'connector_version')
    OR jsonb_typeof(quote_doc->'amount_minor') IS DISTINCT FROM 'number'
    OR jsonb_typeof(budget_doc->'available_minor') IS DISTINCT FROM 'number'
    OR jsonb_typeof(policy_doc->'max_minor') IS DISTINCT FROM 'number'
    OR (p_approval IS NULL AND policy_doc->'allow_exemption' IS DISTINCT FROM 'true'::jsonb)
 THEN RAISE insufficient_privilege; END IF;
 amount := (quote_doc->>'amount_minor')::bigint;
 currency := quote_doc->>'currency';
 IF amount<=0 OR amount>least((budget_doc->>'available_minor')::bigint,(policy_doc->>'max_minor')::bigint)
    OR currency IS NULL OR currency !~ '^[A-Z]{{3}}$'
    OR currency IS DISTINCT FROM budget_doc->>'currency' OR currency IS DISTINCT FROM policy_doc->>'currency'
 THEN RAISE insufficient_privilege; END IF;

 v_id := gen_random_uuid();
 INSERT INTO public.execution_decisions (
  tenant_id,decision_id,task_id,ledger_id,snapshot_id,artifact_id,approval_id,permit_id,generation,ledger_version,
  requester_id,executor_id,decided_by,policy_version,decision_kind,amount_minor,currency,request_digest,
  business_fingerprint,decided_at,expires_at
 ) VALUES (p_tenant,v_id,p_task,p_ledger,p_snapshot,p_artifact,p_approval,p_permit,attempt.generation,ledger_row.version,
  requester,executor,scope.principal_id,p_expected_versions[5],
  CASE WHEN p_approval IS NULL THEN 'POLICY_EXEMPTION' ELSE 'MANUAL' END,
  amount,currency,artifact.request_digest,fingerprint,v_now,latest)
 ON CONFLICT(tenant_id,permit_id) DO NOTHING;
 IF FOUND THEN
   INSERT INTO public.execution_decision_fact_versions
     (tenant_id,task_id,decision_id,fact_kind,subject_id,fact_version)
   SELECT p_tenant,p_task,v_id,w.kind,w.subject,w.version
   FROM (VALUES ('IDENTITY',p_ledger,p_expected_versions[1]),('ROLE',requester,p_expected_versions[2]),
      ('BUDGET',p_ledger,p_expected_versions[3]),('QUOTE',p_ledger,p_expected_versions[4]),
      ('POLICY',p_ledger,p_expected_versions[5]),('ROLE',approval.approver_id,approval.role_version)
   ) w(kind,subject,version) WHERE w.subject IS NOT NULL;
   RETURN v_id;
 END IF;
 SELECT d.* INTO existing FROM public.execution_decisions d
 WHERE (d.tenant_id,d.permit_id)=(p_tenant,p_permit) FOR SHARE;
 IF NOT FOUND OR ROW(existing.task_id,existing.ledger_id,existing.snapshot_id,existing.artifact_id,
    existing.approval_id,existing.generation,existing.ledger_version,existing.decided_by)
    IS DISTINCT FROM ROW(p_task,p_ledger,p_snapshot,p_artifact,p_approval,attempt.generation,ledger_row.version,scope.principal_id)
    OR EXISTS(SELECT 1 FROM public.execution_decision_fact_versions r
      JOIN public.execution_authority_current c ON (c.tenant_id,c.task_id,c.fact_kind,c.subject_id)=
        (r.tenant_id,r.task_id,r.fact_kind,r.subject_id)
      WHERE (r.tenant_id,r.decision_id)=(p_tenant,existing.decision_id) AND r.fact_version<>c.fact_version)
 THEN RAISE unique_violation USING MESSAGE='Decision identity conflict'; END IF;
 IF existing.expires_at<=clock_timestamp() OR EXISTS(SELECT 1 FROM public.execution_decision_revocations r
     WHERE (r.tenant_id,r.decision_id)=(p_tenant,existing.decision_id)) THEN RAISE insufficient_privilege; END IF;
 RETURN existing.decision_id;
END
$body$
"""

_REVOKE = f"""
CREATE FUNCTION execution_decision_api.revoke(p_tenant uuid,p_task uuid,p_decision uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp SET lock_timeout='2s'
AS $body$
DECLARE scope public.execution_authority_scopes%ROWTYPE; v_now timestamptz;
BEGIN
 {_AUTH}
 PERFORM 1 FROM public.execution_decisions d WHERE (d.tenant_id,d.task_id,d.decision_id,d.decided_by)
   =(p_tenant,p_task,p_decision,scope.principal_id) FOR NO KEY UPDATE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 v_now := clock_timestamp();
 IF scope.revoked_at IS NOT NULL OR scope.expires_at<=v_now THEN RAISE insufficient_privilege; END IF;
 INSERT INTO public.execution_decision_revocations VALUES(p_tenant,p_decision,scope.principal_id,v_now)
 ON CONFLICT DO NOTHING;
END
$body$
"""


def upgrade() -> None:
    """仅允许经独立决策 LOGIN 追加匹配当前事实的决定。"""
    for ddl in _DDL:
        op.execute(ddl)
    for name in (
        "execution_decisions",
        "execution_decision_fact_versions",
        "execution_decision_revocations",
    ):
        op.execute(f"ALTER TABLE public.{name} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{name} FORCE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON public.{name} FROM PUBLIC")
        op.execute(f"GRANT INSERT ON public.{name} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY decision_insert ON public.{name} FOR INSERT TO {_OWNER} WITH CHECK ({_TENANT})"
        )
    for name, column in (
        ("execution_authority_scopes", "revoked_at"),
        ("users", "status"),
        ("execution_authority_current", "revoked_at"),
        ("execution_authority_facts", "expires_at"),
        ("agent_tasks", "status"),
        ("worker_side_effects", "version"),
        ("business_execution_snapshots", "captured_at"),
        ("compiled_provider_requests", "compiled_at"),
        ("worker_permit_commands", "status"),
        ("worker_side_effect_attempts", "permit_state"),
        ("execution_approvals", "expires_at"),
        ("execution_approval_revocations", None),
        ("execution_decisions", "expires_at"),
        ("execution_decision_fact_versions", None),
        ("execution_decision_revocations", None),
    ):
        op.execute(f"GRANT SELECT ON public.{name} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY decision_read ON public.{name} FOR SELECT TO {_OWNER} USING ({_TENANT})"
        )
        if column is not None:
            op.execute(f"GRANT UPDATE ({column}) ON public.{name} TO {_OWNER}")
            op.execute(
                f"CREATE POLICY decision_lock ON public.{name} FOR UPDATE TO {_OWNER} USING ({_TENANT}) WITH CHECK (false)"
            )
    op.execute(f"SET LOCAL ROLE {_OWNER}")
    for ddl, sig in (
        (_CREATE, "record(uuid,uuid,uuid,uuid,uuid,uuid,uuid,bigint[])"),
        (_REVOKE, "revoke(uuid,uuid,uuid)"),
    ):
        op.execute(ddl)
        op.execute(f"REVOKE ALL ON FUNCTION execution_decision_api.{sig} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION execution_decision_api.{sig} TO execution_decider")
    op.execute("RESET ROLE")


def downgrade() -> None:
    """决策和撤销历史采用向前维护。"""
    raise RuntimeError("Execution decisions are forward-only")

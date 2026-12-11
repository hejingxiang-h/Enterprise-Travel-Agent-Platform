"""隔离审批签发与撤销，角色版本和原始产物绑定持久化。"""

# ruff: noqa: E501
from alembic import op

revision = "20261203_26"
down_revision = "20261203_25"
branch_labels = None
depends_on = None

_OWNER = "execution_approval_owner"
_TENANT = "tenant_id::text=pg_catalog.current_setting('app.tenant_id',true)"

_DDL = (
    """CREATE TABLE public.execution_approver_scopes (
      tenant_id uuid NOT NULL, task_id uuid NOT NULL, login_name name NOT NULL,
      approver_id uuid NOT NULL, executor_id uuid NOT NULL,
      expires_at timestamptz NOT NULL, revoked_at timestamptz,
      PRIMARY KEY(tenant_id,task_id,login_name),
      FOREIGN KEY(tenant_id,task_id) REFERENCES public.agent_tasks(tenant_id,id) ON DELETE RESTRICT,
      FOREIGN KEY(tenant_id,approver_id) REFERENCES public.users(tenant_id,id) ON DELETE RESTRICT,
      FOREIGN KEY(tenant_id,executor_id) REFERENCES public.users(tenant_id,id) ON DELETE RESTRICT,
      CHECK(approver_id<>executor_id AND isfinite(expires_at))
    )""",
    """CREATE TABLE public.execution_approvals (
      tenant_id uuid NOT NULL, task_id uuid NOT NULL, ledger_id uuid NOT NULL,
      snapshot_id uuid NOT NULL, artifact_id uuid NOT NULL, approval_id uuid NOT NULL,
      requester_id uuid NOT NULL, approver_id uuid NOT NULL, executor_id uuid NOT NULL,
      role_kind text NOT NULL DEFAULT 'ROLE' CHECK(role_kind='ROLE'), role_version bigint NOT NULL,
      policy_kind text NOT NULL DEFAULT 'POLICY' CHECK(policy_kind='POLICY'), policy_version bigint NOT NULL,
      request_digest bytea NOT NULL CHECK(octet_length(request_digest)=32),
      business_fingerprint bytea NOT NULL CHECK(octet_length(business_fingerprint)=32),
      approved_at timestamptz NOT NULL, expires_at timestamptz NOT NULL CHECK(expires_at>approved_at),
      PRIMARY KEY(tenant_id,approval_id),
      UNIQUE(tenant_id,task_id,ledger_id,snapshot_id,artifact_id,approval_id),
      CHECK(approver_id<>requester_id AND approver_id<>executor_id AND requester_id<>executor_id),
      FOREIGN KEY(tenant_id,task_id,ledger_id,snapshot_id,artifact_id)
         REFERENCES public.compiled_provider_requests(tenant_id,task_id,ledger_id,snapshot_id,artifact_id)
         ON DELETE RESTRICT,
      FOREIGN KEY(tenant_id,task_id,role_kind,approver_id,role_version)
         REFERENCES public.execution_authority_facts(tenant_id,task_id,fact_kind,subject_id,fact_version)
         ON DELETE RESTRICT,
      FOREIGN KEY(tenant_id,task_id,policy_kind,ledger_id,policy_version)
         REFERENCES public.execution_authority_facts(tenant_id,task_id,fact_kind,subject_id,fact_version)
         ON DELETE RESTRICT
    )""",
    """CREATE TABLE public.execution_approval_revocations (
      tenant_id uuid NOT NULL, approval_id uuid NOT NULL, revoked_by uuid NOT NULL,
      revoked_at timestamptz NOT NULL,
      PRIMARY KEY(tenant_id,approval_id),
      FOREIGN KEY(tenant_id,approval_id) REFERENCES public.execution_approvals(tenant_id,approval_id)
         ON DELETE RESTRICT
    )""",
)

_AUTH = """
 IF left(current_database(),11)<>'relay_test_'
    OR p_tenant::text IS DISTINCT FROM current_setting('app.tenant_id',true)
 THEN RAISE insufficient_privilege; END IF;
 SELECT s.* INTO scope FROM public.execution_approver_scopes s
 WHERE (s.tenant_id,s.task_id,s.login_name)=(p_tenant,p_task,session_user) FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
"""

_APPROVE = f"""
CREATE FUNCTION execution_approval_api.approve(
 p_tenant uuid,p_task uuid,p_ledger uuid,p_snapshot uuid,p_artifact uuid,p_expires timestamptz
) RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp SET lock_timeout='2s' AS $body$
DECLARE
 scope public.execution_approver_scopes%ROWTYPE;
 role_anchor public.execution_authority_current%ROWTYPE;
 role_fact public.execution_authority_facts%ROWTYPE;
 policy_anchor public.execution_authority_current%ROWTYPE;
 policy_fact public.execution_authority_facts%ROWTYPE;
 requester uuid;
 current_requester uuid;
 active_count integer;
 artifact public.compiled_provider_requests%ROWTYPE;
 fingerprint bytea;
 v_now timestamptz;
 v_id uuid;
BEGIN
 -- 01 审批主体 → 02 当前角色 → 06 Task → 10a Snapshot → 10b Artifact → 16 Approval。
 {_AUTH}
 SELECT t.actor_id INTO requester FROM public.agent_tasks t
 WHERE (t.tenant_id,t.id)=(p_tenant,p_task);
 IF NOT FOUND OR requester IN (scope.approver_id,scope.executor_id) THEN RAISE insufficient_privilege; END IF;
 SELECT count(*) INTO active_count FROM (
   SELECT u.id FROM public.users u WHERE u.tenant_id=p_tenant AND u.status='ACTIVE'
   AND u.id IN (requester,scope.approver_id,scope.executor_id) ORDER BY u.id FOR SHARE
 ) members;
 IF active_count<>3 THEN RAISE insufficient_privilege; END IF;
 SELECT c.* INTO policy_anchor FROM public.execution_authority_current c
 WHERE (c.tenant_id,c.task_id,c.fact_kind,c.subject_id)=
     (p_tenant,p_task,'POLICY',p_ledger) FOR SHARE;
 IF NOT FOUND OR policy_anchor.revoked_at IS NOT NULL THEN RAISE insufficient_privilege; END IF;
 SELECT f.* INTO policy_fact FROM public.execution_authority_facts f
 WHERE (f.tenant_id,f.task_id,f.fact_kind,f.subject_id,f.fact_version)=
     (p_tenant,p_task,'POLICY',p_ledger,policy_anchor.fact_version) FOR KEY SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT c.* INTO role_anchor FROM public.execution_authority_current c
 WHERE (c.tenant_id,c.task_id,c.fact_kind,c.subject_id)=
     (p_tenant,p_task,'ROLE',scope.approver_id) FOR SHARE;
 IF NOT FOUND OR role_anchor.revoked_at IS NOT NULL THEN RAISE insufficient_privilege; END IF;
 SELECT f.* INTO role_fact FROM public.execution_authority_facts f
 WHERE (f.tenant_id,f.task_id,f.fact_kind,f.subject_id,f.fact_version)=
     (p_tenant,p_task,'ROLE',scope.approver_id,role_anchor.fact_version) FOR KEY SHARE;
 IF NOT FOUND OR role_fact.body->>'role' IS DISTINCT FROM 'TRAVEL_APPROVER'
 THEN RAISE insufficient_privilege; END IF;
 SELECT t.actor_id INTO current_requester FROM public.agent_tasks t
 WHERE (t.tenant_id,t.id)=(p_tenant,p_task) FOR SHARE;
 IF NOT FOUND OR requester IS DISTINCT FROM current_requester THEN RAISE insufficient_privilege; END IF;
 SELECT s.business_fingerprint INTO fingerprint FROM public.business_execution_snapshots s
 WHERE (s.tenant_id,s.task_id,s.ledger_id,s.snapshot_id)=(p_tenant,p_task,p_ledger,p_snapshot)
 FOR KEY SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT a.* INTO artifact FROM public.compiled_provider_requests a
 WHERE (a.tenant_id,a.task_id,a.ledger_id,a.snapshot_id,a.artifact_id)=
    (p_tenant,p_task,p_ledger,p_snapshot,p_artifact) FOR KEY SHARE;
 IF NOT FOUND OR ROW(artifact.operation_type,artifact.provider_account_ref,artifact.connector_id,artifact.connector_version)
 IS DISTINCT FROM ROW(policy_fact.body->>'operation',policy_fact.body->>'provider_account',
                      policy_fact.body->>'connector_id',policy_fact.body->>'connector_version')
 THEN RAISE insufficient_privilege; END IF;
 v_now := clock_timestamp();
 IF scope.revoked_at IS NOT NULL OR scope.expires_at<=v_now
  OR NOT (role_fact.not_before<=v_now AND v_now<role_fact.expires_at)
  OR NOT (policy_fact.not_before<=v_now AND v_now<policy_fact.expires_at)
  OR isfinite(p_expires) IS NOT TRUE OR p_expires<=v_now
  OR p_expires>least(scope.expires_at,role_fact.expires_at,policy_fact.expires_at)
 THEN RAISE insufficient_privilege; END IF;
 v_id := gen_random_uuid();
 INSERT INTO public.execution_approvals
 (tenant_id,task_id,ledger_id,snapshot_id,artifact_id,approval_id,
  requester_id,approver_id,executor_id,role_version,policy_version,request_digest,business_fingerprint,approved_at,expires_at)
 VALUES (p_tenant,p_task,p_ledger,p_snapshot,p_artifact,v_id,requester,scope.approver_id,
  scope.executor_id,role_anchor.fact_version,policy_anchor.fact_version,artifact.request_digest,fingerprint,v_now,p_expires);
 RETURN v_id;
END
$body$
"""

_REVOKE = f"""
CREATE FUNCTION execution_approval_api.revoke(p_tenant uuid,p_task uuid,p_approval uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp SET lock_timeout='2s' AS $body$
DECLARE scope public.execution_approver_scopes%ROWTYPE; v_now timestamptz;
BEGIN
 {_AUTH}
 PERFORM 1 FROM public.execution_approvals a
 WHERE (a.tenant_id,a.task_id,a.approval_id,a.approver_id)=
       (p_tenant,p_task,p_approval,scope.approver_id) FOR NO KEY UPDATE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 v_now := clock_timestamp();
 IF scope.revoked_at IS NOT NULL OR scope.expires_at<=v_now THEN RAISE insufficient_privilege; END IF;
 INSERT INTO public.execution_approval_revocations (tenant_id,approval_id,revoked_by,revoked_at)
 VALUES (p_tenant,p_approval,scope.approver_id,v_now) ON CONFLICT DO NOTHING;
END
$body$
"""


def upgrade() -> None:
    """读/锁由隔离 owner 处理，审批历史只允许追加。"""
    for ddl in _DDL:
        op.execute(ddl)
    for table in (
        "execution_approver_scopes",
        "execution_approvals",
        "execution_approval_revocations",
    ):
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON public.{table} FROM PUBLIC")
    for table, lock_col in (
        ("execution_approver_scopes", "revoked_at"),
        ("agent_tasks", "status"),
        ("users", "status"),
        ("execution_authority_current", "revoked_at"),
        ("execution_authority_facts", "expires_at"),
        ("business_execution_snapshots", "captured_at"),
        ("compiled_provider_requests", "compiled_at"),
        ("execution_approvals", "expires_at"),
    ):
        op.execute(f"GRANT SELECT, UPDATE ({lock_col}) ON public.{table} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY approval_read ON public.{table} FOR SELECT TO {_OWNER} USING ({_TENANT})"
        )
        op.execute(
            f"CREATE POLICY approval_lock ON public.{table} FOR UPDATE TO {_OWNER} USING ({_TENANT}) WITH CHECK (false)"
        )
    for table in ("execution_approvals", "execution_approval_revocations"):
        op.execute(f"GRANT INSERT ON public.{table} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY approval_append ON public.{table} FOR INSERT TO {_OWNER} WITH CHECK ({_TENANT})"
        )
    op.execute(f"SET LOCAL ROLE {_OWNER}")
    for ddl, sig in (
        (_APPROVE, "approve(uuid,uuid,uuid,uuid,uuid,timestamptz)"),
        (_REVOKE, "revoke(uuid,uuid,uuid)"),
    ):
        op.execute(ddl)
        op.execute(f"REVOKE ALL ON FUNCTION execution_approval_api.{sig} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION execution_approval_api.{sig} TO execution_approver")
    op.execute("RESET ROLE")


def downgrade() -> None:
    """审批及撤销记录仅向前维护。"""
    raise RuntimeError("Execution approval is forward-only")

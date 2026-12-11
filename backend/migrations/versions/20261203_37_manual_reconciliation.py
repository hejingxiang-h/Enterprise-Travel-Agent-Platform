"""隔离环境中，人工请求、决定与执行使用不同真实会话身份。"""

# ruff: noqa: E501
from importlib import import_module

from alembic import op

revision = "20261203_37"
down_revision = "20261203_36"
branch_labels = None
depends_on = None

_RECONCILIATION = import_module("migrations.versions.20261203_35_reconciliation_success")
_OBSERVATION = import_module("migrations.versions.20261203_34_recovery_observation")
_OWNER = "reconciliation_function_owner"
_TENANT = "tenant_id::text=pg_catalog.current_setting('app.tenant_id',true)"
_SCOPE = """
  SELECT x.* INTO STRICT human FROM public.worker_reconciliation_human_scopes x
  WHERE (x.tenant_id,x.task_id,x.login_name,x.purpose)=(p_tenant,p_task,session_user,{purpose})
  FOR SHARE;
"""
_REQUEST = f"""
CREATE FUNCTION reconciliation_api.request_review(
 p_tenant uuid,p_task uuid,p_ledger uuid,p_observation uuid,p_version bigint,p_reason text
) RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp SET lock_timeout='2s' AS $body$
DECLARE
 human public.worker_reconciliation_human_scopes%ROWTYPE;
 f public.worker_attempt_evidence_facts%ROWTYPE;
 l public.worker_side_effects%ROWTYPE;
 v_id uuid;
 n timestamptz;
BEGIN
 {_OBSERVATION._BOUNDARY}
 {_SCOPE.format(purpose="'REQUEST'")}
 PERFORM 1 FROM public.agent_tasks x WHERE (x.tenant_id,x.id)=(p_tenant,p_task) FOR UPDATE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT x.* INTO STRICT l FROM public.worker_side_effects x
 WHERE (x.tenant_id,x.task_id,x.id)=(p_tenant,p_task,p_ledger) FOR KEY SHARE;
 {_OBSERVATION._LOCATE}
 PERFORM 1 FROM public.worker_side_effect_attempts x
 WHERE (x.tenant_id,x.task_id,x.ledger_id,x.generation,x.permit_id)=
       (p_tenant,p_task,p_ledger,f.generation,f.permit_id) FOR KEY SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 PERFORM 1 FROM public.worker_attempt_evidence_facts x
 WHERE (x.tenant_id,x.ledger_id,x.observation_id)=(p_tenant,p_ledger,p_observation) FOR KEY SHARE;
 n:=clock_timestamp();
 IF human.expires_at<=n OR human.revoked_at IS NOT NULL OR l.version IS DISTINCT FROM p_version
 OR l.current_generation<>f.generation OR l.effect_status NOT IN ('UNKNOWN','RECONCILIATION_REQUIRED')
 OR p_reason IS NULL OR p_reason NOT IN ('LATE_PROVIDER_SUCCESS','MANUAL_REVIEW_REQUIRED')
 THEN RAISE insufficient_privilege; END IF;
 INSERT INTO public.worker_manual_reconciliation_approvals
 (tenant_id,approval_id,task_id,ledger_id,generation,observation_id,expected_version,
   reason_code,request_digest,evidence_digest,request_actor_id,requested_at,expires_at)
 VALUES(p_tenant,gen_random_uuid(),p_task,p_ledger,f.generation,p_observation,p_version,
        p_reason,f.request_digest,f.fact_digest,human.actor_id,n,n+interval '10 minutes')
 RETURNING approval_id INTO v_id;
 RETURN v_id;
EXCEPTION WHEN no_data_found THEN RAISE insufficient_privilege;
END
$body$
"""
_DECIDE = f"""
CREATE FUNCTION reconciliation_api.decide_review(
 p_tenant uuid,p_task uuid,p_approval uuid,p_decision text
) RETURNS void LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp SET lock_timeout='2s' AS $body$
DECLARE
 human public.worker_reconciliation_human_scopes%ROWTYPE;
 approval public.worker_manual_reconciliation_approvals%ROWTYPE;
 n timestamptz;
BEGIN
 {_OBSERVATION._BOUNDARY}
 IF p_decision IS NULL OR p_decision NOT IN ('APPROVE','REVOKE') THEN RAISE insufficient_privilege; END IF;
 {_SCOPE.format(purpose="CASE WHEN p_decision='APPROVE' THEN 'APPROVE' ELSE 'REVOKE' END")}
 -- 决定事务保护 Task 后才锁审批；执行事务持相同 Task 和审批行。
 PERFORM 1 FROM public.agent_tasks x WHERE (x.tenant_id,x.id)=(p_tenant,p_task) FOR UPDATE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT x.* INTO STRICT approval FROM public.worker_manual_reconciliation_approvals x
 WHERE (x.tenant_id,x.task_id,x.approval_id)=(p_tenant,p_task,p_approval);
 PERFORM 1 FROM public.worker_side_effects x
 WHERE (x.tenant_id,x.task_id,x.id)=(p_tenant,p_task,approval.ledger_id) FOR KEY SHARE;
 PERFORM 1 FROM public.worker_side_effect_attempts x
 WHERE (x.tenant_id,x.ledger_id,x.generation)=(p_tenant,approval.ledger_id,approval.generation)
 FOR KEY SHARE;
 PERFORM 1 FROM public.worker_attempt_evidence_facts x
 WHERE (x.tenant_id,x.ledger_id,x.observation_id)=(p_tenant,approval.ledger_id,approval.observation_id)
 FOR KEY SHARE;
 SELECT x.* INTO STRICT approval FROM public.worker_manual_reconciliation_approvals x
 WHERE (x.tenant_id,x.task_id,x.approval_id)=(p_tenant,p_task,p_approval) FOR NO KEY UPDATE;
 n:=clock_timestamp();
 IF human.expires_at<=n OR human.revoked_at IS NOT NULL OR approval.expires_at<=n
 OR approval.request_actor_id=human.actor_id OR
 (CASE WHEN p_decision='APPROVE' THEN approval.status<>'PENDING'
       ELSE approval.status NOT IN ('PENDING','APPROVED') END)
 THEN RAISE insufficient_privilege; END IF;
 UPDATE public.worker_manual_reconciliation_approvals x
 SET status=CASE WHEN p_decision='APPROVE' THEN 'APPROVED' ELSE 'REVOKED' END,
     approver_actor_id=CASE WHEN p_decision='APPROVE' THEN human.actor_id ELSE x.approver_actor_id END,
     approved_at=CASE WHEN p_decision='APPROVE' THEN n ELSE x.approved_at END,
     revoked_by=CASE WHEN p_decision='REVOKE' THEN human.actor_id ELSE NULL END,
     revoked_at=CASE WHEN p_decision='REVOKE' THEN n ELSE NULL END
 WHERE (x.tenant_id,x.approval_id)=(p_tenant,p_approval);
EXCEPTION WHEN no_data_found THEN RAISE insufficient_privilege;
END
$body$
"""


def _manual_resolver() -> str:
    """复用成功证据和状态边，在 Event 前增加审批锁及一次性消费。"""
    sql = _RECONCILIATION._SUCCESS.replace("resolve_success(", "resolve_approved_success(")
    sql = sql.replace("p_expected_version bigint", "p_expected_version bigint,p_approval uuid")
    sql = sql.replace(
        "k public.worker_provider_trust_keys",
        """
    human public.worker_reconciliation_human_scopes%ROWTYPE;
    approval public.worker_manual_reconciliation_approvals%ROWTYPE;
    k public.worker_provider_trust_keys
    """,
    )
    sql = sql.replace(_OBSERVATION._AUTH, _OBSERVATION._AUTH + _SCOPE.format(purpose="'EXECUTE'"))
    sql = sql.replace(
        _OBSERVATION._TIME,
        f"""
    SELECT x.* INTO STRICT approval FROM public.worker_manual_reconciliation_approvals x
    WHERE (x.tenant_id,x.task_id,x.ledger_id,x.generation,x.observation_id,x.approval_id)=
          (p_tenant,p_task,p_ledger,f.generation,p_observation,p_approval) FOR NO KEY UPDATE;
    {_OBSERVATION._TIME}
    IF human.expires_at<=n OR human.revoked_at IS NOT NULL
        OR human.actor_id IN (approval.request_actor_id,approval.approver_actor_id)
        OR approval.request_digest IS DISTINCT FROM f.request_digest
        OR approval.evidence_digest IS DISTINCT FROM f.fact_digest
    THEN RAISE insufficient_privilege; END IF;
    """,
    )
    sql = sql.replace(
        "IF FOUND THEN RETURN v_sequence; END IF;",
        """IF FOUND THEN
          IF approval.status='EXECUTED' AND approval.executor_actor_id=human.actor_id
          THEN RETURN v_sequence; END IF;
          RAISE insufficient_privilege;
        END IF;
        IF approval.status<>'APPROVED' OR approval.expires_at<=n
           OR approval.expected_version IS DISTINCT FROM p_expected_version
        THEN RAISE insufficient_privilege; END IF;""",
    )
    sql = sql.replace(
        "'RECONCILIATION_RESOLVED',r.recovery_id,'RECONCILIATION'",
        "'RECONCILIATION_RESOLVED',human.actor_id,'HUMAN_RECONCILIATION'",
    )
    return sql.replace(
        "RETURN v_sequence;\nEXCEPTION",
        """UPDATE public.worker_manual_reconciliation_approvals x SET
         status='EXECUTED',executor_actor_id=human.actor_id,executed_at=n
         WHERE (x.tenant_id,x.approval_id,x.status)=(p_tenant,p_approval,'APPROVED');
        IF NOT FOUND THEN RAISE serialization_failure; END IF;
        RETURN v_sequence;
EXCEPTION""",
    )


def upgrade() -> None:
    """保存权威人审身份、冻结申请内容并限制每种入口的真实登录。"""
    op.execute("""
      CREATE TABLE public.worker_reconciliation_human_scopes(
        tenant_id uuid NOT NULL,task_id uuid NOT NULL,login_name name NOT NULL,actor_id uuid NOT NULL,
        purpose text NOT NULL CHECK(purpose IN ('REQUEST','APPROVE','REVOKE','EXECUTE')),
        expires_at timestamptz NOT NULL,revoked_at timestamptz,
        PRIMARY KEY(tenant_id,task_id,login_name),
        FOREIGN KEY(tenant_id,task_id) REFERENCES public.agent_tasks(tenant_id,id) ON DELETE RESTRICT
      )
    """)
    op.execute("""
      CREATE TABLE public.worker_manual_reconciliation_approvals(
        tenant_id uuid NOT NULL,approval_id uuid NOT NULL,task_id uuid NOT NULL,ledger_id uuid NOT NULL,
        generation bigint NOT NULL,observation_id uuid NOT NULL,expected_version bigint NOT NULL,
        reason_code text NOT NULL,request_digest bytea NOT NULL,evidence_digest bytea NOT NULL,
        request_actor_id uuid NOT NULL,requested_at timestamptz NOT NULL,expires_at timestamptz NOT NULL,
        status text NOT NULL DEFAULT 'PENDING' CHECK(status IN ('PENDING','APPROVED','REVOKED','EXECUTED')),
        approver_actor_id uuid,approved_at timestamptz,revoked_by uuid,revoked_at timestamptz,
        executor_actor_id uuid,executed_at timestamptz,
        PRIMARY KEY(tenant_id,approval_id),
        CHECK(octet_length(request_digest)=32 AND octet_length(evidence_digest)=32),
        CHECK(request_actor_id<>approver_actor_id AND request_actor_id<>executor_actor_id
          AND approver_actor_id<>executor_actor_id),
        CHECK((approver_actor_id IS NULL)=(approved_at IS NULL)),
        CHECK((executor_actor_id IS NULL)=(executed_at IS NULL)),
        CHECK((revoked_by IS NULL)=(revoked_at IS NULL)),
        CHECK(status NOT IN ('APPROVED','EXECUTED') OR approved_at IS NOT NULL),
        CHECK((status='EXECUTED')=(executed_at IS NOT NULL)),
        CHECK((status='REVOKED')=(revoked_at IS NOT NULL)),
        FOREIGN KEY(tenant_id,task_id,ledger_id) REFERENCES
          public.worker_side_effects(tenant_id,task_id,id) ON DELETE RESTRICT,
        FOREIGN KEY(tenant_id,ledger_id,observation_id,generation) REFERENCES
          public.worker_attempt_evidence_facts(tenant_id,ledger_id,observation_id,generation) ON DELETE RESTRICT
      )
    """)
    for table, columns, writable in (
        ("worker_reconciliation_human_scopes", "revoked_at", False),
        (
            "worker_manual_reconciliation_approvals",
            "status,approver_actor_id,approved_at,revoked_by,revoked_at,executor_actor_id,executed_at",
            True,
        ),
    ):
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON TABLE public.{table} FROM PUBLIC")
        op.execute(f"GRANT SELECT, UPDATE ({columns}) ON public.{table} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY manual_select ON public.{table} FOR SELECT TO {_OWNER} USING ({_TENANT})"
        )
        op.execute(
            f"CREATE POLICY manual_update ON public.{table} FOR UPDATE TO {_OWNER} "
            f"USING ({_TENANT}) WITH CHECK ({_TENANT if writable else 'false'})"
        )
    table = "worker_manual_reconciliation_approvals"
    op.execute(f"GRANT INSERT ON public.{table} TO {_OWNER}")
    op.execute(
        f"CREATE POLICY manual_insert ON public.{table} FOR INSERT TO {_OWNER} WITH CHECK ({_TENANT})"
    )
    op.execute(f"SET LOCAL ROLE {_OWNER}")
    for ddl, name, roles in (
        (_REQUEST, "request_review(uuid,uuid,uuid,uuid,bigint,text)", "reconciliation_requester"),
        (_DECIDE, "decide_review(uuid,uuid,uuid,text)", "reconciliation_approver"),
        (
            _manual_resolver(),
            "resolve_approved_success(uuid,uuid,uuid,uuid,bigint,uuid)",
            "worker_recovery",
        ),
    ):
        op.execute(ddl)
        op.execute(f"REVOKE ALL ON FUNCTION reconciliation_api.{name} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION reconciliation_api.{name} TO {roles}")
    # 对正在进行或已撤销的人工决定保持冻结，避免绕过审批改用自动入口。
    guard = """IF EXISTS(SELECT 1 FROM public.worker_manual_reconciliation_approvals x
      WHERE (x.tenant_id,x.ledger_id,x.generation)=(p_tenant,p_ledger,f.generation))
      THEN RAISE insufficient_privilege; END IF;"""
    op.execute(
        _RECONCILIATION._SUCCESS.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION").replace(
            "IF FOUND THEN RETURN v_sequence; END IF;",
            guard + "\n IF FOUND THEN RETURN v_sequence; END IF;",
        )
    )
    op.execute("RESET ROLE")


def downgrade() -> None:
    """保留作出过决定的人审流程。"""
    raise RuntimeError("Manual reconciliation history is forward-only")

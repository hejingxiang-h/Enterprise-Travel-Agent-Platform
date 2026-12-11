"""隔离环境的版本化权威事实及按 Task 授权的读取入口。"""

# ruff: noqa: E501
from alembic import op

revision = "20261203_24"
down_revision = "20261203_23"
branch_labels = None
depends_on = None

_OWNER = "execution_authority_owner"
_TENANT = "tenant_id::text=pg_catalog.current_setting('app.tenant_id',true)"

_DDL = (
    """CREATE TABLE public.execution_authority_scopes (
      tenant_id uuid NOT NULL, task_id uuid NOT NULL, login_name name NOT NULL,
      principal_id uuid NOT NULL, expires_at timestamptz NOT NULL, revoked_at timestamptz,
      PRIMARY KEY (tenant_id,task_id,login_name),
      FOREIGN KEY (tenant_id,task_id) REFERENCES public.agent_tasks(tenant_id,id) ON DELETE RESTRICT
    )""",
    """CREATE TABLE public.execution_authority_facts (
      tenant_id uuid NOT NULL, task_id uuid NOT NULL, fact_kind text NOT NULL,
      subject_id uuid NOT NULL, fact_version bigint NOT NULL, source_id uuid NOT NULL,
      not_before timestamptz NOT NULL, expires_at timestamptz NOT NULL,
      body jsonb NOT NULL, content_digest bytea NOT NULL,
      PRIMARY KEY (tenant_id,task_id,fact_kind,subject_id,fact_version),
      FOREIGN KEY (tenant_id,task_id) REFERENCES public.agent_tasks(tenant_id,id) ON DELETE RESTRICT,
      CONSTRAINT ck_execution_authority_facts_kind CHECK (
        fact_kind IN ('IDENTITY','ROLE','BUDGET','QUOTE','APPROVAL','POLICY')),
      CONSTRAINT ck_execution_authority_facts_version CHECK (fact_version>0),
      CONSTRAINT ck_execution_authority_facts_window CHECK (
        isfinite(not_before) AND isfinite(expires_at) AND not_before<expires_at),
      CONSTRAINT ck_execution_authority_facts_content CHECK (
        jsonb_typeof(body)='object' AND content_digest=pg_catalog.sha256(pg_catalog.convert_to(body::text,'UTF8')))
    )""",
    """CREATE TABLE public.execution_authority_current (
      tenant_id uuid NOT NULL, task_id uuid NOT NULL, fact_kind text NOT NULL,
      subject_id uuid NOT NULL, fact_version bigint NOT NULL, revoked_at timestamptz,
      PRIMARY KEY (tenant_id,task_id,fact_kind,subject_id),
      FOREIGN KEY (tenant_id,task_id,fact_kind,subject_id,fact_version)
        REFERENCES public.execution_authority_facts(tenant_id,task_id,fact_kind,subject_id,fact_version)
        ON DELETE RESTRICT
    )""",
)

_READ = """
CREATE FUNCTION execution_authority_api.read_fact(
 p_tenant uuid,p_task uuid,p_kind text,p_subject uuid,p_version bigint
) RETURNS TABLE(fact_version bigint,source_id uuid,not_before timestamptz,
                expires_at timestamptz,body jsonb,content_digest bytea)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp SET lock_timeout='2s'
AS $body$
DECLARE
 v_scope public.execution_authority_scopes%ROWTYPE;
 v_current public.execution_authority_current%ROWTYPE;
 v_now timestamptz;
BEGIN
 IF left(current_database(),11) <> 'relay_test_'
   OR p_tenant::text IS DISTINCT FROM current_setting('app.tenant_id',true) THEN
   RAISE insufficient_privilege;
 END IF;
 SELECT s.* INTO v_scope FROM public.execution_authority_scopes s
 WHERE (s.tenant_id,s.task_id,s.login_name)=(p_tenant,p_task,session_user) FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT c.* INTO v_current FROM public.execution_authority_current c
 WHERE (c.tenant_id,c.task_id,c.fact_kind,c.subject_id)=(p_tenant,p_task,p_kind,p_subject)
 FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 v_now := clock_timestamp();
 IF v_scope.revoked_at IS NOT NULL OR v_scope.expires_at<=v_now
   OR v_current.revoked_at IS NOT NULL OR v_current.fact_version IS DISTINCT FROM p_version
 THEN RAISE insufficient_privilege; END IF;
 RETURN QUERY SELECT f.fact_version,f.source_id,f.not_before,f.expires_at,f.body,f.content_digest
 FROM public.execution_authority_facts f
 WHERE (f.tenant_id,f.task_id,f.fact_kind,f.subject_id,f.fact_version)
       =(p_tenant,p_task,p_kind,p_subject,p_version)
   AND f.not_before<=v_now AND f.expires_at>v_now;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
END
$body$
"""


def upgrade() -> None:
    """只开放独立数据库登录的按 Task 读取能力。"""
    for ddl in _DDL:
        op.execute(ddl)
    for table in (
        "execution_authority_scopes",
        "execution_authority_facts",
        "execution_authority_current",
    ):
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON public.{table} FROM PUBLIC")
        op.execute(f"GRANT SELECT ON public.{table} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY authority_read ON public.{table} FOR SELECT TO {_OWNER} USING ({_TENANT})"
        )
        if table != "execution_authority_facts":
            op.execute(f"GRANT UPDATE (revoked_at) ON public.{table} TO {_OWNER}")
            op.execute(
                f"CREATE POLICY authority_lock ON public.{table} FOR UPDATE TO {_OWNER} USING ({_TENANT}) WITH CHECK (false)"
            )
    op.execute(f"SET LOCAL ROLE {_OWNER}")
    op.execute(_READ)
    function = "execution_authority_api.read_fact(uuid,uuid,text,uuid,bigint)"
    op.execute(f"REVOKE ALL ON FUNCTION {function} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {function} TO execution_authority_reader")
    op.execute("RESET ROLE")


def downgrade() -> None:
    """权威事实历史采用前向维护，避免撤销记录或证据消失。"""
    raise RuntimeError("Execution authority facts are forward-only")

"""受信发布者按事实作用域追加版本和撤销当前版本。"""

# ruff: noqa: E501
from alembic import op

revision = "20261203_25"
down_revision = "20261203_24"
branch_labels = None
depends_on = None

_OWNER = "execution_authority_publication_owner"
_TENANT = "tenant_id::text=pg_catalog.current_setting('app.tenant_id',true)"

_SCOPE = """
CREATE TABLE public.execution_authority_publish_scopes (
 tenant_id uuid NOT NULL, task_id uuid NOT NULL, fact_kind text NOT NULL,
 subject_id uuid NOT NULL, login_name name NOT NULL, source_id uuid NOT NULL,
 expires_at timestamptz NOT NULL, revoked_at timestamptz,
 CONSTRAINT pk_execution_authority_publish_scopes
   PRIMARY KEY (tenant_id,task_id,fact_kind,subject_id,login_name),
 CONSTRAINT fk_authority_publish_scope_task FOREIGN KEY (tenant_id,task_id)
   REFERENCES public.agent_tasks(tenant_id,id) ON DELETE RESTRICT,
 CONSTRAINT ck_execution_authority_publish_scopes_kind CHECK (
   fact_kind IN ('IDENTITY','ROLE','BUDGET','QUOTE','POLICY')),
 CONSTRAINT ck_execution_authority_publish_scopes_expiry CHECK (isfinite(expires_at))
)
"""

_REVOCATIONS = """
CREATE TABLE public.execution_authority_revocations (
 tenant_id uuid NOT NULL, task_id uuid NOT NULL, fact_kind text NOT NULL,
 subject_id uuid NOT NULL, fact_version bigint NOT NULL, revoked_by uuid NOT NULL,
 revoked_at timestamptz NOT NULL,
 CONSTRAINT pk_execution_authority_revocations PRIMARY KEY
   (tenant_id,task_id,fact_kind,subject_id,fact_version),
 CONSTRAINT fk_authority_revocation_fact FOREIGN KEY (tenant_id,task_id,fact_kind,subject_id,fact_version)
   REFERENCES public.execution_authority_facts(tenant_id,task_id,fact_kind,subject_id,fact_version)
   ON DELETE RESTRICT
)
"""

_LOCALS = """
 scope public.execution_authority_publish_scopes%ROWTYPE;
 anchor public.execution_authority_current%ROWTYPE;
 v_now timestamptz;
"""

_LOCK = """
 IF left(current_database(),11)<>'relay_test_'
    OR p_tenant::text IS DISTINCT FROM current_setting('app.tenant_id',true)
 THEN RAISE insufficient_privilege; END IF;
 -- 01 主体授权先于 02 版本锚点；持锁等待后按数据库时间重查。
 SELECT s.* INTO scope FROM public.execution_authority_publish_scopes s
 WHERE (s.tenant_id,s.task_id,s.fact_kind,s.subject_id,s.login_name)=
       (p_tenant,p_task,p_kind,p_subject,session_user) FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT c.* INTO anchor FROM public.execution_authority_current c
 WHERE (c.tenant_id,c.task_id,c.fact_kind,c.subject_id)=(p_tenant,p_task,p_kind,p_subject)
 FOR NO KEY UPDATE;
"""

_VERIFY = """
 v_now := clock_timestamp();
 IF scope.revoked_at IS NOT NULL OR scope.expires_at<=v_now THEN RAISE insufficient_privilege; END IF;
 IF coalesce(anchor.fact_version,0) IS DISTINCT FROM p_expected
 THEN RAISE serialization_failure USING MESSAGE='Authority version changed'; END IF;
"""

_PUBLISH = f"""
CREATE FUNCTION authority_publication_api.publish_fact(
 p_tenant uuid,p_task uuid,p_kind text,p_subject uuid,p_expected bigint,
 p_not_before timestamptz,p_expires timestamptz,p_body jsonb
) RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp SET lock_timeout='2s' AS $body$
DECLARE
 {_LOCALS}
 v_version bigint;
BEGIN
 {_LOCK}
 -- 06：先保护事实引用的 Task 父键，再插入新事实和指针。
 PERFORM 1 FROM public.agent_tasks WHERE tenant_id=p_tenant AND id=p_task FOR KEY SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 {_VERIFY}
 IF isfinite(p_not_before) IS NOT TRUE OR isfinite(p_expires) IS NOT TRUE
    OR p_expires<=greatest(v_now,p_not_before) OR p_expires>scope.expires_at
    OR jsonb_typeof(p_body) IS DISTINCT FROM 'object' OR octet_length(p_body::text)>4096
 THEN RAISE invalid_parameter_value USING MESSAGE='Invalid authority fact'; END IF;
 v_version := p_expected+1;
 INSERT INTO public.execution_authority_facts (
   tenant_id,task_id,fact_kind,subject_id,fact_version,source_id,
   not_before,expires_at,body,content_digest
 ) VALUES (p_tenant,p_task,p_kind,p_subject,v_version,scope.source_id,p_not_before,
   p_expires,p_body,sha256(convert_to(p_body::text,'UTF8')));
 IF p_expected=0 THEN
   -- 唯一键仲裁任何尚无锚点的并发首发，异常时事实插入一并回滚。
   INSERT INTO public.execution_authority_current (tenant_id,task_id,fact_kind,subject_id,fact_version)
   VALUES (p_tenant,p_task,p_kind,p_subject,v_version);
 ELSE
   UPDATE public.execution_authority_current c SET fact_version=v_version,revoked_at=NULL
   WHERE (c.tenant_id,c.task_id,c.fact_kind,c.subject_id)=(p_tenant,p_task,p_kind,p_subject);
 END IF;
 RETURN v_version;
END
$body$
"""

_REVOKE = f"""
CREATE FUNCTION authority_publication_api.revoke_fact(
 p_tenant uuid,p_task uuid,p_kind text,p_subject uuid,p_expected bigint
) RETURNS void LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp SET lock_timeout='2s' AS $body$
DECLARE {_LOCALS}
BEGIN
 {_LOCK}
 {_VERIFY}
 IF anchor.fact_version IS NULL THEN RAISE insufficient_privilege; END IF;
 IF anchor.revoked_at IS NOT NULL THEN RETURN; END IF;
 INSERT INTO public.execution_authority_revocations
 (tenant_id,task_id,fact_kind,subject_id,fact_version,revoked_by,revoked_at)
 VALUES (p_tenant,p_task,p_kind,p_subject,p_expected,scope.source_id,v_now);
 UPDATE public.execution_authority_current c SET revoked_at=v_now
 WHERE (c.tenant_id,c.task_id,c.fact_kind,c.subject_id)=(p_tenant,p_task,p_kind,p_subject)
 AND c.revoked_at IS NULL;
END
$body$
"""


def upgrade() -> None:
    """为发布 owner 增加权限，不改变 24 的 reader 或历史事实。"""
    op.execute(_SCOPE)
    op.execute(_REVOCATIONS)
    for table in ("execution_authority_publish_scopes", "execution_authority_revocations"):
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON public.{table} FROM PUBLIC")
    for table in (
        "execution_authority_publish_scopes",
        "execution_authority_current",
        "agent_tasks",
    ):
        op.execute(f"GRANT SELECT ON public.{table} TO {_OWNER}")
        column = "status" if table == "agent_tasks" else "revoked_at"
        op.execute(f"GRANT UPDATE ({column}) ON public.{table} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY publication_read ON public.{table} FOR SELECT TO {_OWNER} USING ({_TENANT})"
        )
        check = _TENANT if table == "execution_authority_current" else "false"
        op.execute(
            f"CREATE POLICY publication_update ON public.{table} FOR UPDATE TO {_OWNER} USING ({_TENANT}) WITH CHECK ({check})"
        )
    op.execute(f"GRANT UPDATE (fact_version) ON public.execution_authority_current TO {_OWNER}")
    for table in (
        "execution_authority_facts",
        "execution_authority_current",
        "execution_authority_revocations",
    ):
        op.execute(f"GRANT INSERT ON public.{table} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY publication_insert ON public.{table} FOR INSERT TO {_OWNER} WITH CHECK ({_TENANT})"
        )
    op.execute(f"SET LOCAL ROLE {_OWNER}")
    for ddl, signature in (
        (_PUBLISH, "publish_fact(uuid,uuid,text,uuid,bigint,timestamptz,timestamptz,jsonb)"),
        (_REVOKE, "revoke_fact(uuid,uuid,text,uuid,bigint)"),
    ):
        op.execute(ddl)
        op.execute(f"REVOKE ALL ON FUNCTION authority_publication_api.{signature} FROM PUBLIC")
        op.execute(
            f"GRANT EXECUTE ON FUNCTION authority_publication_api.{signature} TO execution_authority_publisher"
        )
    op.execute("RESET ROLE")


def downgrade() -> None:
    """保护已发布事实及撤销历史。"""
    raise RuntimeError("Authority publication is forward-only")

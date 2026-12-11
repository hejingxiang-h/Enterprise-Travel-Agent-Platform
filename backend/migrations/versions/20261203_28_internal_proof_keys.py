"""隔离的内部 Proof 公钥目录和受限验签读取、失信入口。"""

# ruff: noqa: E501
from alembic import op

revision = "20261203_28"
down_revision = "20261203_27"
branch_labels = None
depends_on = None

_OWNER = "execution_proof_key_owner"
_TENANT = "tenant_id::text=pg_catalog.current_setting('app.tenant_id',true)"

_DDL = (
    """CREATE TABLE public.execution_proof_principals (
      tenant_id uuid NOT NULL, task_id uuid NOT NULL, login_name name NOT NULL,
      principal_id uuid NOT NULL, credential_epoch bigint NOT NULL CHECK(credential_epoch>0),
      purpose text NOT NULL CHECK(purpose IN ('ISSUER','VERIFIER','KEY_ADMIN')),
      expires_at timestamptz NOT NULL CHECK(isfinite(expires_at)), revoked_at timestamptz,
      PRIMARY KEY(tenant_id,task_id,login_name),
      UNIQUE(tenant_id,task_id,principal_id,credential_epoch),
      UNIQUE(tenant_id,task_id,principal_id,credential_epoch,purpose),
      FOREIGN KEY(tenant_id,task_id) REFERENCES public.agent_tasks(tenant_id,id) ON DELETE RESTRICT
    )""",
    """CREATE TABLE public.execution_proof_keys (
      tenant_id uuid NOT NULL, task_id uuid NOT NULL, key_id text NOT NULL,
      key_version bigint NOT NULL CHECK(key_version>0),
      issuer_id uuid NOT NULL, issuer_credential_epoch bigint NOT NULL,
      issuer_purpose text NOT NULL DEFAULT 'ISSUER' CHECK(issuer_purpose='ISSUER'),
      public_key bytea NOT NULL CHECK(octet_length(public_key)=32),
      not_before timestamptz NOT NULL, expires_at timestamptz NOT NULL,
      PRIMARY KEY(tenant_id,task_id,key_id,key_version),
      CHECK(key_id ~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$'),
      CHECK(isfinite(not_before) AND isfinite(expires_at) AND not_before<expires_at),
      FOREIGN KEY(tenant_id,task_id,issuer_id,issuer_credential_epoch,issuer_purpose)
        REFERENCES public.execution_proof_principals(tenant_id,task_id,principal_id,credential_epoch,purpose)
        ON DELETE RESTRICT
    )""",
    """CREATE TABLE public.execution_proof_key_revocations (
      tenant_id uuid NOT NULL, task_id uuid NOT NULL, key_id text NOT NULL, key_version bigint NOT NULL,
      revoked_by uuid NOT NULL, revoked_at timestamptz NOT NULL, untrusted_from timestamptz NOT NULL,
      PRIMARY KEY(tenant_id,task_id,key_id,key_version),
      CHECK(isfinite(untrusted_from) AND untrusted_from<=revoked_at),
      FOREIGN KEY(tenant_id,task_id,key_id,key_version)
        REFERENCES public.execution_proof_keys(tenant_id,task_id,key_id,key_version) ON DELETE RESTRICT
    )""",
)

_AUTH = """
 IF left(current_database(),11)<>'relay_test_' OR
    p_tenant::text IS DISTINCT FROM current_setting('app.tenant_id',true) THEN RAISE insufficient_privilege; END IF;
 SELECT p.* INTO caller FROM public.execution_proof_principals p
 WHERE (p.tenant_id,p.task_id,p.login_name,p.purpose)=(p_tenant,p_task,session_user,'{purpose}') FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
"""

_READ = f"""
CREATE FUNCTION execution_proof_key_api.read_key(p_tenant uuid,p_task uuid,p_key text,p_version bigint)
RETURNS TABLE(public_key bytea,issuer_id uuid,issuer_credential_epoch bigint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp SET lock_timeout='2s' AS $body$
DECLARE
 caller public.execution_proof_principals%ROWTYPE;
 issuer public.execution_proof_principals%ROWTYPE;
 k public.execution_proof_keys%ROWTYPE;
 v_now timestamptz;
BEGIN
 IF left(current_database(),11)<>'relay_test_' OR
    p_tenant::text IS DISTINCT FROM current_setting('app.tenant_id',true) THEN RAISE insufficient_privilege; END IF;
 -- 先定位不可变 Key，再以固定 ISSUER → VERIFIER 顺序取得主体锁。
 SELECT x.* INTO k FROM public.execution_proof_keys x
 WHERE (x.tenant_id,x.task_id,x.key_id,x.key_version)=(p_tenant,p_task,p_key,p_version);
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT p.* INTO issuer FROM public.execution_proof_principals p
 WHERE (p.tenant_id,p.task_id,p.principal_id,p.credential_epoch,p.purpose)=
       (p_tenant,p_task,k.issuer_id,k.issuer_credential_epoch,'ISSUER') FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 {_AUTH.format(purpose="VERIFIER")}
 SELECT x.* INTO k FROM public.execution_proof_keys x
 WHERE (x.tenant_id,x.task_id,x.key_id,x.key_version)=(p_tenant,p_task,p_key,p_version) FOR SHARE;
 IF NOT FOUND OR k.issuer_id=caller.principal_id OR
    (k.issuer_id,k.issuer_credential_epoch) IS DISTINCT FROM (issuer.principal_id,issuer.credential_epoch)
 THEN RAISE insufficient_privilege; END IF;
 v_now := clock_timestamp();
 IF caller.revoked_at IS NOT NULL OR caller.expires_at<=v_now OR issuer.revoked_at IS NOT NULL
  OR issuer.expires_at<=v_now OR v_now<k.not_before OR v_now>=k.expires_at
  OR EXISTS(SELECT 1 FROM public.execution_proof_key_revocations r WHERE
     (r.tenant_id,r.task_id,r.key_id,r.key_version)=(p_tenant,p_task,p_key,p_version))
 THEN RAISE insufficient_privilege; END IF;
 RETURN QUERY SELECT k.public_key,k.issuer_id,k.issuer_credential_epoch;
END
$body$
"""

_REVOKE = f"""
CREATE FUNCTION execution_proof_key_api.revoke_key(
 p_tenant uuid,p_task uuid,p_key text,p_version bigint,p_untrusted_from timestamptz
) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp
SET lock_timeout='2s' AS $body$
DECLARE
 caller public.execution_proof_principals%ROWTYPE;
 k public.execution_proof_keys%ROWTYPE;
 v_now timestamptz;
 prior timestamptz;
BEGIN
 {_AUTH.format(purpose="KEY_ADMIN")}
 SELECT x.* INTO k FROM public.execution_proof_keys x
 WHERE (x.tenant_id,x.task_id,x.key_id,x.key_version)=(p_tenant,p_task,p_key,p_version) FOR NO KEY UPDATE;
 IF NOT FOUND OR k.issuer_id=caller.principal_id THEN RAISE insufficient_privilege; END IF;
 v_now := clock_timestamp();
 IF caller.revoked_at IS NOT NULL OR caller.expires_at<=v_now OR isfinite(p_untrusted_from) IS NOT TRUE
    OR p_untrusted_from>v_now THEN RAISE insufficient_privilege; END IF;
 SELECT r.untrusted_from INTO prior FROM public.execution_proof_key_revocations r
 WHERE (r.tenant_id,r.task_id,r.key_id,r.key_version)=(p_tenant,p_task,p_key,p_version);
 IF FOUND THEN
    IF prior IS DISTINCT FROM p_untrusted_from THEN RAISE unique_violation USING MESSAGE='Key revocation conflict'; END IF;
    RETURN;
 END IF;
 INSERT INTO public.execution_proof_key_revocations
 VALUES(p_tenant,p_task,p_key,p_version,caller.principal_id,v_now,p_untrusted_from);
END
$body$
"""


def upgrade() -> None:
    """分别开放验签专用读操作及安全管理员撤销。"""
    for ddl in _DDL:
        op.execute(ddl)
    for table, column in (
        ("execution_proof_principals", "revoked_at"),
        ("execution_proof_keys", "expires_at"),
        ("execution_proof_key_revocations", None),
    ):
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON public.{table} FROM PUBLIC")
        op.execute(f"GRANT SELECT ON public.{table} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY proof_key_read ON public.{table} FOR SELECT TO {_OWNER} USING ({_TENANT})"
        )
        if column:
            op.execute(f"GRANT UPDATE ({column}) ON public.{table} TO {_OWNER}")
            op.execute(
                f"CREATE POLICY proof_key_lock ON public.{table} FOR UPDATE TO {_OWNER} USING ({_TENANT}) WITH CHECK (false)"
            )
    op.execute(f"GRANT INSERT ON public.execution_proof_key_revocations TO {_OWNER}")
    op.execute(
        f"CREATE POLICY proof_key_revoke ON public.execution_proof_key_revocations FOR INSERT TO {_OWNER} WITH CHECK ({_TENANT})"
    )
    op.execute(f"SET LOCAL ROLE {_OWNER}")
    for ddl, function, role in (
        (_READ, "read_key(uuid,uuid,text,bigint)", "execution_proof_verifier"),
        (_REVOKE, "revoke_key(uuid,uuid,text,bigint,timestamptz)", "execution_proof_key_admin"),
    ):
        op.execute(ddl)
        op.execute(f"REVOKE ALL ON FUNCTION execution_proof_key_api.{function} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION execution_proof_key_api.{function} TO {role}")
    op.execute("RESET ROLE")


def downgrade() -> None:
    """当前 Key 与失信历史不得通过降级删除。"""
    raise RuntimeError("Internal proof Key Directory is forward-only")

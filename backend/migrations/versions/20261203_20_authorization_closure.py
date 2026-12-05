# PostgreSQL 函数和约束保留完整签名。
# ruff: noqa: E501
"""关闭受限主体、Verifier 授权及 Provider 信任配置管理。"""

from alembic import op

revision = "20261203_20"
down_revision = "20261203_19"
branch_labels = None
depends_on = None

_OWNER = "authorization_function_owner"
_TENANT = "tenant_id::text = pg_catalog.current_setting('app.tenant_id', true)"
_SCOPE = """
CREATE TABLE public.worker_authorization_management_scopes (
    tenant_id uuid NOT NULL CONSTRAINT fk_worker_authorization_management_scopes_tenant_id_tenants REFERENCES public.tenants(id) ON DELETE RESTRICT,
    login_name name NOT NULL,
    capability text NOT NULL CONSTRAINT ck_worker_authorization_management_scopes_capability CHECK (capability IN ('PRINCIPAL','VERIFIER_GRANT','TRUST')),
    actor_id uuid NOT NULL,
    expires_at timestamptz NOT NULL,
    CONSTRAINT pk_worker_authorization_management_scopes PRIMARY KEY (tenant_id, login_name, capability)
)
"""
_TASK_SCOPE = """
CREATE TABLE public.worker_verifier_management_tasks (
    tenant_id uuid NOT NULL,
    login_name name NOT NULL,
    task_id uuid NOT NULL,
    CONSTRAINT pk_worker_verifier_management_tasks PRIMARY KEY (tenant_id, login_name, task_id),
    CONSTRAINT fk_verifier_management_task FOREIGN KEY (tenant_id, task_id)
        REFERENCES public.agent_tasks(tenant_id, id) ON DELETE RESTRICT
)
"""
_NEW_TABLES = ("worker_authorization_management_scopes", "worker_verifier_management_tasks")
_DIRECTORIES = (
    "worker_recovery_principals",
    "worker_evidence_verifier_principals",
    "worker_provider_trust_accounts",
    "worker_provider_trust_keys",
    "worker_evidence_verifier_task_grants",
)
_LOCK_ONLY = {
    "worker_authorization_management_scopes": "expires_at",
    "worker_verifier_management_tasks": "task_id",
    "worker_provider_trust_accounts": "provider",
    "agent_tasks": "status",
    "worker_side_effects": "version",
    "worker_side_effect_attempts": "permit_state",
}
_MUTABLE = {
    "worker_recovery_principals": "status, revoked_at",
    "worker_evidence_verifier_principals": "status, revoked_at",
    "worker_provider_trust_keys": "revoked_at, untrusted_from",
    "worker_evidence_verifier_task_grants": "status, revoked_at, revoked_by",
}


def _scope_check(capability: str, task: bool = False, *, lock: bool = False) -> str:
    """先快速拒绝未授权会话，再按 Principal 顺序复核并锁定授权。"""
    locking = "FOR SHARE" if lock else ""
    task_check = (
        f"""
        PERFORM 1 FROM public.worker_verifier_management_tasks
          WHERE login_name=session_user AND tenant_id=p_tenant AND task_id=p_task {locking};
        IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    """
        if task
        else ""
    )
    return f"""
        IF p_tenant::text IS DISTINCT FROM pg_catalog.current_setting('app.tenant_id', true)
        THEN RAISE insufficient_privilege; END IF;
        SELECT actor_id,expires_at INTO v_actor,v_scope_end
          FROM public.worker_authorization_management_scopes
          WHERE login_name=session_user AND tenant_id=p_tenant AND capability='{capability}'
            AND expires_at > pg_catalog.clock_timestamp() {locking};
        IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
        {task_check}
    """


def _principal(table: str, identifier: str, group: str) -> str:
    """用部署预先配置且实际存在的 LOGIN 建立不可覆盖的身份绑定。"""
    return f"""
    CREATE FUNCTION authorization_api.manage_{identifier}_principal(
        p_tenant uuid, p_id uuid, p_login name, p_epoch bigint, p_expires timestamptz,
        p_revoke boolean
    ) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp
    SET lock_timeout='2s' AS $body$
    DECLARE
        v_actor uuid;
        v_scope_end timestamptz;
        v_epoch bigint;
        v_now timestamptz;
    BEGIN
        {_scope_check("PRINCIPAL")}
        IF p_revoke IS NULL THEN RAISE invalid_parameter_value; END IF;
        IF p_revoke THEN
            SELECT credential_version INTO v_epoch FROM public.{table}
              WHERE tenant_id=p_tenant AND {identifier}_id=p_id AND login_name=p_login
              FOR NO KEY UPDATE;
            IF NOT FOUND OR v_epoch IS DISTINCT FROM p_epoch THEN
                RAISE insufficient_privilege;
            END IF;
        END IF;
        {_scope_check("PRINCIPAL", lock=True)}
        v_now := pg_catalog.clock_timestamp();
        IF p_revoke THEN
            UPDATE public.{table} SET status='REVOKED',revoked_at=v_now
              WHERE tenant_id=p_tenant AND login_name=p_login AND status='ACTIVE';
            RETURN;
        END IF;
        IF NOT EXISTS (
            SELECT 1 FROM pg_catalog.pg_roles r WHERE r.rolname=p_login
              AND r.rolcanlogin AND NOT (
                  r.rolsuper OR r.rolbypassrls OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication
              ) AND pg_catalog.pg_has_role(r.oid,'{group}','USAGE')
              AND NOT pg_catalog.pg_has_role(r.oid,'authorization_function_owner','MEMBER')
              AND NOT pg_catalog.pg_has_role(r.oid,'recovery_auth_function_owner','MEMBER')
              AND NOT pg_catalog.pg_has_role(r.oid,'app_runtime','MEMBER')
              AND NOT pg_catalog.pg_has_role(r.oid,'app_migrator','MEMBER')
              AND NOT pg_catalog.pg_has_role(r.oid,'principal_admin','MEMBER')
              AND NOT pg_catalog.pg_has_role(r.oid,'verifier_grant_admin','MEMBER')
              AND NOT pg_catalog.pg_has_role(r.oid,'provider_trust_admin','MEMBER')
              AND NOT pg_catalog.pg_has_role(r.oid,'recovery_grant_admin','MEMBER')
              AND NOT pg_catalog.pg_has_role(r.oid,
                  '{"worker_evidence_verifier" if group == "worker_recovery" else "worker_recovery"}',
                  'MEMBER')
        ) OR p_expires IS NULL OR p_expires <= v_now OR p_expires > v_scope_end THEN
            RAISE insufficient_privilege;
        END IF;
        INSERT INTO public.{table}
          (tenant_id,{identifier}_id,login_name,credential_version,status,created_at,expires_at)
          VALUES (p_tenant,p_id,p_login,p_epoch,'ACTIVE',v_now,p_expires);
    END
    $body$
    """


_ACCOUNT = f"""
CREATE FUNCTION authorization_api.register_provider_account(
    p_tenant uuid,p_provider text,p_account text
) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp
SET lock_timeout='2s' AS $body$
DECLARE v_actor uuid; v_scope_end timestamptz;
BEGIN
    {_scope_check("TRUST", lock=True)}
    INSERT INTO public.worker_provider_trust_accounts (tenant_id,provider,provider_account_ref)
      VALUES (p_tenant,p_provider,p_account);
END
$body$
"""

_KEY = f"""
CREATE FUNCTION authorization_api.manage_signing_key(
    p_tenant uuid,p_verifier uuid,p_provider text,p_account text,p_key text,
    p_public bytea,p_signature_version bigint,p_not_before timestamptz,p_expires timestamptz,
    p_revoke boolean,p_untrusted_from timestamptz
) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp
SET lock_timeout='2s' AS $body$
DECLARE
    v_actor uuid;
    v_scope_end timestamptz;
    v_status text;
    v_principal_end timestamptz;
    v_now timestamptz;
BEGIN
    {_scope_check("TRUST")}
    SELECT status,expires_at INTO v_status,v_principal_end
      FROM public.worker_evidence_verifier_principals
      WHERE tenant_id=p_tenant AND verifier_id=p_verifier FOR SHARE;
    IF NOT FOUND OR p_revoke IS NULL THEN RAISE insufficient_privilege; END IF;
    {_scope_check("TRUST", lock=True)}
    PERFORM 1 FROM public.worker_provider_trust_accounts
      WHERE tenant_id=p_tenant AND provider=p_provider AND provider_account_ref=p_account
      FOR KEY SHARE;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    IF p_revoke THEN
        PERFORM 1 FROM public.worker_provider_trust_keys WHERE tenant_id=p_tenant
          AND signing_key_id=p_key AND verifier_id=p_verifier AND provider=p_provider
          AND provider_account_ref=p_account FOR NO KEY UPDATE;
        IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    END IF;
    v_now := pg_catalog.clock_timestamp();
    IF v_scope_end <= v_now THEN RAISE insufficient_privilege; END IF;
    IF p_revoke THEN
        UPDATE public.worker_provider_trust_keys
          SET revoked_at=v_now,untrusted_from=p_untrusted_from
          WHERE tenant_id=p_tenant AND signing_key_id=p_key AND revoked_at IS NULL;
        IF NOT FOUND THEN RAISE object_not_in_prerequisite_state; END IF;
    ELSE
        IF v_status <> 'ACTIVE' OR v_principal_end <= v_now OR p_expires <= v_now
            OR p_key IS NULL OR pg_catalog.length(p_key)=0 OR p_untrusted_from IS NOT NULL THEN
            RAISE invalid_parameter_value;
        END IF;
        INSERT INTO public.worker_provider_trust_keys
          (tenant_id,signing_key_id,provider,provider_account_ref,verifier_id,algorithm,
           signature_version,public_key,not_before,expires_at)
          VALUES (p_tenant,p_key,p_provider,p_account,p_verifier,'Ed25519',p_signature_version,
                  p_public,p_not_before,p_expires);
    END IF;
END
$body$
"""

_GRANT = f"""
CREATE FUNCTION authorization_api.manage_verifier_grant(
    p_tenant uuid,p_verifier uuid,p_task uuid,p_ledger uuid,p_generation bigint,
    p_provider text,p_account text,p_purpose text,p_expected bigint,p_revoke boolean,
    p_not_before timestamptz,p_expires timestamptz,p_decision uuid,
    p_independent_review boolean DEFAULT false
) RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp
SET lock_timeout='2s' AS $body$
DECLARE
    v_actor uuid; v_scope_end timestamptz; v_now timestamptz;
    v_principal public.worker_evidence_verifier_principals%ROWTYPE;
    v_previous public.worker_evidence_verifier_task_grants%ROWTYPE;
    v_version bigint;
BEGIN
    {_scope_check("VERIFIER_GRANT", task=True)}
    IF p_expected IS NULL OR p_revoke IS NULL OR p_independent_review IS NULL
       OR (p_revoke AND p_independent_review) THEN RAISE invalid_parameter_value; END IF;
    SELECT * INTO v_principal FROM public.worker_evidence_verifier_principals
      WHERE tenant_id=p_tenant AND verifier_id=p_verifier FOR NO KEY UPDATE;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    {_scope_check("VERIFIER_GRANT", task=True, lock=True)}
    -- 在 Grant 锁之前保护全部外键父行，含指定历史代次。
    PERFORM 1 FROM public.worker_provider_trust_accounts WHERE tenant_id=p_tenant
      AND provider=p_provider AND provider_account_ref=p_account FOR KEY SHARE;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    PERFORM 1 FROM public.agent_tasks WHERE tenant_id=p_tenant AND id=p_task FOR KEY SHARE;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    PERFORM 1 FROM public.worker_side_effects WHERE tenant_id=p_tenant AND task_id=p_task
      AND id=p_ledger AND provider=p_provider AND provider_account_ref=p_account FOR KEY SHARE;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    PERFORM 1 FROM public.worker_side_effect_attempts WHERE tenant_id=p_tenant
      AND ledger_id=p_ledger AND generation=p_generation FOR KEY SHARE;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    SELECT * INTO v_previous FROM public.worker_evidence_verifier_task_grants
      WHERE tenant_id=p_tenant AND verifier_id=p_verifier AND task_id=p_task
      ORDER BY grant_version DESC LIMIT 1 FOR NO KEY UPDATE;
    v_now := pg_catalog.clock_timestamp();
    v_version := coalesce(v_previous.grant_version,0);
    IF v_scope_end <= v_now OR (NOT p_revoke AND (
      v_principal.status <> 'ACTIVE' OR v_principal.expires_at <= v_now)) THEN
        RAISE insufficient_privilege;
    END IF;
    IF v_version <> p_expected THEN
        RAISE serialization_failure USING MESSAGE='Verifier grant version conflict';
    END IF;
    IF v_version > 0 AND NOT p_independent_review AND (
        v_previous.status <> 'ACTIVE'
        OR ROW(v_previous.ledger_id,v_previous.generation,v_previous.provider,
               v_previous.provider_account_ref,v_previous.purpose)
           IS DISTINCT FROM ROW(p_ledger,p_generation,p_provider,p_account,p_purpose)
    ) THEN
        RAISE object_not_in_prerequisite_state USING MESSAGE='Verifier scope or state conflict';
    END IF;
    IF p_revoke THEN
        IF v_version=0 THEN RAISE insufficient_privilege; END IF;
        UPDATE public.worker_evidence_verifier_task_grants
          SET status='REVOKED',revoked_by=v_actor,revoked_at=v_now
          WHERE tenant_id=p_tenant AND verifier_id=p_verifier AND task_id=p_task
            AND grant_version=v_version;
        RETURN v_version;
    END IF;
    IF p_decision IS NULL OR p_expires IS NULL OR p_expires <= v_now
       OR p_expires > least(v_principal.expires_at,v_scope_end)
       OR (p_not_before IS NOT NULL AND p_not_before < v_now)
       OR (v_previous.status='ACTIVE' AND v_previous.expires_at > v_now) THEN
        RAISE invalid_parameter_value USING MESSAGE='Verifier grant window or review rejected';
    END IF;
    IF v_previous.status='ACTIVE' THEN
        UPDATE public.worker_evidence_verifier_task_grants SET status='SUPERSEDED'
          WHERE tenant_id=p_tenant AND verifier_id=p_verifier AND task_id=p_task
            AND grant_version=v_version;
    END IF;
    INSERT INTO public.worker_evidence_verifier_task_grants (
        tenant_id,verifier_id,task_id,ledger_id,generation,provider,provider_account_ref,
        purpose,grant_version,status,issued_by,issued_at,not_before,expires_at,authorization_id
    ) VALUES (
        p_tenant,p_verifier,p_task,p_ledger,p_generation,p_provider,p_account,p_purpose,
        v_version+1,'ACTIVE',v_actor,v_now,coalesce(p_not_before,v_now),p_expires,p_decision
    );
    RETURN v_version+1;
END
$body$
"""

_READ = """
CREATE FUNCTION authorization_api.read_verifier_grant(
    p_tenant uuid,p_task uuid,p_ledger uuid,p_generation bigint,p_purpose text
) RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp
SET lock_timeout='2s' AS $body$
DECLARE v_now timestamptz; v_id uuid; v_result bigint;
BEGIN
    IF p_tenant::text IS DISTINCT FROM pg_catalog.current_setting('app.tenant_id',true)
    THEN RETURN NULL; END IF;
    SELECT verifier_id INTO v_id FROM public.worker_evidence_verifier_principals
      WHERE tenant_id=p_tenant AND login_name=session_user AND status='ACTIVE'
        AND expires_at>pg_catalog.clock_timestamp() FOR SHARE;
    IF NOT FOUND THEN RETURN NULL; END IF;
    -- 先锁同一 Principal。管理操作也持有此锁，因此此快照不需要回锁业务父对象。
    v_now := pg_catalog.clock_timestamp();
    SELECT g.grant_version INTO v_result
      FROM public.worker_evidence_verifier_task_grants g
      JOIN public.worker_evidence_verifier_principals p
        ON p.tenant_id=g.tenant_id AND p.verifier_id=g.verifier_id
      WHERE g.tenant_id=p_tenant AND g.verifier_id=v_id AND g.task_id=p_task
        AND g.ledger_id=p_ledger AND g.generation=p_generation AND g.purpose=p_purpose
        AND p.expires_at>v_now AND g.status='ACTIVE' AND g.not_before<=v_now AND g.expires_at>v_now;
    RETURN v_result;
END
$body$
"""

_FUNCTIONS = (
    (
        "manage_recovery_principal(uuid,uuid,name,bigint,timestamptz,boolean)",
        "principal_admin",
        _principal("worker_recovery_principals", "recovery", "worker_recovery"),
    ),
    (
        "manage_verifier_principal(uuid,uuid,name,bigint,timestamptz,boolean)",
        "principal_admin",
        _principal("worker_evidence_verifier_principals", "verifier", "worker_evidence_verifier"),
    ),
    ("register_provider_account(uuid,text,text)", "provider_trust_admin", _ACCOUNT),
    (
        "manage_signing_key(uuid,uuid,text,text,text,bytea,bigint,timestamptz,timestamptz,boolean,timestamptz)",
        "provider_trust_admin",
        _KEY,
    ),
    (
        "manage_verifier_grant(uuid,uuid,uuid,uuid,bigint,text,text,text,bigint,boolean,timestamptz,timestamptz,uuid,boolean)",
        "verifier_grant_admin",
        _GRANT,
    ),
    ("read_verifier_grant(uuid,uuid,uuid,bigint,text)", "worker_evidence_verifier", _READ),
)


def upgrade() -> None:
    """管理入口仅持有指定列的更新权限，业务父行保持不可改写。"""
    op.execute(_SCOPE)
    op.execute(_TASK_SCOPE)
    op.execute(
        "ALTER TABLE public.worker_evidence_verifier_task_grants ADD COLUMN authorization_id uuid"
    )
    op.execute(
        "ALTER TABLE public.worker_evidence_verifier_task_grants "
        "ADD CONSTRAINT uq_verifier_authorization UNIQUE (tenant_id,authorization_id)"
    )
    # 计划生效的密钥也必须能撤销，不能让旧约束排除紧急撤销。
    op.execute(
        "ALTER TABLE public.worker_provider_trust_keys "
        "DROP CONSTRAINT ck_worker_provider_trust_keys_lifecycle"
    )
    op.execute(
        "ALTER TABLE public.worker_provider_trust_keys ADD CONSTRAINT "
        "ck_worker_provider_trust_keys_lifecycle CHECK (algorithm='Ed25519' "
        "AND signature_version=1 AND octet_length(public_key)=32 "
        "AND not_before < expires_at AND (untrusted_from IS NULL OR "
        "(revoked_at IS NOT NULL AND untrusted_from<=revoked_at)))"
    )
    for table in _NEW_TABLES:
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON public.{table} FROM PUBLIC")
    owner = _OWNER
    for table in (
        *_NEW_TABLES,
        *_DIRECTORIES,
        "agent_tasks",
        "worker_side_effects",
        "worker_side_effect_attempts",
    ):
        columns = {
            "agent_tasks": " (tenant_id,id)",
            "worker_side_effects": " (tenant_id,task_id,id,provider,provider_account_ref)",
            "worker_side_effect_attempts": " (tenant_id,ledger_id,generation)",
        }.get(table, "")
        op.execute(f"GRANT SELECT{columns} ON public.{table} TO {owner}")
        op.execute(
            f"CREATE POLICY authorization_read ON public.{table} FOR SELECT "
            f"TO {owner} USING ({_TENANT})"
        )
    for table, column in _LOCK_ONLY.items():
        op.execute(f"GRANT UPDATE ({column}) ON public.{table} TO {owner}")
        op.execute(
            f"CREATE POLICY authorization_lock ON public.{table} FOR UPDATE "
            f"TO {owner} USING ({_TENANT}) WITH CHECK (false)"
        )
    for table in _DIRECTORIES:
        op.execute(f"GRANT INSERT ON public.{table} TO {owner}")
        op.execute(
            f"CREATE POLICY authorization_insert ON public.{table} FOR INSERT "
            f"TO {owner} WITH CHECK ({_TENANT})"
        )
    for table, columns in _MUTABLE.items():
        op.execute(f"GRANT UPDATE ({columns}) ON public.{table} TO {owner}")
        op.execute(
            f"CREATE POLICY authorization_update ON public.{table} FOR UPDATE "
            f"TO {owner} USING ({_TENANT}) WITH CHECK ({_TENANT})"
        )
    op.execute(f"SET LOCAL ROLE {owner}")
    for signature, role, sql in _FUNCTIONS:
        op.execute(sql)
        op.execute(f"REVOKE ALL ON FUNCTION authorization_api.{signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION authorization_api.{signature} TO {role}")
    op.execute("RESET ROLE")


def downgrade() -> None:
    """授权历史只能以前向迁移维护。"""
    raise RuntimeError("Authorization closure is forward-only")

# PostgreSQL 约束定义保持与 ORM 一一对应。
# ruff: noqa: E501
"""建立受限写入身份与授权基础，不开放业务执行。"""

from alembic import op

revision = "20261203_19"
down_revision = "20261203_18"
branch_labels = None
depends_on = None

_DDL = (
    """ALTER TABLE public.worker_side_effects ADD CONSTRAINT uq_side_effects_tenant_task_account
    UNIQUE (tenant_id, task_id, id, provider, provider_account_ref)""",
    """CREATE TABLE public.worker_recovery_principals (
	recovery_id UUID NOT NULL,
	login_name NAME NOT NULL,
	tenant_id UUID NOT NULL,
	credential_version BIGINT NOT NULL,
	status TEXT NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
	revoked_at TIMESTAMP WITH TIME ZONE,
	CONSTRAINT pk_worker_recovery_principals PRIMARY KEY (login_name),
	CONSTRAINT uq_recovery_principals_identity UNIQUE (recovery_id),
	CONSTRAINT uq_recovery_principals_tenant_identity UNIQUE (tenant_id, recovery_id),
	CONSTRAINT ck_worker_recovery_principals_lifecycle CHECK (status IN ('ACTIVE','REVOKED') AND credential_version > 0 AND created_at < expires_at AND ((status='REVOKED') = (revoked_at IS NOT NULL)) AND (revoked_at IS NULL OR revoked_at >= created_at)),
	CONSTRAINT fk_worker_recovery_principals_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES public.tenants (id) ON DELETE RESTRICT
)""",
    """ALTER TABLE public.worker_recovery_principals ENABLE ROW LEVEL SECURITY""",
    """ALTER TABLE public.worker_recovery_principals FORCE ROW LEVEL SECURITY""",
    """REVOKE ALL ON TABLE public.worker_recovery_principals FROM PUBLIC""",
    """CREATE TABLE public.worker_evidence_verifier_principals (
	verifier_id UUID NOT NULL,
	login_name NAME NOT NULL,
	tenant_id UUID NOT NULL,
	credential_version BIGINT NOT NULL,
	status TEXT NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
	revoked_at TIMESTAMP WITH TIME ZONE,
	CONSTRAINT pk_worker_evidence_verifier_principals PRIMARY KEY (login_name),
	CONSTRAINT uq_verifier_principals_identity UNIQUE (verifier_id),
	CONSTRAINT uq_verifier_principals_tenant_identity UNIQUE (tenant_id, verifier_id),
	CONSTRAINT ck_worker_evidence_verifier_principals_lifecycle CHECK (status IN ('ACTIVE','REVOKED') AND credential_version > 0 AND created_at < expires_at AND ((status='REVOKED') = (revoked_at IS NOT NULL)) AND (revoked_at IS NULL OR revoked_at >= created_at)),
	CONSTRAINT fk_worker_evidence_verifier_principals_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES public.tenants (id) ON DELETE RESTRICT
)""",
    """ALTER TABLE public.worker_evidence_verifier_principals ENABLE ROW LEVEL SECURITY""",
    """ALTER TABLE public.worker_evidence_verifier_principals FORCE ROW LEVEL SECURITY""",
    """REVOKE ALL ON TABLE public.worker_evidence_verifier_principals FROM PUBLIC""",
    """CREATE TABLE public.worker_recovery_authorization_scopes (
	login_name NAME NOT NULL,
	tenant_id UUID NOT NULL,
	task_id UUID NOT NULL,
	actor_id UUID NOT NULL,
	can_issue BOOLEAN NOT NULL,
	can_revoke BOOLEAN NOT NULL,
	expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
	CONSTRAINT pk_worker_recovery_authorization_scopes PRIMARY KEY (login_name, tenant_id, task_id),
	CONSTRAINT fk_recovery_management_task FOREIGN KEY(tenant_id, task_id) REFERENCES public.agent_tasks (tenant_id, id) ON DELETE RESTRICT,
	CONSTRAINT ck_worker_recovery_authorization_scopes_allowed_action CHECK (can_issue OR can_revoke)
)""",
    """ALTER TABLE public.worker_recovery_authorization_scopes ENABLE ROW LEVEL SECURITY""",
    """ALTER TABLE public.worker_recovery_authorization_scopes FORCE ROW LEVEL SECURITY""",
    """REVOKE ALL ON TABLE public.worker_recovery_authorization_scopes FROM PUBLIC""",
    """CREATE TABLE public.worker_provider_trust_accounts (
	tenant_id UUID NOT NULL,
	provider TEXT NOT NULL,
	provider_account_ref TEXT NOT NULL,
	CONSTRAINT pk_worker_provider_trust_accounts PRIMARY KEY (tenant_id, provider, provider_account_ref),
	CONSTRAINT ck_worker_provider_trust_accounts_identity CHECK (length(provider)>0 AND length(provider_account_ref)>0),
	CONSTRAINT fk_worker_provider_trust_accounts_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES public.tenants (id) ON DELETE RESTRICT
)""",
    """ALTER TABLE public.worker_provider_trust_accounts ENABLE ROW LEVEL SECURITY""",
    """ALTER TABLE public.worker_provider_trust_accounts FORCE ROW LEVEL SECURITY""",
    """REVOKE ALL ON TABLE public.worker_provider_trust_accounts FROM PUBLIC""",
    """CREATE TABLE public.worker_provider_trust_keys (
	tenant_id UUID NOT NULL,
	signing_key_id TEXT NOT NULL,
	provider TEXT NOT NULL,
	provider_account_ref TEXT NOT NULL,
	verifier_id UUID NOT NULL,
	algorithm TEXT NOT NULL,
	signature_version BIGINT NOT NULL,
	public_key BYTEA NOT NULL,
	not_before TIMESTAMP WITH TIME ZONE NOT NULL,
	expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
	revoked_at TIMESTAMP WITH TIME ZONE,
	untrusted_from TIMESTAMP WITH TIME ZONE,
	CONSTRAINT pk_worker_provider_trust_keys PRIMARY KEY (tenant_id, signing_key_id),
	CONSTRAINT fk_provider_trust_key_account FOREIGN KEY(tenant_id, provider, provider_account_ref) REFERENCES public.worker_provider_trust_accounts (tenant_id, provider, provider_account_ref) ON DELETE RESTRICT,
	CONSTRAINT fk_provider_trust_key_verifier FOREIGN KEY(tenant_id, verifier_id) REFERENCES public.worker_evidence_verifier_principals (tenant_id, verifier_id) ON DELETE RESTRICT,
	CONSTRAINT ck_worker_provider_trust_keys_lifecycle CHECK (algorithm='Ed25519' AND signature_version=1 AND octet_length(public_key)=32 AND not_before < expires_at AND (revoked_at IS NULL OR revoked_at >= not_before) AND (untrusted_from IS NULL OR (revoked_at IS NOT NULL AND untrusted_from<=revoked_at)))
)""",
    """ALTER TABLE public.worker_provider_trust_keys ENABLE ROW LEVEL SECURITY""",
    """ALTER TABLE public.worker_provider_trust_keys FORCE ROW LEVEL SECURITY""",
    """REVOKE ALL ON TABLE public.worker_provider_trust_keys FROM PUBLIC""",
    """CREATE TABLE public.worker_recovery_task_grants (
	recovery_id UUID NOT NULL,
	authorization_id UUID NOT NULL,
	purposes TEXT[] NOT NULL,
	tenant_id UUID NOT NULL,
	task_id UUID NOT NULL,
	grant_version BIGINT NOT NULL,
	status TEXT NOT NULL,
	issued_by UUID NOT NULL,
	issued_at TIMESTAMP WITH TIME ZONE NOT NULL,
	not_before TIMESTAMP WITH TIME ZONE NOT NULL,
	expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
	revoked_by UUID,
	revoked_at TIMESTAMP WITH TIME ZONE,
	CONSTRAINT pk_worker_recovery_task_grants PRIMARY KEY (tenant_id, recovery_id, task_id, grant_version),
	CONSTRAINT fk_recovery_grant_principal FOREIGN KEY(tenant_id, recovery_id) REFERENCES public.worker_recovery_principals (tenant_id, recovery_id) ON DELETE RESTRICT,
	CONSTRAINT fk_recovery_grant_task FOREIGN KEY(tenant_id, task_id) REFERENCES public.agent_tasks (tenant_id, id) ON DELETE RESTRICT,
	CONSTRAINT uq_recovery_authorization UNIQUE (tenant_id, authorization_id),
	CONSTRAINT ck_worker_recovery_task_grants_lifecycle CHECK (grant_version > 0 AND status IN ('ACTIVE','REVOKED','SUPERSEDED') AND issued_at <= not_before AND not_before < expires_at AND ((status='REVOKED' AND revoked_at IS NOT NULL AND revoked_by IS NOT NULL AND revoked_at >= issued_at) OR (status<>'REVOKED' AND revoked_at IS NULL AND revoked_by IS NULL))),
	CONSTRAINT ck_worker_recovery_task_grants_purposes CHECK (cardinality(purposes)>0 AND array_position(purposes,NULL) IS NULL AND purposes <@ ARRAY['ANALYZE','CLOSE_EXPIRED','UNKNOWN_HANDOFF','RECONCILE']::text[])
)""",
    """CREATE UNIQUE INDEX ux_recovery_grant_active ON public.worker_recovery_task_grants (tenant_id, recovery_id, task_id) WHERE status='ACTIVE'""",
    """ALTER TABLE public.worker_recovery_task_grants ENABLE ROW LEVEL SECURITY""",
    """ALTER TABLE public.worker_recovery_task_grants FORCE ROW LEVEL SECURITY""",
    """REVOKE ALL ON TABLE public.worker_recovery_task_grants FROM PUBLIC""",
    """CREATE TABLE public.worker_evidence_verifier_task_grants (
	verifier_id UUID NOT NULL,
	ledger_id UUID NOT NULL,
	generation BIGINT NOT NULL,
	provider TEXT NOT NULL,
	provider_account_ref TEXT NOT NULL,
	purpose TEXT NOT NULL,
	tenant_id UUID NOT NULL,
	task_id UUID NOT NULL,
	grant_version BIGINT NOT NULL,
	status TEXT NOT NULL,
	issued_by UUID NOT NULL,
	issued_at TIMESTAMP WITH TIME ZONE NOT NULL,
	not_before TIMESTAMP WITH TIME ZONE NOT NULL,
	expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
	revoked_by UUID,
	revoked_at TIMESTAMP WITH TIME ZONE,
	CONSTRAINT pk_worker_evidence_verifier_task_grants PRIMARY KEY (tenant_id, verifier_id, task_id, grant_version),
	CONSTRAINT fk_verifier_grant_principal FOREIGN KEY(tenant_id, verifier_id) REFERENCES public.worker_evidence_verifier_principals (tenant_id, verifier_id) ON DELETE RESTRICT,
	CONSTRAINT fk_verifier_grant_ledger_account FOREIGN KEY(tenant_id, task_id, ledger_id, provider, provider_account_ref) REFERENCES public.worker_side_effects (tenant_id, task_id, id, provider, provider_account_ref) ON DELETE RESTRICT,
	CONSTRAINT fk_verifier_grant_task FOREIGN KEY(tenant_id, task_id) REFERENCES public.agent_tasks (tenant_id, id) ON DELETE RESTRICT,
	CONSTRAINT fk_verifier_grant_attempt FOREIGN KEY(tenant_id, ledger_id, generation) REFERENCES public.worker_side_effect_attempts (tenant_id, ledger_id, generation) ON DELETE RESTRICT,
	CONSTRAINT fk_verifier_grant_trust_account FOREIGN KEY(tenant_id, provider, provider_account_ref) REFERENCES public.worker_provider_trust_accounts (tenant_id, provider, provider_account_ref) ON DELETE RESTRICT,
	CONSTRAINT ck_worker_evidence_verifier_task_grants_lifecycle CHECK (grant_version > 0 AND status IN ('ACTIVE','REVOKED','SUPERSEDED') AND issued_at <= not_before AND not_before < expires_at AND ((status='REVOKED' AND revoked_at IS NOT NULL AND revoked_by IS NOT NULL AND revoked_at >= issued_at) OR (status<>'REVOKED' AND revoked_at IS NULL AND revoked_by IS NULL))),
	CONSTRAINT ck_worker_evidence_verifier_task_grants_purpose CHECK (purpose IN ('VERIFY_SIGNED_PROVIDER_FACT','VERIFY_AUTHENTICATED_PROVIDER_QUERY'))
)""",
    """CREATE UNIQUE INDEX ux_verifier_grant_active ON public.worker_evidence_verifier_task_grants (tenant_id, verifier_id, task_id) WHERE status='ACTIVE'""",
    """ALTER TABLE public.worker_evidence_verifier_task_grants ENABLE ROW LEVEL SECURITY""",
    """ALTER TABLE public.worker_evidence_verifier_task_grants FORCE ROW LEVEL SECURITY""",
    """REVOKE ALL ON TABLE public.worker_evidence_verifier_task_grants FROM PUBLIC""",
)


def upgrade() -> None:
    """创建授权对象，再安装最小权限接口。"""
    for statement in (*_DDL, *_ACCESS):
        op.execute(statement)


def downgrade() -> None:
    """保留历史授权，按前向修复策略处理。"""
    raise RuntimeError("Restricted-write foundation is forward-only")


_TENANT = "tenant_id::text = pg_catalog.current_setting('app.tenant_id', true)"
_ACCESS = (
    "GRANT SELECT, UPDATE (status) ON public.worker_recovery_principals "
    "TO recovery_auth_function_owner",
    "GRANT SELECT, UPDATE (can_issue) ON public.worker_recovery_authorization_scopes "
    "TO recovery_auth_function_owner",
    "GRANT SELECT (tenant_id,id), UPDATE (status) ON public.agent_tasks "
    "TO recovery_auth_function_owner",
    "GRANT SELECT, INSERT, UPDATE (status,revoked_at,revoked_by) "
    "ON public.worker_recovery_task_grants TO recovery_auth_function_owner",
    *(
        f"CREATE POLICY recovery_foundation_read ON public.{table} FOR SELECT "
        f"TO recovery_auth_function_owner USING ({_TENANT})"
        for table in (
            "agent_tasks",
            "worker_recovery_principals",
            "worker_recovery_authorization_scopes",
            "worker_recovery_task_grants",
        )
    ),
    *(
        f"CREATE POLICY recovery_foundation_lock ON public.{table} FOR UPDATE "
        f"TO recovery_auth_function_owner USING ({_TENANT}) WITH CHECK (false)"
        for table in (
            "agent_tasks",
            "worker_recovery_principals",
            "worker_recovery_authorization_scopes",
        )
    ),
    f"CREATE POLICY recovery_foundation_write ON public.worker_recovery_task_grants "
    f"FOR ALL TO recovery_auth_function_owner USING ({_TENANT}) WITH CHECK ({_TENANT})",
    "SET LOCAL ROLE recovery_auth_function_owner",
    """
    CREATE FUNCTION recovery_api.manage_grant(
        p_tenant uuid, p_recovery uuid, p_task uuid, p_expected bigint, p_revoke boolean,
        p_authorization uuid, p_purposes text[], p_expires timestamptz
    ) RETURNS bigint
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
    SET lock_timeout = '2s'
    AS $fn$
    DECLARE
        v_principal public.worker_recovery_principals%ROWTYPE;
        v_scope public.worker_recovery_authorization_scopes%ROWTYPE;
        v_previous public.worker_recovery_task_grants%ROWTYPE;
        v_now timestamptz;
        v_version bigint;
    BEGIN
        IF p_tenant::text IS DISTINCT FROM pg_catalog.current_setting('app.tenant_id', true)
           OR p_revoke IS NULL OR p_expected IS NULL OR NOT EXISTS (
              SELECT 1 FROM public.worker_recovery_authorization_scopes AS s
              WHERE s.login_name = session_user AND s.tenant_id = p_tenant
                AND s.task_id = p_task AND s.expires_at > pg_catalog.clock_timestamp()
                AND CASE WHEN p_revoke THEN s.can_revoke ELSE s.can_issue END
           ) THEN
            RAISE insufficient_privilege USING MESSAGE = 'Recovery grant scope denied';
        END IF;

        -- 先锁 Principal，再锁管理主体的 Task scope、Task 和 Grant。
        SELECT * INTO v_principal FROM public.worker_recovery_principals
          WHERE tenant_id = p_tenant AND recovery_id = p_recovery FOR NO KEY UPDATE;
        IF NOT FOUND THEN
            RAISE insufficient_privilege USING MESSAGE = 'Recovery principal denied';
        END IF;
        SELECT * INTO v_scope FROM public.worker_recovery_authorization_scopes
          WHERE login_name = session_user AND tenant_id = p_tenant AND task_id = p_task
          FOR SHARE;
        IF NOT FOUND OR NOT (CASE WHEN p_revoke THEN v_scope.can_revoke
                                 ELSE v_scope.can_issue END) THEN
            RAISE insufficient_privilege USING MESSAGE = 'Recovery grant scope denied';
        END IF;
        PERFORM id FROM public.agent_tasks
          WHERE tenant_id = p_tenant AND id = p_task FOR KEY SHARE;
        IF NOT FOUND THEN
            RAISE insufficient_privilege USING MESSAGE = 'Recovery Task denied';
        END IF;
        SELECT * INTO v_previous FROM public.worker_recovery_task_grants
          WHERE tenant_id = p_tenant AND recovery_id = p_recovery AND task_id = p_task
          ORDER BY grant_version DESC LIMIT 1 FOR NO KEY UPDATE;

        v_now := pg_catalog.clock_timestamp();
        IF v_scope.expires_at <= v_now OR (NOT p_revoke AND (
           v_principal.status <> 'ACTIVE' OR v_principal.expires_at <= v_now)) THEN
            RAISE insufficient_privilege USING MESSAGE = 'Recovery authority expired or revoked';
        END IF;
        v_version := coalesce(v_previous.grant_version, 0);
        IF v_version <> p_expected THEN
            RAISE SQLSTATE '40001' USING MESSAGE = 'Recovery grant version conflict';
        END IF;
        IF p_revoke THEN
            IF v_previous.status IS DISTINCT FROM 'ACTIVE' THEN
                RAISE SQLSTATE '55000' USING MESSAGE = 'Recovery grant is not active';
            END IF;
            UPDATE public.worker_recovery_task_grants
              SET status = 'REVOKED', revoked_at = v_now, revoked_by = v_scope.actor_id
              WHERE tenant_id = p_tenant AND recovery_id = p_recovery AND task_id = p_task
                AND grant_version = v_version;
            RETURN v_version;
        END IF;
        IF v_version > 0 THEN
            IF v_previous.status <> 'ACTIVE' OR v_previous.expires_at > v_now THEN
                RAISE SQLSTATE '55000' USING MESSAGE = 'Recovery grant cannot be renewed';
            END IF;
            UPDATE public.worker_recovery_task_grants SET status = 'SUPERSEDED'
              WHERE tenant_id = p_tenant AND recovery_id = p_recovery AND task_id = p_task
                AND grant_version = v_version;
        END IF;
        IF p_expires IS NULL OR p_expires > v_principal.expires_at
            OR p_expires > v_scope.expires_at OR p_expires <= v_now THEN
            RAISE SQLSTATE '22023' USING MESSAGE = 'Recovery grant expiration outside authority';
        END IF;
        INSERT INTO public.worker_recovery_task_grants (
            tenant_id,recovery_id,task_id,grant_version,status,authorization_id,purposes,
            issued_by,issued_at,not_before,expires_at
        ) VALUES (
            p_tenant,p_recovery,p_task,v_version+1,'ACTIVE',p_authorization,p_purposes,
            v_scope.actor_id,v_now,v_now,p_expires
        );
        RETURN v_version+1;
    END;
    $fn$
    """,
    """
    CREATE FUNCTION recovery_api.read_grant(p_tenant uuid, p_task uuid, p_purpose text)
    RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
    SET lock_timeout = '2s'
    AS $fn$
    DECLARE
        v_principal public.worker_recovery_principals%ROWTYPE;
        v_grant public.worker_recovery_task_grants%ROWTYPE;
        v_now timestamptz;
    BEGIN
        IF p_tenant::text IS DISTINCT FROM pg_catalog.current_setting('app.tenant_id', true) THEN
            RETURN NULL;
        END IF;
        SELECT * INTO v_principal FROM public.worker_recovery_principals
          WHERE login_name = session_user AND tenant_id = p_tenant FOR SHARE;
        IF NOT FOUND OR v_principal.status <> 'ACTIVE' THEN
            RETURN NULL;
        END IF;
        PERFORM id FROM public.agent_tasks
          WHERE tenant_id = p_tenant AND id = p_task FOR KEY SHARE;
        IF NOT FOUND THEN
            RETURN NULL;
        END IF;
        SELECT * INTO v_grant FROM public.worker_recovery_task_grants
          WHERE tenant_id = p_tenant AND recovery_id = v_principal.recovery_id
            AND task_id = p_task AND status = 'ACTIVE' FOR SHARE;
        v_now := pg_catalog.clock_timestamp();
        IF NOT FOUND OR v_principal.expires_at <= v_now OR v_grant.not_before > v_now
           OR v_grant.expires_at <= v_now OR (p_purpose = ANY(v_grant.purposes)) IS DISTINCT FROM true
        THEN
            RETURN NULL;
        END IF;
        RETURN v_grant.grant_version;
    END;
    $fn$
    """,
    "REVOKE ALL ON FUNCTION recovery_api.manage_grant"
    "(uuid,uuid,uuid,bigint,boolean,uuid,text[],timestamptz) FROM PUBLIC",
    "GRANT EXECUTE ON FUNCTION recovery_api.manage_grant"
    "(uuid,uuid,uuid,bigint,boolean,uuid,text[],timestamptz) TO recovery_grant_admin",
    "REVOKE ALL ON FUNCTION recovery_api.read_grant(uuid,uuid,text) FROM PUBLIC",
    "GRANT EXECUTE ON FUNCTION recovery_api.read_grant(uuid,uuid,text) TO worker_recovery",
    "RESET ROLE",
)

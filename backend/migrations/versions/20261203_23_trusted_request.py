# ruff: noqa: E501
"""只增加可信快照和离线编译底座。"""

from alembic import op

revision = "20261203_23"
down_revision = "20261203_22"
branch_labels = None
depends_on = None

_OWNER = "trusted_request_owner"
_TENANT = "tenant_id::text=pg_catalog.current_setting('app.tenant_id',true)"
_METADATA = (
    """CREATE TABLE public.worker_request_producer_scopes (
      tenant_id uuid NOT NULL, login_name name NOT NULL, task_id uuid NOT NULL,
      capability text NOT NULL CHECK (capability IN ('SNAPSHOT','COMPILE')),
      producer_id uuid NOT NULL, expires_at timestamptz NOT NULL, revoked_at timestamptz,
      PRIMARY KEY (tenant_id,login_name,task_id,capability),
      FOREIGN KEY (tenant_id,task_id) REFERENCES public.agent_tasks(tenant_id,id) ON DELETE RESTRICT
    )""",
    """CREATE TABLE public.worker_connector_bindings (
      tenant_id uuid NOT NULL, connector_id text NOT NULL, connector_version text NOT NULL,
      provider text NOT NULL, provider_account_ref text NOT NULL, operation_type text NOT NULL,
      build_digest bytea NOT NULL CHECK (octet_length(build_digest)=32), revoked_at timestamptz,
      PRIMARY KEY (tenant_id,connector_id,connector_version,provider,provider_account_ref,operation_type),
      FOREIGN KEY (tenant_id,provider,provider_account_ref)
        REFERENCES public.worker_provider_trust_accounts(tenant_id,provider,provider_account_ref)
        ON DELETE RESTRICT
    )""",
    """CREATE TABLE public.business_execution_snapshots (
      tenant_id uuid NOT NULL, snapshot_id uuid NOT NULL, task_id uuid NOT NULL,
      ledger_id uuid NOT NULL, operation_id uuid NOT NULL, registry_id uuid NOT NULL,
      producer_id uuid NOT NULL, snapshot_version integer NOT NULL CHECK (snapshot_version>0),
      parameter_contract_version text NOT NULL, normalization_version smallint NOT NULL CHECK (normalization_version=1),
      fingerprint_version smallint NOT NULL CHECK (fingerprint_version>0),
      fingerprint_key_version smallint NOT NULL CHECK (fingerprint_key_version>0),
      object_version_ref text NOT NULL, object_sha256 bytea NOT NULL,
      business_fingerprint bytea NOT NULL CHECK (octet_length(business_fingerprint)=32),
      operation_type text NOT NULL, operation_scope text NOT NULL,
      captured_at timestamptz NOT NULL DEFAULT clock_timestamp(),
      PRIMARY KEY (tenant_id,snapshot_id),
      UNIQUE (tenant_id,task_id,ledger_id,snapshot_id),
      UNIQUE (tenant_id,operation_id,snapshot_version),
      CHECK (octet_length(object_sha256)=32 AND object_version_ref='sha256:'||encode(object_sha256,'hex')),
      FOREIGN KEY (tenant_id,task_id,ledger_id)
        REFERENCES public.worker_side_effects(tenant_id,task_id,id) ON DELETE RESTRICT,
      FOREIGN KEY (tenant_id,task_id,operation_id,registry_id)
        REFERENCES public.worker_operation_intents(tenant_id,task_id,operation_id,registry_id) ON DELETE RESTRICT,
      FOREIGN KEY (tenant_id,task_id,registry_id)
        REFERENCES public.worker_idempotency_keys(tenant_id,owner_task_id,id) ON DELETE RESTRICT
    )""",
    """CREATE TABLE public.compiled_provider_requests (
      tenant_id uuid NOT NULL, artifact_id uuid NOT NULL, task_id uuid NOT NULL,
      ledger_id uuid NOT NULL, snapshot_id uuid NOT NULL, compiler_id uuid NOT NULL,
      connector_id text NOT NULL, connector_version text NOT NULL, provider text NOT NULL,
      provider_account_ref text NOT NULL, operation_type text NOT NULL,
      canonical_version smallint NOT NULL CHECK (canonical_version=1),
      artifact_version_ref text NOT NULL, build_digest bytea NOT NULL CHECK (octet_length(build_digest)=32),
      request_digest bytea NOT NULL, envelope_digest bytea NOT NULL CHECK (octet_length(envelope_digest)=32),
      compiled_at timestamptz NOT NULL DEFAULT clock_timestamp(),
      PRIMARY KEY (tenant_id,artifact_id),
      UNIQUE (tenant_id,task_id,ledger_id,snapshot_id,artifact_id),
      UNIQUE (tenant_id,snapshot_id,connector_id,connector_version,provider,provider_account_ref,operation_type,canonical_version),
      CHECK (octet_length(request_digest)=32 AND artifact_version_ref='sha256:'||encode(request_digest,'hex')),
      FOREIGN KEY (tenant_id,task_id,ledger_id,snapshot_id)
        REFERENCES public.business_execution_snapshots(tenant_id,task_id,ledger_id,snapshot_id) ON DELETE RESTRICT,
      FOREIGN KEY (tenant_id,connector_id,connector_version,provider,provider_account_ref,operation_type)
        REFERENCES public.worker_connector_bindings(tenant_id,connector_id,connector_version,provider,provider_account_ref,operation_type) ON DELETE RESTRICT
    )""",
)

_AUTH = """
 IF p_tenant::text IS DISTINCT FROM current_setting('app.tenant_id',true) THEN
   RAISE insufficient_privilege;
 END IF;
 SELECT * INTO a FROM public.worker_request_producer_scopes
 WHERE tenant_id=p_tenant AND task_id=p_task AND login_name=session_user AND capability='{capability}'
 FOR SHARE;
 IF NOT FOUND OR a.revoked_at IS NOT NULL OR a.expires_at<=clock_timestamp() THEN
   RAISE insufficient_privilege;
 END IF;
"""

_PARENTS = """
 SELECT * INTO l FROM public.worker_side_effects
 WHERE tenant_id=p_tenant AND task_id=p_task AND id=p_ledger;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 PERFORM 1 FROM public.agent_tasks WHERE tenant_id=p_tenant AND id=p_task FOR KEY SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT * INTO i FROM public.worker_operation_intents WHERE tenant_id=p_tenant AND task_id=p_task
   AND operation_id=l.operation_id AND registry_id=l.idempotency_key_id AND origin_event_id=l.event_id FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT * INTO r FROM public.worker_idempotency_keys WHERE tenant_id=p_tenant AND owner_task_id=p_task
   AND owner_event_id=l.event_id AND id=l.idempotency_key_id FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT * INTO l FROM public.worker_side_effects WHERE tenant_id=p_tenant AND task_id=p_task
   AND id=p_ledger AND operation_id=i.operation_id AND idempotency_key_id=r.id FOR NO KEY UPDATE;
 IF NOT FOUND OR a.expires_at<=clock_timestamp() OR r.retired_at IS NOT NULL
   OR r.expires_at<=clock_timestamp() THEN RAISE insufficient_privilege; END IF;
"""

_LOCALS = """
 a public.worker_request_producer_scopes%ROWTYPE;
 i public.worker_operation_intents%ROWTYPE;
 r public.worker_idempotency_keys%ROWTYPE;
 l public.worker_side_effects%ROWTYPE;
"""

_SNAPSHOT = f"""
CREATE FUNCTION trusted_request_api.register_snapshot(
 p_tenant uuid,p_task uuid,p_ledger uuid,p_snapshot uuid,p_version integer,
 p_ref text,p_hash bytea,p_intent_mac bytea,p_registry_mac bytea,
 p_contract text,p_ialg smallint,p_ikey smallint,p_ralg smallint,p_rkey smallint
) RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp SET lock_timeout='2s'
AS $body$
DECLARE {_LOCALS}
 s public.business_execution_snapshots%ROWTYPE;
BEGIN
 {_AUTH.format(capability="SNAPSHOT")}
 {_PARENTS}
 -- HMAC 在独立可信生产者内从原始对象重算，此处对齐两条已持久化事实。
 IF p_intent_mac IS DISTINCT FROM i.request_fingerprint OR p_registry_mac IS DISTINCT FROM r.request_fingerprint
   OR ROW(p_contract,p_version,p_ialg,p_ikey,p_ralg,p_rkey) IS DISTINCT FROM
      ROW(i.parameter_contract_version,i.parameter_snapshot_version,i.fingerprint_version,
          i.fingerprint_key_version,r.fingerprint_version,r.fingerprint_key_version)
   OR p_ref IS DISTINCT FROM i.parameter_snapshot_ref OR i.operation_type<>r.operation_type
   OR i.operation_scope<>r.operation_scope
 THEN RAISE insufficient_privilege USING MESSAGE='Original snapshot binding mismatch'; END IF;
 INSERT INTO public.business_execution_snapshots
   (tenant_id,snapshot_id,task_id,ledger_id,operation_id,registry_id,producer_id,snapshot_version,
    parameter_contract_version,normalization_version,fingerprint_version,fingerprint_key_version,
    object_version_ref,object_sha256,business_fingerprint,operation_type,operation_scope)
 VALUES (p_tenant,p_snapshot,p_task,p_ledger,i.operation_id,r.id,a.producer_id,p_version,p_contract,
    1,p_ialg,p_ikey,p_ref,p_hash,p_intent_mac,i.operation_type,i.operation_scope)
 ON CONFLICT DO NOTHING;
 IF FOUND THEN RETURN p_snapshot; END IF;
 SELECT * INTO s FROM public.business_execution_snapshots WHERE tenant_id=p_tenant AND snapshot_id=p_snapshot;
 IF NOT FOUND OR ROW(s.task_id,s.ledger_id,s.operation_id,s.registry_id,s.producer_id,s.snapshot_version,s.object_sha256)
    IS DISTINCT FROM ROW(p_task,p_ledger,i.operation_id,r.id,a.producer_id,p_version,p_hash)
 THEN RAISE unique_violation USING MESSAGE='Snapshot identity conflict'; END IF;
 RETURN p_snapshot;
END
$body$
"""

_ARTIFACT = f"""
CREATE FUNCTION trusted_request_api.register_artifact(
 p_tenant uuid,p_task uuid,p_ledger uuid,p_snapshot uuid,p_artifact uuid,
 p_connector text,p_version text,p_provider text,p_account text,p_operation text,
 p_build bytea,p_request bytea,p_envelope bytea,p_source bytea
) RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp SET lock_timeout='2s'
AS $body$
DECLARE {_LOCALS}
 d public.worker_connector_bindings%ROWTYPE;
 s public.business_execution_snapshots%ROWTYPE;
 c public.compiled_provider_requests%ROWTYPE;
BEGIN
 {_AUTH.format(capability="COMPILE")}
 PERFORM 1 FROM public.worker_provider_trust_accounts
 WHERE tenant_id=p_tenant AND provider=p_provider AND provider_account_ref=p_account FOR KEY SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT * INTO d FROM public.worker_connector_bindings
 WHERE tenant_id=p_tenant AND connector_id=p_connector AND connector_version=p_version
   AND provider=p_provider AND provider_account_ref=p_account AND operation_type=p_operation FOR SHARE;
 IF NOT FOUND OR d.revoked_at IS NOT NULL OR d.build_digest IS DISTINCT FROM p_build
 THEN RAISE insufficient_privilege; END IF;
 {_PARENTS}
 SELECT * INTO s FROM public.business_execution_snapshots WHERE tenant_id=p_tenant AND task_id=p_task
   AND ledger_id=p_ledger AND snapshot_id=p_snapshot AND operation_id=i.operation_id
   AND registry_id=r.id FOR KEY SHARE;
 IF NOT FOUND OR a.expires_at<=clock_timestamp() OR l.provider<>p_provider
   OR l.provider_account_ref<>p_account OR l.connector_version<>p_version OR s.operation_type<>p_operation
   OR s.object_sha256 IS DISTINCT FROM p_source
 THEN RAISE insufficient_privilege; END IF;
 IF p_envelope IS DISTINCT FROM sha256(convert_to(array_to_json(ARRAY[
     'travel-artifact-envelope-v1',p_tenant::text,p_snapshot::text,
     encode(s.object_sha256,'hex'),p_connector,p_version,encode(d.build_digest,'hex'),
     p_provider,p_account,p_operation,encode(p_request,'hex')
   ])::text,'UTF8'))
 THEN RAISE insufficient_privilege USING MESSAGE='Artifact envelope mismatch'; END IF;
 INSERT INTO public.compiled_provider_requests
   (tenant_id,artifact_id,task_id,ledger_id,snapshot_id,compiler_id,connector_id,
    connector_version,provider,provider_account_ref,operation_type,canonical_version,
    artifact_version_ref,build_digest,request_digest,envelope_digest)
 VALUES (p_tenant,p_artifact,p_task,p_ledger,p_snapshot,a.producer_id,p_connector,p_version,p_provider,p_account,
    p_operation,1,'sha256:'||encode(p_request,'hex'),p_build,p_request,p_envelope)
 ON CONFLICT DO NOTHING;
 IF FOUND THEN RETURN p_artifact; END IF;
 SELECT * INTO c FROM public.compiled_provider_requests WHERE tenant_id=p_tenant AND artifact_id=p_artifact;
 IF NOT FOUND OR ROW(c.task_id,c.ledger_id,c.snapshot_id,c.compiler_id,c.connector_id,c.connector_version,
     c.provider,c.provider_account_ref,c.operation_type,c.build_digest,c.request_digest,c.envelope_digest)
   IS DISTINCT FROM ROW(p_task,p_ledger,p_snapshot,a.producer_id,p_connector,p_version,p_provider,p_account,
     p_operation,p_build,p_request,p_envelope)
 THEN RAISE unique_violation USING MESSAGE='Artifact identity conflict'; END IF;
 RETURN p_artifact;
END
$body$
"""


def upgrade() -> None:
    """按已批准顺序安装独立身份和默认拒绝权限。"""
    for ddl in _METADATA:
        op.execute(ddl)
    for table in (
        "worker_request_producer_scopes",
        "worker_connector_bindings",
        "business_execution_snapshots",
        "compiled_provider_requests",
    ):
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON public.{table} FROM PUBLIC")
    locks = {
        "worker_request_producer_scopes": "expires_at",
        "worker_provider_trust_accounts": "provider",
        "worker_connector_bindings": "revoked_at",
        "agent_tasks": "status",
        "worker_operation_intents": "registry_id",
        "worker_idempotency_keys": "retired_at",
        "worker_side_effects": "version",
        "business_execution_snapshots": "captured_at",
    }
    for table in (*locks, "compiled_provider_requests"):
        op.execute(f"GRANT SELECT ON public.{table} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY trusted_request_read ON public.{table} FOR SELECT TO {_OWNER} USING ({_TENANT})"
        )
        if table in locks:
            op.execute(f"GRANT UPDATE ({locks[table]}) ON public.{table} TO {_OWNER}")
            op.execute(
                f"CREATE POLICY trusted_request_lock ON public.{table} FOR UPDATE TO {_OWNER} USING ({_TENANT}) WITH CHECK (false)"
            )
    for table in ("business_execution_snapshots", "compiled_provider_requests"):
        op.execute(f"GRANT INSERT ON public.{table} TO {_OWNER}")
        op.execute(
            f"CREATE POLICY trusted_request_insert ON public.{table} FOR INSERT TO {_OWNER} WITH CHECK ({_TENANT})"
        )
    op.execute(f"SET LOCAL ROLE {_OWNER}")
    for ddl, sig, role in (
        (
            _SNAPSHOT,
            "register_snapshot(uuid,uuid,uuid,uuid,integer,text,bytea,bytea,bytea,text,smallint,smallint,smallint,smallint)",
            "trusted_snapshot_producer",
        ),
        (
            _ARTIFACT,
            "register_artifact(uuid,uuid,uuid,uuid,uuid,text,text,text,text,text,bytea,bytea,bytea,bytea)",
            "trusted_request_compiler",
        ),
    ):
        op.execute(ddl)
        op.execute(f"REVOKE ALL ON FUNCTION trusted_request_api.{sig} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION trusted_request_api.{sig} TO {role}")
    op.execute("RESET ROLE")


def downgrade() -> None:
    """历史对象绑定只允许向前维护。"""
    raise RuntimeError("Trusted request foundation is forward-only")

# ruff: noqa: E501
"""持久化受限预约命令，保留旧许可的原身份。"""

from alembic import op

revision = "20261203_21"
down_revision = "20261203_20"
branch_labels = None
depends_on = None

_SCOPE = """
CREATE TABLE public.worker_permit_issuer_scopes (
 tenant_id uuid NOT NULL,
 login_name name NOT NULL,
 task_id uuid NOT NULL,
 gateway_id uuid NOT NULL,
 actor_id uuid NOT NULL,
 expires_at timestamptz NOT NULL,
 CONSTRAINT pk_worker_permit_issuer_scopes PRIMARY KEY (tenant_id,login_name,task_id,gateway_id),
 CONSTRAINT fk_permit_scope_task FOREIGN KEY (tenant_id,task_id)
   REFERENCES public.agent_tasks(tenant_id,id) ON DELETE RESTRICT,
 CONSTRAINT fk_permit_scope_gateway FOREIGN KEY (tenant_id,gateway_id)
   REFERENCES public.worker_gateway_principals(tenant_id,gateway_id) ON DELETE RESTRICT
)
"""
_COMMAND = """
CREATE TABLE public.worker_permit_commands (
 tenant_id uuid NOT NULL,
 permit_id uuid NOT NULL DEFAULT pg_catalog.gen_random_uuid(),
 task_id uuid NOT NULL,
 ledger_id uuid NOT NULL,
 expected_version bigint NOT NULL,
 issued_by uuid NOT NULL,
 issued_at timestamptz NOT NULL,
 expires_at timestamptz NOT NULL,
 request_digest bytea NOT NULL,
 status text NOT NULL DEFAULT 'ISSUED',
 applied_generation bigint,
 applied_sequence bigint,
 resolved_at timestamptz,
 CONSTRAINT pk_worker_permit_commands PRIMARY KEY (tenant_id,permit_id),
 CONSTRAINT uq_permit_command_identity UNIQUE (tenant_id,task_id,ledger_id,permit_id),
 CONSTRAINT uq_permit_command_version UNIQUE (tenant_id,ledger_id,expected_version),
 CONSTRAINT fk_permit_command_ledger FOREIGN KEY (tenant_id,task_id,ledger_id)
   REFERENCES public.worker_side_effects(tenant_id,task_id,id) ON DELETE RESTRICT,
 CONSTRAINT ck_worker_permit_commands_envelope CHECK (
   expected_version>=1 AND expires_at>issued_at AND octet_length(request_digest)=32),
 CONSTRAINT ck_worker_permit_commands_lifecycle CHECK (
   (status='ISSUED' AND applied_generation IS NULL AND applied_sequence IS NULL
     AND resolved_at IS NULL)
   OR (status='SUPERSEDED' AND applied_generation IS NULL AND applied_sequence IS NULL
     AND resolved_at IS NOT NULL AND resolved_at>=issued_at)
   OR (status='APPLIED' AND applied_generation IS NOT NULL AND applied_generation>=1
     AND applied_sequence IS NOT NULL AND applied_sequence>=1
     AND resolved_at IS NOT NULL AND resolved_at>=issued_at))
)
"""
_PREFLIGHT = """
DO $audit$
DECLARE v_issues jsonb;
BEGIN
 SELECT jsonb_agg(to_jsonb(q)) INTO v_issues FROM (
 SELECT a.tenant_id,a.ledger_id,a.generation,issues.code
 FROM public.worker_side_effect_attempts a
 LEFT JOIN public.worker_side_effects l ON (l.tenant_id,l.id)=(a.tenant_id,a.ledger_id)
 LEFT JOIN public.agent_tasks t ON (t.tenant_id,t.id)=(l.tenant_id,l.task_id)
 LEFT JOIN public.worker_gateway_leases gl
   ON (gl.tenant_id,gl.ledger_id)=(a.tenant_id,a.ledger_id)
 LEFT JOIN public.worker_gateway_principals gp
   ON (gp.tenant_id,gp.gateway_id)=(a.tenant_id,a.gateway_id)
 LEFT JOIN public.worker_gateway_principals current_gp
   ON (current_gp.tenant_id,current_gp.gateway_id)=(gl.tenant_id,gl.gateway_id)
 CROSS JOIN LATERAL (VALUES
   ('MISSING_HISTORY', l.id IS NULL OR t.id IS NULL OR gl.ledger_id IS NULL
      OR gp.gateway_id IS NULL OR current_gp.gateway_id IS NULL),
   ('HISTORY_FENCE_OR_GENERATION',a.generation>l.current_generation OR a.gateway_fence>gl.gateway_fence),
   ('ACTIVE_GATEWAY_IDENTITY',a.permit_state IN ('RESERVED','AUTHORIZED')
       AND (a.gateway_id IS DISTINCT FROM gl.gateway_id OR a.gateway_fence IS DISTINCT FROM gl.gateway_fence)),
   ('ACTIVE_TASK_QUALIFICATION',a.permit_state IN ('RESERVED','AUTHORIZED')
       AND (t.status<>'RUNNING' OR t.cancel_requested OR t.deadline<=statement_timestamp()
       OR t.lease_until IS NULL OR t.lease_until<=statement_timestamp()
       OR a.task_fence IS DISTINCT FROM t.fence)),
   ('ACTIVE_GATEWAY_LEASE',a.permit_state IN ('RESERVED','AUTHORIZED')
       AND (gl.released_at IS NOT NULL OR gl.lease_until<=statement_timestamp()
       OR current_gp.status<>'ACTIVE' OR current_gp.revoked_at IS NOT NULL
       OR current_gp.expires_at<=statement_timestamp())),
   ('ACTIVE_GENERATION',a.permit_state IN ('RESERVED','AUTHORIZED')
       AND a.generation IS DISTINCT FROM l.current_generation)
 ) issues(code,invalid)
 WHERE issues.invalid
 ORDER BY a.tenant_id,a.ledger_id,a.generation,issues.code LIMIT 25
 ) q;
 IF v_issues IS NOT NULL THEN
   RAISE check_violation USING MESSAGE='Permit Command historical preflight failed',
     DETAIL=v_issues::text;
 END IF;
END
$audit$
"""

_HISTORY_TABLES = (
    "agent_tasks",
    "worker_side_effects",
    "worker_gateway_principals",
    "worker_gateway_leases",
    "worker_side_effect_attempts",
)
_HISTORY = (
    "ALTER TABLE public.worker_side_effect_attempts ADD COLUMN task_id uuid, "
    "ADD COLUMN command_permit_id uuid, ADD COLUMN legacy_without_command boolean",
    """UPDATE public.worker_side_effect_attempts a SET task_id=l.task_id,legacy_without_command=true
       FROM public.worker_side_effects l WHERE (l.tenant_id,l.id)=(a.tenant_id,a.ledger_id)""",
    """ALTER TABLE public.worker_side_effect_attempts
       ALTER COLUMN task_id SET NOT NULL, ALTER COLUMN legacy_without_command SET NOT NULL,
       ALTER COLUMN legacy_without_command SET DEFAULT false,
       ADD CONSTRAINT uq_attempt_full_permit UNIQUE (tenant_id,ledger_id,generation,permit_id),
       ADD CONSTRAINT fk_attempt_ledger_task FOREIGN KEY (tenant_id,task_id,ledger_id)
         REFERENCES public.worker_side_effects(tenant_id,task_id,id) ON DELETE RESTRICT,
       ADD CONSTRAINT fk_attempt_permit_command
         FOREIGN KEY (tenant_id,task_id,ledger_id,command_permit_id)
         REFERENCES public.worker_permit_commands(tenant_id,task_id,ledger_id,permit_id)
         MATCH SIMPLE ON DELETE RESTRICT,
       ADD CONSTRAINT ck_worker_side_effect_attempts_command_binding CHECK (
         (legacy_without_command AND command_permit_id IS NULL)
         OR (NOT legacy_without_command AND command_permit_id IS NOT NULL
           AND command_permit_id=permit_id))""",
    """ALTER TABLE public.worker_side_effect_events ADD CONSTRAINT uq_side_effect_event_generation
       UNIQUE (tenant_id,ledger_id,sequence,generation)""",
    """CREATE FUNCTION permit_api.guard_attempt_history() RETURNS trigger
       LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $guard$
       BEGIN
         IF TG_OP='INSERT' THEN
           IF NEW.legacy_without_command THEN RAISE check_violation USING MESSAGE='Legacy flag is migration-only'; END IF;
         ELSIF ROW(NEW.tenant_id,NEW.task_id,NEW.ledger_id,NEW.generation,NEW.permit_id,
                    NEW.command_permit_id,NEW.legacy_without_command)
           IS DISTINCT FROM ROW(OLD.tenant_id,OLD.task_id,OLD.ledger_id,OLD.generation,
                                OLD.permit_id,OLD.command_permit_id,OLD.legacy_without_command) THEN
           RAISE check_violation USING MESSAGE='Attempt command identity is immutable';
         END IF;
         RETURN NEW;
       END
       $guard$""",
    """CREATE TRIGGER guard_attempt_history BEFORE INSERT OR UPDATE
       ON public.worker_side_effect_attempts FOR EACH ROW
       EXECUTE FUNCTION permit_api.guard_attempt_history()""",
)

# Migration 20 仍保持原样。要求旧定义精确命中，未知环境拒绝自动修补。
_AUTH01 = """
DO $patch$
DECLARE sig text; definition text;
anchor text := 'v_now := pg_catalog.clock_timestamp();';
BEGIN
 FOREACH sig IN ARRAY ARRAY[
   'authorization_api.manage_recovery_principal(uuid,uuid,name,bigint,timestamptz,boolean)',
   'authorization_api.manage_verifier_principal(uuid,uuid,name,bigint,timestamptz,boolean)'
 ] LOOP
   SELECT pg_catalog.pg_get_functiondef(sig::regprocedure) INTO definition;
   IF (length(definition)-length(replace(definition,anchor,'')))<>length(anchor)
     THEN RAISE EXCEPTION 'Unexpected principal implementation for %',sig; END IF;
   EXECUTE replace(definition,anchor,anchor ||
     ' IF v_scope_end <= v_now THEN RAISE insufficient_privilege; END IF;');
 END LOOP;
END
$patch$
"""

_ISSUE = """
CREATE FUNCTION permit_api.issue(
 p_tenant uuid,p_task uuid,p_ledger uuid,p_intent uuid,p_registry uuid,p_gateway uuid,
 p_task_version bigint,p_expected bigint,p_expires timestamptz,p_digest bytea
) RETURNS SETOF public.worker_permit_commands
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp SET lock_timeout='2s'
AS $issue$
DECLARE
 v_actor uuid; v_scope_end timestamptz; v_gateway_end timestamptz; v_now timestamptz;
 v_task_status text; v_task_version bigint; v_task_deadline timestamptz; v_cancel boolean;
 v_ledger_status text; v_ledger_version bigint;
 v_existing public.worker_permit_commands%ROWTYPE;
BEGIN
 IF p_tenant::text IS DISTINCT FROM current_setting('app.tenant_id',true)
   OR NOT EXISTS (SELECT 1 FROM public.worker_permit_issuer_scopes
      WHERE tenant_id=p_tenant AND login_name=session_user AND task_id=p_task AND gateway_id=p_gateway
        AND expires_at>clock_timestamp())
   THEN RAISE insufficient_privilege; END IF;
 IF p_digest IS NULL OR p_task_version IS NULL OR p_expected IS NULL OR p_expires IS NULL
   OR NOT isfinite(p_expires)
   OR p_digest IS DISTINCT FROM sha256(convert_to(
     format('permit:v1|%s|%s|%s|%s|%s|%s|%s|%s|%s',p_tenant,p_task,p_ledger,p_intent,
           p_registry,p_gateway,p_task_version,p_expected,
           floor(extract(epoch FROM p_expires)*1000000)::numeric(30,0)), 'UTF8'))
   THEN RAISE invalid_parameter_value USING MESSAGE='Invalid Permit Command request digest';
 END IF;
 -- Principal 排序为 Gateway → Harness 签发作用域；业务父行按 06、08、09、10。
 SELECT expires_at INTO v_gateway_end FROM public.worker_gateway_principals
   WHERE tenant_id=p_tenant AND gateway_id=p_gateway AND status='ACTIVE' FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT actor_id,expires_at INTO v_actor,v_scope_end FROM public.worker_permit_issuer_scopes
   WHERE tenant_id=p_tenant AND login_name=session_user AND task_id=p_task AND gateway_id=p_gateway
   FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT status,version,deadline,cancel_requested
   INTO v_task_status,v_task_version,v_task_deadline,v_cancel FROM public.agent_tasks
   WHERE tenant_id=p_tenant AND id=p_task FOR NO KEY UPDATE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 PERFORM 1 FROM public.worker_operation_intents WHERE tenant_id=p_tenant AND task_id=p_task
   AND operation_id=p_intent AND registry_id=p_registry FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 PERFORM 1 FROM public.worker_idempotency_keys WHERE tenant_id=p_tenant AND id=p_registry
   AND owner_task_id=p_task FOR SHARE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 SELECT effect_status,version INTO v_ledger_status,v_ledger_version
   FROM public.worker_side_effects WHERE tenant_id=p_tenant AND task_id=p_task AND id=p_ledger
     AND operation_id=p_intent AND idempotency_key_id=p_registry FOR NO KEY UPDATE;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 v_now := clock_timestamp();
 IF v_scope_end<=v_now OR v_gateway_end<=v_now THEN RAISE insufficient_privilege; END IF;
 SELECT * INTO v_existing FROM public.worker_permit_commands
   WHERE tenant_id=p_tenant AND ledger_id=p_ledger AND expected_version=p_expected;
 IF FOUND THEN
   IF v_existing.issued_by IS DISTINCT FROM v_actor OR v_existing.request_digest IS DISTINCT FROM p_digest THEN
     RAISE unique_violation USING MESSAGE='Permit Command idempotency conflict';
   END IF;
   RETURN NEXT v_existing;
   RETURN;
 END IF;
 IF v_task_version<>p_task_version OR v_ledger_version<>p_expected THEN
   RAISE serialization_failure USING MESSAGE='Permit Command version conflict';
 END IF;
 IF v_task_status<>'RUNNING' OR v_cancel OR v_task_deadline<=v_now
   OR v_ledger_status<>'PENDING'
   OR p_expires<=v_now OR p_expires>least(v_task_deadline,v_scope_end,v_gateway_end)
   OR EXISTS (SELECT 1 FROM public.worker_side_effect_attempts WHERE tenant_id=p_tenant
     AND ledger_id=p_ledger AND permit_state IN ('RESERVED','AUTHORIZED'))
   OR NOT EXISTS (SELECT 1 FROM public.worker_idempotency_keys WHERE tenant_id=p_tenant
     AND id=p_registry AND retired_at IS NULL AND expires_at>v_now)
   THEN RAISE object_not_in_prerequisite_state USING MESSAGE='Permit Command is not eligible';
 END IF;
 RETURN QUERY INSERT INTO public.worker_permit_commands
   (tenant_id,task_id,ledger_id,expected_version,issued_by,issued_at,expires_at,request_digest)
   VALUES (p_tenant,p_task,p_ledger,p_expected,v_actor,v_now,p_expires,p_digest) RETURNING *;
END
$issue$
"""
_READ = """
CREATE FUNCTION permit_api.read(p_tenant uuid,p_task uuid,p_ledger uuid,p_expected bigint)
 RETURNS SETOF public.worker_permit_commands
 LANGUAGE SQL SECURITY DEFINER SET search_path=pg_catalog,pg_temp
 AS $read$
 SELECT c.* FROM public.worker_permit_commands c
 WHERE c.tenant_id=p_tenant AND c.task_id=p_task AND c.ledger_id=p_ledger
   AND c.expected_version=p_expected
   AND p_tenant::text=current_setting('app.tenant_id',true)
   AND EXISTS (SELECT 1 FROM public.worker_permit_issuer_scopes s
       WHERE s.tenant_id=p_tenant AND s.task_id=p_task AND s.login_name=session_user
         AND s.actor_id=c.issued_by AND s.expires_at>clock_timestamp())
 $read$
"""
_COLUMNS = {
    "agent_tasks": ("tenant_id,id,status,version,deadline,cancel_requested", "status"),
    "worker_operation_intents": ("tenant_id,task_id,operation_id,registry_id", "registry_id"),
    "worker_idempotency_keys": ("tenant_id,id,owner_task_id,retired_at,expires_at", "retired_at"),
    "worker_side_effects": (
        "tenant_id,task_id,id,operation_id,idempotency_key_id,effect_status,version",
        "version",
    ),
    "worker_gateway_principals": ("tenant_id,gateway_id,expires_at,status", "status"),
    "worker_side_effect_attempts": ("tenant_id,ledger_id,permit_state", ""),
    "worker_permit_issuer_scopes": (
        "tenant_id,login_name,task_id,gateway_id,actor_id,expires_at",
        "expires_at",
    ),
    "worker_permit_commands": ("", ""),
}


def upgrade() -> None:
    """在冻结窗口预检和回填，FORCE RLS 始终保持启用。"""
    op.execute("SET LOCAL ROLE authorization_function_owner")
    op.execute(_AUTH01)
    op.execute("RESET ROLE")
    for table in _HISTORY_TABLES:
        op.execute(f"LOCK TABLE public.{table} IN SHARE ROW EXCLUSIVE MODE")
        op.execute(
            f"CREATE POLICY permit_migration ON public.{table} FOR SELECT "
            "TO app_migrator USING (true)"
        )
    op.execute(
        "CREATE POLICY permit_migration_update ON public.worker_side_effect_attempts "
        "FOR UPDATE TO app_migrator USING (true) WITH CHECK (true)"
    )
    op.execute(_PREFLIGHT)
    op.execute(_SCOPE)
    op.execute(_COMMAND)
    for table in ("worker_permit_issuer_scopes", "worker_permit_commands"):
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON public.{table} FROM PUBLIC")
    for statement in _HISTORY[:3]:
        op.execute(statement)
    op.execute(_HISTORY[3])
    op.execute("DROP POLICY permit_migration_update ON public.worker_side_effect_attempts")
    for table in _HISTORY_TABLES:
        op.execute(f"DROP POLICY permit_migration ON public.{table}")
    for table, (columns, update) in _COLUMNS.items():
        tenant = "tenant_id::text=pg_catalog.current_setting('app.tenant_id',true)"
        select = f"SELECT ({columns})" if columns else "SELECT"
        op.execute(f"GRANT {select} ON public.{table} TO permit_command_owner")
        op.execute(
            f"CREATE POLICY permit_read ON public.{table} FOR SELECT "
            f"TO permit_command_owner USING ({tenant})"
        )
        if update:
            op.execute(f"GRANT UPDATE ({update}) ON public.{table} TO permit_command_owner")
            op.execute(
                f"CREATE POLICY permit_lock ON public.{table} FOR UPDATE "
                f"TO permit_command_owner USING ({tenant}) WITH CHECK (false)"
            )
    op.execute(
        "GRANT INSERT (tenant_id,task_id,ledger_id,expected_version,issued_by,"
        "issued_at,expires_at,request_digest) ON public.worker_permit_commands TO permit_command_owner"
    )
    op.execute(
        "CREATE POLICY permit_insert ON public.worker_permit_commands FOR INSERT "
        "TO permit_command_owner WITH CHECK "
        "(tenant_id::text=pg_catalog.current_setting('app.tenant_id',true))"
    )
    op.execute("SET LOCAL ROLE permit_command_owner")
    for sql, signature in (
        (_ISSUE, "issue(uuid,uuid,uuid,uuid,uuid,uuid,bigint,bigint,timestamptz,bytea)"),
        (_READ, "read(uuid,uuid,uuid,bigint)"),
    ):
        op.execute(sql)
        op.execute(f"REVOKE ALL ON FUNCTION permit_api.{signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION permit_api.{signature} TO permit_command_issuer")
    op.execute(_HISTORY[4])
    op.execute("RESET ROLE")
    op.execute(_HISTORY[5])
    op.execute("SET LOCAL ROLE permit_command_owner")
    op.execute("REVOKE ALL ON FUNCTION permit_api.guard_attempt_history() FROM PUBLIC")
    op.execute("RESET ROLE")


def downgrade() -> None:
    """避免降级删除已签发的命令和迁移后的历史绑定。"""
    raise RuntimeError("Permit Command migration is forward-only")

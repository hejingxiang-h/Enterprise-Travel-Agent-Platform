"""记录观察领取代次，限制自动重试并以冻结待办承载人工复核。"""

# ruff: noqa: E501
from importlib import import_module

from alembic import op

revision = "20261203_39"
down_revision = "20261203_38"
branch_labels = None
depends_on = None

_BASE = import_module("migrations.versions.20261203_34_recovery_observation")
_OWNER = "recovery_observation_owner"
_TENANT = "tenant_id::text=pg_catalog.current_setting('app.tenant_id',true)"
_DEFER = f"""
CREATE FUNCTION recovery_observation_api.defer(
 p_tenant uuid,p_task uuid,p_ledger uuid,p_observation uuid,p_claim bigint,p_error text
) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp SET lock_timeout='2s' AS $body$
DECLARE owner_id uuid; frozen boolean;
BEGIN
 {_BASE._BOUNDARY}
 IF p_error IS NULL OR p_error NOT IN ('TRANSIENT_TIMEOUT','EVIDENCE_CONFLICT','MISSING_EVIDENCE','AUTHORIZATION_REJECTED')
 THEN RAISE insufficient_privilege; END IF;
 -- 只更新调度行及本代尝试历史，不回取 Task 等业务行锁。
 UPDATE public.worker_evidence_processing_todos todo
 SET retry_count=todo.retry_count+CASE WHEN p_error='TRANSIENT_TIMEOUT' THEN 1 ELSE 0 END,
     last_error_code=p_error,
     next_retry_at=clock_timestamp()+least(interval '5 minutes',
         interval '5 seconds'*power(2,least(todo.retry_count,6))),
     dead_letter_at=CASE WHEN p_error<>'TRANSIENT_TIMEOUT' OR todo.retry_count>=5
                       THEN clock_timestamp() ELSE NULL END,
     claim_owner=NULL, claim_until=NULL
 FROM public.worker_recovery_principals r, public.worker_recovery_task_grants g,
      public.worker_attempt_evidence_facts f
 WHERE (todo.tenant_id,todo.ledger_id,todo.observation_id,todo.purpose)=
       (p_tenant,p_ledger,p_observation,'OBSERVE')
   AND (r.tenant_id,r.login_name,r.status)=(p_tenant,session_user,'ACTIVE')
   AND (g.tenant_id,g.recovery_id,g.task_id,g.status)=(p_tenant,r.recovery_id,p_task,'ACTIVE')
   AND (f.tenant_id,f.task_id,f.ledger_id,f.observation_id)=(p_tenant,p_task,p_ledger,p_observation)
   AND 'RECONCILE'=ANY(g.purposes) AND g.not_before<=clock_timestamp() AND g.expires_at>clock_timestamp()
   AND r.expires_at>clock_timestamp() AND todo.completed_at IS NULL AND todo.dead_letter_at IS NULL
   AND todo.claim_owner=r.recovery_id AND todo.claim_generation=p_claim
   AND todo.claim_until>clock_timestamp()
 RETURNING r.recovery_id,todo.dead_letter_at IS NOT NULL INTO owner_id,frozen;
 IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
 UPDATE public.worker_evidence_recovery_attempts x
 SET result=CASE WHEN frozen THEN 'MANUAL_REVIEW' ELSE 'RETRY_SCHEDULED' END,
     finished_at=clock_timestamp(),error_code=p_error
 WHERE (x.tenant_id,x.ledger_id,x.observation_id,x.purpose,x.claim_generation,x.recovery_id)=
       (p_tenant,p_ledger,p_observation,'OBSERVE',p_claim,owner_id)
   AND x.result IS NULL;
 IF NOT FOUND THEN RAISE serialization_failure; END IF;
 RETURN frozen;
END
$body$
"""


def upgrade() -> None:
    """只记录新发出的领取。历史代次不回填为已执行的尝试。"""
    op.execute("""
      CREATE TABLE public.worker_evidence_recovery_attempts(
        tenant_id uuid NOT NULL,ledger_id uuid NOT NULL,observation_id uuid NOT NULL,
        purpose text NOT NULL,claim_generation bigint NOT NULL CHECK(claim_generation>0),
        recovery_id uuid NOT NULL,claimed_at timestamptz NOT NULL,claim_until timestamptz NOT NULL,
        result text CHECK(result IN ('ADOPTED','RETRY_SCHEDULED','MANUAL_REVIEW')),
        finished_at timestamptz,error_code text,
        PRIMARY KEY(tenant_id,ledger_id,observation_id,purpose,claim_generation),
        CHECK((result IS NULL)=(finished_at IS NULL)),
        FOREIGN KEY(tenant_id,ledger_id,observation_id,purpose) REFERENCES
          public.worker_evidence_processing_todos(tenant_id,ledger_id,observation_id,purpose)
          ON DELETE RESTRICT
      )
    """)
    table = "worker_evidence_recovery_attempts"
    op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
    op.execute(f"REVOKE ALL ON TABLE public.{table} FROM PUBLIC")
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE (result,finished_at,error_code) ON public.{table} TO {_OWNER}"
    )
    for command in ("SELECT", "INSERT", "UPDATE"):
        using = f" USING ({_TENANT})" if command != "INSERT" else ""
        check = f" WITH CHECK ({_TENANT})" if command != "SELECT" else ""
        op.execute(
            f"CREATE POLICY recovery_attempt_{command.lower()} ON public.{table} "
            f"FOR {command} TO {_OWNER}{using}{check}"
        )
    op.execute(
        f"GRANT UPDATE (retry_count,last_error_code,next_retry_at,dead_letter_at) "
        f"ON public.worker_evidence_processing_todos TO {_OWNER}"
    )
    op.execute(f"SET LOCAL ROLE {_OWNER}")
    claim = _BASE._CLAIM.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION")
    claim = claim.replace(
        " RETURN token;",
        """
 IF token IS NOT NULL THEN
   INSERT INTO public.worker_evidence_recovery_attempts
     (tenant_id,ledger_id,observation_id,purpose,claim_generation,recovery_id,claimed_at,claim_until)
   SELECT x.tenant_id,x.ledger_id,x.observation_id,x.purpose,token,x.claim_owner,
          x.claim_until-interval '30 seconds',x.claim_until
   FROM public.worker_evidence_processing_todos x
   WHERE (x.tenant_id,x.ledger_id,x.observation_id,x.purpose)=(p_tenant,p_ledger,p_observation,'OBSERVE');
 END IF;
 RETURN token;""",
    )
    op.execute(claim)
    adopt = _BASE._OBSERVE.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION").replace(
        " UPDATE public.worker_side_effects x SET version=x.version+1,updated_at=n",
        """
 UPDATE public.worker_evidence_recovery_attempts x SET result='ADOPTED',finished_at=n
 WHERE (x.tenant_id,x.ledger_id,x.observation_id,x.purpose,x.claim_generation,x.recovery_id)=
       (p_tenant,p_ledger,p_observation,'OBSERVE',p_claim,r.recovery_id)
   AND x.result IS NULL;
 UPDATE public.worker_side_effects x SET version=x.version+1,updated_at=n""",
    )
    op.execute(adopt)
    op.execute(_DEFER)
    name = "recovery_observation_api.defer(uuid,uuid,uuid,uuid,bigint,text)"
    op.execute(f"REVOKE ALL ON FUNCTION {name} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {name} TO worker_recovery")
    op.execute("RESET ROLE")


def downgrade() -> None:
    """保留领取、重试及转人工的历史。"""
    raise RuntimeError("Recovery attempt history is forward-only")

"""提供 Attempt 只读边界，保持表的 FORCE RLS 与写入授权不变。"""

from alembic import op

revision = "20261203_18"
down_revision = "20261203_17"
branch_labels = None
depends_on = None

_SCOPE = "tenant_id::text = pg_catalog.current_setting('app.tenant_id', true)"
_FIELDS = (
    "ledger_id",
    "generation",
    "permit_id",
    "gateway_id",
    "task_fence",
    "gateway_fence",
    "permit_state",
    "reserved_at",
    "lease_until",
    "dispatch_authorized_at",
    "closed_at",
    "close_reason",
)
_TABLE_COLUMNS = (
    ("worker_intent_task_grants", "tenant_id, task_id, login_name"),
    ("worker_side_effects", "tenant_id, task_id, id, current_generation, effect_status"),
    ("worker_side_effect_attempts", "tenant_id, " + ", ".join(_FIELDS)),
)
_FUNCTIONS = (
    (
        "read_attempt",
        "p_tenant uuid,p_task uuid,p_ledger uuid,p_permit uuid,p_generation bigint",
        "uuid,uuid,uuid,uuid,bigint",
        """AND ((p_permit IS NOT NULL AND p_generation IS NULL AND a.permit_id=p_permit)
             OR (p_permit IS NULL AND p_generation IS NOT NULL AND a.generation=p_generation))""",
        "LIMIT 1",
    ),
    (
        "list_attempts",
        "p_tenant uuid,p_task uuid,p_ledger uuid,p_before bigint,p_state text,p_limit integer",
        "uuid,uuid,uuid,bigint,text,integer",
        """AND (p_before IS NULL OR a.generation < p_before)
           AND (p_state IS NULL OR a.permit_state=p_state)""",
        "LIMIT greatest(1,least(coalesce(p_limit,100),100))",
    ),
    (
        "read_current_attempt",
        "p_tenant uuid,p_task uuid,p_ledger uuid",
        "uuid,uuid,uuid",
        """AND a.generation=l.current_generation
           AND a.lease_until > pg_catalog.statement_timestamp()
           AND ((a.permit_state='RESERVED' AND l.effect_status='PENDING')
             OR (a.permit_state='AUTHORIZED' AND l.effect_status='EXECUTING'))""",
        "LIMIT 1",
    ),
)


def upgrade() -> None:
    """只为专用函数所有者授予列级读取权限。"""
    for table, cols in _TABLE_COLUMNS:
        policy = _SCOPE
        if table == "worker_intent_task_grants":
            policy += " AND login_name = session_user"
        op.execute(f"GRANT SELECT ({cols}) ON public.{table} TO attempt_function_owner")
        op.execute(f"""
            CREATE POLICY attempt_api_read ON public.{table}
            FOR SELECT TO attempt_function_owner USING ({policy})
        """)
    op.execute("SET LOCAL ROLE attempt_function_owner")
    fields = ", ".join(f"'{field}', a.{field}" for field in _FIELDS)
    for name, params, signature, predicate, limit in _FUNCTIONS:
        op.execute(f"""
            CREATE FUNCTION attempt_api.{name}({params})
            RETURNS SETOF jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER
            SET search_path=pg_catalog,pg_temp AS $fn$
            BEGIN
                IF p_tenant::text IS DISTINCT FROM pg_catalog.current_setting('app.tenant_id',true)
                   OR NOT EXISTS (
                       SELECT 1 FROM public.worker_intent_task_grants g
                       WHERE g.login_name=session_user AND g.tenant_id=p_tenant AND g.task_id=p_task
                   )
                THEN
                    RAISE EXCEPTION USING ERRCODE='42501', MESSAGE='Attempt task scope denied';
                END IF;
                RETURN QUERY
                SELECT pg_catalog.jsonb_build_object({fields})
                FROM public.worker_side_effects l
                JOIN public.worker_side_effect_attempts a
                  ON a.tenant_id=l.tenant_id AND a.ledger_id=l.id
                WHERE l.tenant_id=p_tenant AND l.task_id=p_task AND l.id=p_ledger
                {predicate}
                ORDER BY a.generation DESC
                {limit};
            END
            $fn$
        """)
        op.execute(f"REVOKE ALL ON FUNCTION attempt_api.{name}({signature}) FROM PUBLIC")
        op.execute(
            f"GRANT EXECUTE ON FUNCTION attempt_api.{name}({signature}) TO worker_attempt_reader"
        )
    op.execute("RESET ROLE")


def downgrade() -> None:
    """撤销只读函数与其专属授权，保留已有记录和 FORCE RLS。"""
    op.execute("SET LOCAL ROLE attempt_function_owner")
    for name, _, signature, _, _ in _FUNCTIONS:
        op.execute(f"DROP FUNCTION attempt_api.{name}({signature})")
    op.execute("RESET ROLE")
    for table, cols in reversed(_TABLE_COLUMNS):
        op.execute(f"DROP POLICY attempt_api_read ON public.{table}")
        op.execute(f"REVOKE SELECT ({cols}) ON public.{table} FROM attempt_function_owner")

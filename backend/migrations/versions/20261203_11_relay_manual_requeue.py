"""受限人工重排、独立审批证据和追加预算。"""

from alembic import op

revision = "20261203_11"
down_revision = "20261203_10"
branch_labels = None
depends_on = None

_REQUEUE = "dispatch_api.requeue_failed(uuid, uuid, text, uuid, uuid)"
_GUARD = "relay_api.manual_requeue_allowed(uuid, uuid, uuid)"
_TABLES = (
    "relay_operator_bindings",
    "relay_requeue_approvals",
    "relay_requeue_receipt_checks",
    "relay_requeue_audit",
)


def upgrade() -> None:
    """保留旧预约与 Task，重排仅追加审计及调度意图。"""
    op.execute("""
        CREATE TABLE public.relay_operator_bindings (
            tenant_id uuid NOT NULL,
            actor_id uuid NOT NULL,
            login_role name NOT NULL,
            active boolean NOT NULL DEFAULT true,
            PRIMARY KEY (tenant_id, actor_id),
            FOREIGN KEY (tenant_id, actor_id) REFERENCES public.users(tenant_id, id)
        )
    """)
    op.execute("""
        CREATE TABLE public.relay_requeue_approvals (
            tenant_id uuid NOT NULL,
            id uuid NOT NULL,
            event_id uuid NOT NULL,
            actor_id uuid NOT NULL,
            request_id uuid NOT NULL,
            expires_at timestamptz NOT NULL,
            PRIMARY KEY (tenant_id, id),
            UNIQUE (tenant_id, event_id, id, actor_id, request_id),
            UNIQUE (tenant_id, actor_id, request_id),
            FOREIGN KEY (tenant_id, event_id) REFERENCES public.outbox_events(tenant_id,id),
            FOREIGN KEY (tenant_id, actor_id)
                REFERENCES public.relay_operator_bindings(tenant_id,actor_id)
        )
    """)
    op.execute("""
        CREATE TABLE public.relay_requeue_receipt_checks (
            tenant_id uuid NOT NULL,
            event_id uuid NOT NULL,
            receipt_status text NOT NULL CHECK (receipt_status IN (
                'ABSENT','RECEIVED','PROCESSING','COMPLETED','TERMINAL_REJECTED','UNAVAILABLE'
            )),
            checked_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            valid_until timestamptz NOT NULL,
            PRIMARY KEY (tenant_id,event_id),
            FOREIGN KEY (tenant_id,event_id) REFERENCES public.outbox_events(tenant_id,id),
            CHECK (valid_until > checked_at AND valid_until <= checked_at + interval '5 minutes')
        )
    """)
    op.execute("""
        CREATE TABLE public.relay_requeue_audit (
            tenant_id uuid NOT NULL,
            event_id uuid NOT NULL,
            approval_id uuid NOT NULL,
            actor_id uuid NOT NULL,
            request_id uuid NOT NULL,
            reason_code text NOT NULL CHECK (
                reason_code IN ('INFRASTRUCTURE_RECOVERED','RECONCILED','OPERATOR_REVIEW')
            ),
            budget_cycle integer NOT NULL CHECK (budget_cycle BETWEEN 1 AND 2),
            prior_error_code text,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (tenant_id, actor_id, request_id),
            UNIQUE (tenant_id, event_id, budget_cycle),
            UNIQUE (tenant_id, approval_id),
            FOREIGN KEY (tenant_id,event_id,approval_id,actor_id,request_id)
                REFERENCES public.relay_requeue_approvals(tenant_id,event_id,id,actor_id,request_id)
        )
    """)
    for table in _TABLES:
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON public.{table} FROM PUBLIC, dispatch_operator")
        op.execute(
            f"CREATE POLICY relay_requeue_read ON public.{table} "
            "FOR SELECT TO relay_function_owner USING (true)"
        )
        op.execute(f"GRANT SELECT ON public.{table} TO relay_function_owner")
    op.execute("""
        CREATE POLICY relay_audit_append ON public.relay_requeue_audit
        FOR INSERT TO relay_function_owner WITH CHECK (true)
    """)
    op.execute("GRANT INSERT ON public.relay_requeue_audit TO relay_function_owner")
    op.execute("""
        CREATE POLICY relay_requeue_task_read ON public.agent_tasks
        FOR SELECT TO relay_function_owner USING (true)
    """)
    op.execute(
        "GRANT SELECT (tenant_id, id, status, deadline, cancel_requested) "
        "ON public.agent_tasks TO relay_function_owner"
    )
    # 隔离阶段只读取受控回执证据。缺少或过期的证据不能当作无回执。
    op.execute("SET LOCAL ROLE relay_function_owner")
    op.execute("""
        CREATE FUNCTION relay_api.lease_allows(deadline timestamptz, decision_at timestamptz,
            margin interval) RETURNS boolean LANGUAGE sql IMMUTABLE STRICT
        SET search_path = pg_catalog, pg_temp
        AS $$ SELECT deadline > decision_at + margin $$
    """)
    op.execute(
        "REVOKE ALL ON FUNCTION relay_api.lease_allows(timestamptz,timestamptz,interval) "
        "FROM PUBLIC"
    )
    op.execute("""
        CREATE FUNCTION relay_api.requeue_receipt_status(t uuid, e uuid)
        RETURNS text LANGUAGE sql VOLATILE SET search_path = pg_catalog, pg_temp AS $$
            SELECT coalesce((SELECT c.receipt_status FROM public.relay_requeue_receipt_checks c
                WHERE c.tenant_id=t AND c.event_id=e AND c.valid_until>clock_timestamp()),
                'UNAVAILABLE')
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION relay_api.requeue_receipt_status(uuid, uuid) FROM PUBLIC")
    op.execute(f"""
        CREATE FUNCTION {_GUARD.replace("uuid, uuid, uuid", "t uuid, e uuid, task uuid")}
        RETURNS boolean LANGUAGE sql VOLATILE SET search_path = pg_catalog, pg_temp AS $$
            SELECT relay_api.requeue_receipt_status(t,e) = 'ABSENT' AND EXISTS (
                SELECT 1 FROM public.agent_tasks a
                WHERE a.tenant_id=t AND a.id=task AND a.status='PENDING'
                  AND NOT a.cancel_requested AND a.deadline>clock_timestamp()
            )
        $$
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {_GUARD} FROM PUBLIC")
    op.execute("""
        CREATE FUNCTION relay_api.manual_requeue_total() RETURNS bigint
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $$ SELECT count(*) FROM public.relay_requeue_audit $$
    """)
    op.execute("REVOKE ALL ON FUNCTION relay_api.manual_requeue_total() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION relay_api.manual_requeue_total() TO relay_service")
    op.execute("RESET ROLE")
    # 在独立命名空间暴露操作员函数，底层所有者无登录权限。
    op.execute("SET LOCAL ROLE relay_resolver_owner")
    op.execute("GRANT USAGE, CREATE ON SCHEMA dispatch_api TO relay_function_owner")
    op.execute("RESET ROLE")
    op.execute("SET LOCAL ROLE relay_function_owner")
    op.execute("""
        CREATE FUNCTION dispatch_api.requeue_failed(
            p_event uuid, p_actor uuid, p_reason text, p_approval uuid, p_request uuid
        ) RETURNS text LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
        DECLARE
            event_row record;
            previous record;
            cycle integer;
        BEGIN
            IF current_database() NOT LIKE 'relay\\_test\\_%'
                OR NOT pg_has_role(session_user,'dispatch_operator','USAGE')
                OR EXISTS (SELECT 1 FROM pg_catalog.pg_roles
                    WHERE rolname=session_user AND (rolsuper OR rolbypassrls))
                OR p_event IS NULL OR p_actor IS NULL OR p_approval IS NULL OR p_request IS NULL
                OR (p_reason IN ('INFRASTRUCTURE_RECOVERED','RECONCILED','OPERATOR_REVIEW'))
                    IS NOT TRUE THEN
                RETURN 'DENIED';
            END IF;
            SELECT e.tenant_id,e.aggregate_id,e.status,e.last_error_code INTO event_row
            FROM public.outbox_events e
            JOIN public.relay_operator_bindings b ON b.tenant_id=e.tenant_id
            WHERE e.id=p_event AND b.actor_id=p_actor AND b.login_role=session_user AND b.active
            FOR UPDATE OF e;
            IF NOT FOUND THEN RETURN 'DENIED'; END IF;
            SELECT event_id,approval_id,reason_code INTO previous FROM public.relay_requeue_audit
            WHERE tenant_id=event_row.tenant_id AND actor_id=p_actor AND request_id=p_request;
            IF FOUND THEN
                IF previous.event_id=p_event AND previous.approval_id=p_approval
                    AND previous.reason_code=p_reason THEN RETURN 'REPLAYED'; END IF;
                RETURN 'IDEMPOTENCY_CONFLICT';
            END IF;
            IF event_row.status<>'FAILED' THEN RETURN 'EVENT_NOT_FAILED'; END IF;
            IF NOT EXISTS (SELECT 1 FROM public.relay_requeue_approvals a
                WHERE a.tenant_id=event_row.tenant_id AND a.event_id=p_event
                AND a.id=p_approval AND a.actor_id=p_actor AND a.request_id=p_request
                AND a.expires_at>clock_timestamp()) THEN RETURN 'APPROVAL_REQUIRED'; END IF;
            IF relay_api.manual_requeue_allowed(event_row.tenant_id,p_event,event_row.aggregate_id)
                IS NOT TRUE THEN RETURN 'RECEIPT_OR_TASK_BLOCKED'; END IF;
            SELECT coalesce(max(budget_cycle),0)+1 INTO cycle FROM public.relay_requeue_audit
            WHERE tenant_id=event_row.tenant_id AND event_id=p_event;
            IF cycle>2 THEN RETURN 'BUDGET_EXHAUSTED'; END IF;
            INSERT INTO public.relay_requeue_audit
                (tenant_id,event_id,approval_id,actor_id,request_id,reason_code,
                 budget_cycle,prior_error_code)
            VALUES (event_row.tenant_id,p_event,p_approval,p_actor,p_request,p_reason,
                    cycle,event_row.last_error_code);
            UPDATE public.outbox_events SET status='PENDING',available_at=clock_timestamp()
            WHERE tenant_id=event_row.tenant_id AND id=p_event;
            RAISE LOG 'relay_manual_requeued event_id=% budget_cycle=%',p_event,cycle;
            RETURN 'REQUEUED';
        END;
        $$
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {_REQUEUE} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_REQUEUE} TO dispatch_operator")
    op.execute("RESET ROLE")
    op.execute("SET LOCAL ROLE relay_resolver_owner")
    op.execute("REVOKE CREATE ON SCHEMA dispatch_api FROM relay_function_owner")
    op.execute("REVOKE USAGE ON SCHEMA dispatch_api FROM relay_function_owner")
    op.execute("RESET ROLE")
    _replace_dispatch_functions()


def downgrade() -> None:
    """只允许在空审计表上降级，防止清除人工操作历史。"""
    op.execute("LOCK public.relay_requeue_audit IN ACCESS EXCLUSIVE MODE")
    op.execute("ALTER TABLE public.relay_requeue_audit NO FORCE ROW LEVEL SECURITY")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM public.relay_requeue_audit) THEN
                RAISE EXCEPTION 'Cannot downgrade with manual requeue audit history';
            END IF;
        END $$
    """)
    _replace_dispatch_functions(restore=True)
    op.execute("SET LOCAL ROLE relay_resolver_owner")
    op.execute("GRANT USAGE ON SCHEMA dispatch_api TO relay_function_owner")
    op.execute("RESET ROLE")
    op.execute("SET LOCAL ROLE relay_function_owner")
    op.execute(f"DROP FUNCTION {_REQUEUE}")
    op.execute(f"DROP FUNCTION {_GUARD}")
    op.execute("DROP FUNCTION relay_api.manual_requeue_total()")
    op.execute("DROP FUNCTION relay_api.lease_allows(timestamptz,timestamptz,interval)")
    op.execute("DROP FUNCTION relay_api.requeue_receipt_status(uuid, uuid)")
    op.execute("RESET ROLE")
    op.execute("SET LOCAL ROLE relay_resolver_owner")
    op.execute("REVOKE USAGE ON SCHEMA dispatch_api FROM relay_function_owner")
    op.execute("RESET ROLE")
    op.execute("DROP POLICY relay_requeue_task_read ON public.agent_tasks")
    op.execute(
        "REVOKE SELECT (tenant_id, id, status, deadline, cancel_requested) "
        "ON public.agent_tasks FROM relay_function_owner"
    )
    for table in reversed(_TABLES):
        op.drop_table(table, schema="public")


# 保留既有函数签名和权限，迁移回退恢复原周期语义。
_CLAIM = """
CREATE OR REPLACE FUNCTION relay_api.claim_outbox(p_instance text, p_limit integer)
RETURNS TABLE (tenant_id uuid, event_id uuid, claim_token uuid,
    claim_until timestamptz, payload jsonb, recovered boolean)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    candidate record;
    selection_time timestamptz := clock_timestamp();
    issued_at timestamptz;
BEGIN
    IF p_instance IS NULL OR p_instance !~ '^[A-Za-z0-9_.:-]{1,96}$'
        OR p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 16 THEN
        RAISE EXCEPTION 'Invalid relay claim parameters' USING ERRCODE = '22023';
    END IF;

    FOR candidate IN
        SELECT e.tenant_id, e.id, e.status, e.claim_token
        FROM public.outbox_events e
        WHERE e.kind = 'task.created' AND e.schema_version = 1
          AND e.aggregate_type = 'TASK'
          AND ((e.status = 'PENDING' AND e.available_at <= selection_time)
            OR (e.status = 'PUBLISHING' AND e.claim_until <= selection_time))
        ORDER BY CASE WHEN e.status = 'PENDING' THEN e.available_at
            ELSE e.claim_until END, e.created_at, e.tenant_id, e.id
        LIMIT p_limit FOR UPDATE OF e SKIP LOCKED
    LOOP
        issued_at := clock_timestamp();
        -- 旧预约只能由持当前事件锁的接管者按持久调用边界收尾。
        IF candidate.status = 'PUBLISHING' THEN
            UPDATE public.outbox_publish_attempts a
            SET status = 'FINALIZED',
                budget_state = CASE WHEN a.status = 'RESERVED'
                    THEN 'RELEASED' ELSE 'SPENT' END,
                publish_result = CASE WHEN a.status = 'RESERVED'
                    THEN 'NOT_ATTEMPTED' ELSE 'PUBLISH_UNKNOWN' END,
                error_code = 'CLAIM_EXPIRED', finalized_at = issued_at
            WHERE a.tenant_id = candidate.tenant_id AND a.event_id = candidate.id
              AND a.claim_token = candidate.claim_token
              AND a.status IN ('RESERVED', 'STARTED');
        END IF;

        IF (SELECT count(*) FROM public.outbox_publish_attempts a
            WHERE a.tenant_id = candidate.tenant_id AND a.event_id = candidate.id
              AND a.budget_cycle = 0 AND a.budget_state IN ('HELD', 'SPENT')) >= 8 THEN
            UPDATE public.outbox_events e
            SET status = 'FAILED', claimed_by = NULL,
                claim_token = NULL, claim_until = NULL,
                last_error_code = 'ATTEMPTS_EXHAUSTED'
            WHERE e.tenant_id = candidate.tenant_id AND e.id = candidate.id;
        ELSE
            RETURN QUERY UPDATE public.outbox_events e
            SET status = 'PUBLISHING', claimed_by = p_instance,
                claim_token = gen_random_uuid(), claim_until = issued_at + interval '30 sec'
            WHERE e.tenant_id = candidate.tenant_id AND e.id = candidate.id
            RETURNING e.tenant_id, e.id, e.claim_token, e.claim_until, e.payload,
                candidate.status = 'PUBLISHING';
        END IF;
    END LOOP;
END;
$fn$
"""

_RESERVE = """
CREATE OR REPLACE FUNCTION relay_api.reserve_publish(p_tenant uuid, p_event uuid, p_token uuid,
    p_instance text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    event_row record;
    existing record;
    new_attempt uuid;
BEGIN
    SELECT claim_until, publish_attempts INTO event_row
    FROM public.outbox_events
    WHERE tenant_id = p_tenant AND id = p_event AND status = 'PUBLISHING'
      AND claim_token = p_token AND claimed_by = p_instance
    FOR UPDATE;
    IF NOT FOUND OR event_row.claim_until <= clock_timestamp() + interval '10 sec' THEN
        RETURN NULL;
    END IF;

    -- 重试预约确认只读取同代的 RESERVED；STARTED 不得获得新的发送授权。
    SELECT attempt_id, status INTO existing FROM public.outbox_publish_attempts
    WHERE tenant_id = p_tenant AND event_id = p_event AND claim_token = p_token;
    IF FOUND THEN
        RETURN CASE WHEN existing.status = 'RESERVED' THEN existing.attempt_id ELSE NULL END;
    END IF;
    IF (SELECT count(*) FROM public.outbox_publish_attempts
        WHERE tenant_id = p_tenant AND event_id = p_event AND budget_cycle = 0
          AND budget_state IN ('HELD','SPENT')) >= 8 THEN
        RETURN NULL;
    END IF;

    new_attempt := gen_random_uuid();
    INSERT INTO public.outbox_publish_attempts
        (tenant_id, attempt_id, event_id, claim_token, budget_cycle, attempt_no,
         status, budget_state)
    VALUES (p_tenant, new_attempt, p_event, p_token, 0, event_row.publish_attempts + 1,
            'RESERVED', 'HELD');
    UPDATE public.outbox_events SET publish_attempts = publish_attempts + 1
    WHERE tenant_id = p_tenant AND id = p_event;
    RETURN new_attempt;
END;
$fn$
"""

_START = """
CREATE OR REPLACE FUNCTION relay_api.start_publish(p_tenant uuid, p_event uuid, p_token uuid,
    p_instance text, p_attempt uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    deadline timestamptz;
    now_at timestamptz;
BEGIN
    SELECT claim_until INTO deadline FROM public.outbox_events
    WHERE tenant_id = p_tenant AND id = p_event AND status = 'PUBLISHING'
      AND claim_token = p_token AND claimed_by = p_instance
    FOR UPDATE;
    now_at := clock_timestamp();
    IF NOT FOUND OR deadline <= now_at + interval '10 sec' THEN
        RETURN false;
    END IF;
    -- 仅第一次实际从 RESERVED 进入 STARTED 才返回许可。
    -- 若调用者未获确认，不得用同一许可重复调用 Broker。
    UPDATE public.outbox_publish_attempts
    SET status = 'STARTED', publish_started_at = now_at
    WHERE tenant_id = p_tenant AND event_id = p_event AND claim_token = p_token
      AND attempt_id = p_attempt AND status = 'RESERVED';
    RETURN FOUND;
END;
$fn$
"""


def _replace_dispatch_functions(*, restore: bool = False) -> None:
    """领取和预约使用最后批准的周期，人工事件在发送前再次检查回执。"""
    current_cycle = """(SELECT coalesce(max(r.budget_cycle),0)
        FROM public.relay_requeue_audit r
        WHERE r.tenant_id=a.tenant_id AND r.event_id=a.event_id)"""
    claim = _CLAIM.replace("a.budget_cycle = 0", f"a.budget_cycle = {current_cycle}").replace(
        "e.status = 'PENDING' AND e.available_at <= selection_time",
        """e.status = 'PENDING' AND e.available_at <= selection_time
        AND (NOT EXISTS (SELECT 1 FROM public.relay_requeue_audit r
            WHERE r.tenant_id=e.tenant_id AND r.event_id=e.id)
            OR relay_api.manual_requeue_allowed(e.tenant_id,e.id,e.aggregate_id) IS TRUE)""",
    )
    claim = claim.replace(
        "e.claim_until <= selection_time",
        "NOT relay_api.lease_allows(e.claim_until, selection_time, interval '0')",
    )
    reserve = _RESERVE.replace("new_attempt uuid;", "new_attempt uuid;\n    cycle integer;")
    reserve = reserve.replace(
        "event_row.claim_until <= clock_timestamp() + interval '10 sec'",
        "NOT relay_api.lease_allows(event_row.claim_until, clock_timestamp(), interval '10 sec')",
    )
    reserve = reserve.replace(
        "SELECT claim_until, publish_attempts", "SELECT claim_until, publish_attempts, aggregate_id"
    )
    reserve = (
        reserve.replace(
            "    IF (SELECT count(*)",
            """    SELECT coalesce(max(budget_cycle),0) INTO cycle
    FROM public.relay_requeue_audit WHERE tenant_id=p_tenant AND event_id=p_event;
    IF cycle>0 AND relay_api.manual_requeue_allowed(p_tenant,p_event,event_row.aggregate_id)
        IS NOT TRUE THEN RETURN NULL; END IF;
    IF (SELECT count(*)""",
        )
        .replace("budget_cycle = 0", "budget_cycle = cycle")
        .replace("p_event, p_token, 0,", "p_event, p_token, cycle,")
    )
    start = _START.replace("deadline timestamptz;", "deadline timestamptz;\n    task_id uuid;")
    start = start.replace(
        "deadline <= now_at + interval '10 sec'",
        "NOT relay_api.lease_allows(deadline, now_at, interval '10 sec')",
    )
    start = start.replace(
        "SELECT claim_until INTO deadline",
        "SELECT claim_until, aggregate_id INTO deadline, task_id",
    )
    start = start.replace(
        "    UPDATE public.outbox_publish_attempts",
        """    IF EXISTS (SELECT 1 FROM public.relay_requeue_audit
        WHERE tenant_id=p_tenant AND event_id=p_event)
        AND relay_api.manual_requeue_allowed(p_tenant,p_event,task_id) IS NOT TRUE THEN
        RETURN false;
    END IF;
    UPDATE public.outbox_publish_attempts""",
    )
    op.execute("SET LOCAL ROLE relay_function_owner")
    for definition in (_CLAIM, _RESERVE, _START) if restore else (claim, reserve, start):
        op.execute(definition)
    op.execute("RESET ROLE")

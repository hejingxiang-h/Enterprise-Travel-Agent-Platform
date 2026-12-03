"""仅为专用函数所有者授予 Outbox 和发布预约权限。"""

from alembic import op

revision = "20261203_06"
down_revision = "20261203_05"
branch_labels = None
depends_on = None

_OUTBOX_FIELDS = (
    "tenant_id, id, kind, aggregate_type, aggregate_id, schema_version, payload, "
    "status, available_at, created_at, publish_attempts, last_error_code, published_at, "
    "claimed_by, claim_until, claim_token"
)
_OUTBOX_UPDATES = (
    "status, available_at, publish_attempts, last_error_code, published_at, "
    "claimed_by, claim_until, claim_token"
)
_ATTEMPT_FIELDS = (
    "tenant_id, attempt_id, event_id, claim_token, budget_cycle, attempt_no, status, "
    "budget_state, reserved_at, publish_started_at, finalized_at, publish_result, "
    "error_code, confirm_retry_count"
)
_ATTEMPT_INSERTS = (
    "tenant_id, attempt_id, event_id, claim_token, budget_cycle, attempt_no, "
    "status, budget_state, reserved_at"
)
_ATTEMPT_UPDATES = (
    "status, budget_state, publish_started_at, finalized_at, publish_result, "
    "error_code, confirm_retry_count"
)


def upgrade() -> None:
    """先验证预置角色，再增加仅针对 NOLOGIN 身份的策略。"""
    op.execute("""
        DO $guard$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'relay_function_owner'
                  AND NOT (rolcanlogin OR rolsuper OR rolbypassrls OR rolcreaterole
                           OR rolcreatedb OR rolreplication)
            ) OR NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'relay_service'
                  AND rolcanlogin AND NOT (rolsuper OR rolbypassrls OR rolcreaterole
                                          OR rolcreatedb OR rolreplication)
            ) THEN
                RAISE EXCEPTION 'Provision least-privilege relay roles before this migration';
            END IF;
            -- 部署预先限定角色关系。禁止 Relay、Runtime 从继承或 SET ROLE 获得特权。
            IF pg_has_role('relay_service', 'relay_function_owner', 'MEMBER')
                OR pg_has_role('app_runtime', 'relay_function_owner', 'MEMBER')
                OR pg_has_role('relay_service', 'app_migrator', 'MEMBER')
                OR pg_has_role('app_runtime', 'app_migrator', 'MEMBER') THEN
                RAISE EXCEPTION 'Unsafe relay role membership';
            END IF;
        END
        $guard$
    """)
    op.execute("""
        CREATE POLICY outbox_relay_select ON public.outbox_events
        FOR SELECT TO relay_function_owner USING (true)
    """)
    op.execute("""
        CREATE POLICY outbox_relay_update ON public.outbox_events
        FOR UPDATE TO relay_function_owner USING (true) WITH CHECK (true)
    """)
    op.execute("""
        CREATE POLICY publish_attempts_owner_select ON public.outbox_publish_attempts
        FOR SELECT TO relay_function_owner USING (true)
    """)
    op.execute("""
        CREATE POLICY publish_attempts_owner_insert ON public.outbox_publish_attempts
        FOR INSERT TO relay_function_owner WITH CHECK (true)
    """)
    op.execute("""
        CREATE POLICY publish_attempts_owner_update ON public.outbox_publish_attempts
        FOR UPDATE TO relay_function_owner USING (true) WITH CHECK (true)
    """)
    op.execute(
        f"GRANT SELECT ({_OUTBOX_FIELDS}), UPDATE ({_OUTBOX_UPDATES}) "
        "ON public.outbox_events TO relay_function_owner"
    )
    op.execute(
        f"GRANT SELECT ({_ATTEMPT_FIELDS}), INSERT ({_ATTEMPT_INSERTS}), "
        f"UPDATE ({_ATTEMPT_UPDATES}) ON public.outbox_publish_attempts TO relay_function_owner"
    )


def downgrade() -> None:
    """撤销本次列权限和策略，保留已记录的派发数据。"""
    op.execute(
        f"REVOKE SELECT ({_ATTEMPT_FIELDS}), INSERT ({_ATTEMPT_INSERTS}), "
        f"UPDATE ({_ATTEMPT_UPDATES}) ON public.outbox_publish_attempts FROM relay_function_owner"
    )
    op.execute(
        f"REVOKE SELECT ({_OUTBOX_FIELDS}), UPDATE ({_OUTBOX_UPDATES}) "
        "ON public.outbox_events FROM relay_function_owner"
    )
    op.execute("DROP POLICY publish_attempts_owner_update ON public.outbox_publish_attempts")
    op.execute("DROP POLICY publish_attempts_owner_insert ON public.outbox_publish_attempts")
    op.execute("DROP POLICY publish_attempts_owner_select ON public.outbox_publish_attempts")
    op.execute("DROP POLICY outbox_relay_update ON public.outbox_events")
    op.execute("DROP POLICY outbox_relay_select ON public.outbox_events")

"""提供受数据库租约保护的持久发布预约与调用边界。"""

from alembic import op

revision = "20261203_08"
down_revision = "20261203_07"
branch_labels = None
depends_on = None

_RESERVE = """
CREATE FUNCTION relay_api.reserve_publish(p_tenant uuid, p_event uuid, p_token uuid,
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
CREATE FUNCTION relay_api.start_publish(p_tenant uuid, p_event uuid, p_token uuid,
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

_SIGNATURES = (
    "relay_api.reserve_publish(uuid, uuid, uuid, text)",
    "relay_api.start_publish(uuid, uuid, uuid, text, uuid)",
)


def upgrade() -> None:
    """运行身份只能调用窄函数，预约表写入仍受 RLS 和状态触发器保护。"""
    op.execute("SET LOCAL ROLE relay_function_owner")
    op.execute(_RESERVE)
    op.execute(_START)
    for signature in _SIGNATURES:
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO relay_service")
    op.execute("RESET ROLE")


def downgrade() -> None:
    """移除发布许可入口，不删除历史预约。"""
    op.execute("SET LOCAL ROLE relay_function_owner")
    for signature in reversed(_SIGNATURES):
        op.execute(f"DROP FUNCTION {signature}")
    op.execute("RESET ROLE")

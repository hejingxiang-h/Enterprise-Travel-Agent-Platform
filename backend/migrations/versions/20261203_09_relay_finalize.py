"""持久化发布结果、未知结果和有界退避。"""

from alembic import op

revision = "20261203_09"
down_revision = "20261203_08"
branch_labels = None
depends_on = None

_SIGNATURE = "relay_api.finalize_publish(uuid, uuid, uuid, text, uuid, text, text, boolean)"


def upgrade() -> None:
    """只允许当前未过期领取收尾，预约与 Outbox 同事务更新。"""
    op.execute("SET LOCAL ROLE relay_function_owner")
    op.execute("""
        CREATE FUNCTION relay_api.finalize_publish(p_tenant uuid, p_event uuid, p_token uuid,
            p_instance text, p_attempt uuid, p_result text, p_error text, p_retry boolean)
        RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $fn$
        DECLARE
            event_row record;
            attempt_row record;
            now_at timestamptz;
            next_status text;
            next_budget text;
            consumed integer;
        BEGIN
            IF (
                (p_result = 'PUBLISHED' AND p_error IS NULL)
                OR (p_result = 'NOT_ATTEMPTED' AND p_error IN (
                    'PAYLOAD_INVALID', 'PUBLISH_PROCESS_UNAVAILABLE', 'DISPATCH_WINDOW_CLOSED',
                    'BROKER_NOT_REACHED'))
                OR (p_result = 'FAILED_CONFIRMED' AND p_error = 'BROKER_AUTH_FAILED')
                OR (p_result = 'PUBLISH_UNKNOWN'
                    AND p_error IN ('PUBLISH_TIMEOUT', 'PUBLISH_UNCONFIRMED'))
            ) IS NOT TRUE OR p_retry IS NULL THEN
                RAISE EXCEPTION 'Unsupported publish outcome' USING ERRCODE = '22023';
            END IF;

            SELECT status, claimed_by, claim_token, claim_until INTO event_row
            FROM public.outbox_events WHERE tenant_id = p_tenant AND id = p_event FOR UPDATE;
            IF NOT FOUND THEN RETURN false; END IF;
            SELECT status, publish_result, error_code, confirm_retry_count, budget_cycle
            INTO attempt_row
            FROM public.outbox_publish_attempts
            WHERE tenant_id = p_tenant AND event_id = p_event AND claim_token = p_token
              AND attempt_id = p_attempt FOR UPDATE;
            IF NOT FOUND THEN RETURN false; END IF;
            -- 提交结果丢失时只读原终态，不再发送，也不会覆盖新一代。
            IF attempt_row.status = 'FINALIZED' THEN
                RETURN attempt_row.publish_result = p_result
                    AND attempt_row.error_code IS NOT DISTINCT FROM p_error;
            END IF;
            now_at := clock_timestamp();
            IF event_row.status <> 'PUBLISHING'
                OR event_row.claimed_by IS DISTINCT FROM p_instance
                OR event_row.claim_token IS DISTINCT FROM p_token
                OR event_row.claim_until <= now_at
                OR (attempt_row.status <> 'STARTED' AND p_result <> 'NOT_ATTEMPTED') THEN
                RETURN false;
            END IF;

            IF p_retry AND attempt_row.status = 'STARTED' THEN
                IF attempt_row.confirm_retry_count >= 2 THEN RETURN false; END IF;
                UPDATE public.outbox_publish_attempts
                SET confirm_retry_count = confirm_retry_count + 1
                WHERE tenant_id = p_tenant AND attempt_id = p_attempt;
            END IF;

            next_budget := CASE WHEN p_result = 'NOT_ATTEMPTED'
                OR p_error = 'BROKER_AUTH_FAILED' THEN 'RELEASED' ELSE 'SPENT' END;
            UPDATE public.outbox_publish_attempts
            SET status = 'FINALIZED', budget_state = next_budget,
                finalized_at = now_at, publish_result = p_result, error_code = p_error
            WHERE tenant_id = p_tenant AND attempt_id = p_attempt;

            SELECT count(*) INTO consumed FROM public.outbox_publish_attempts
            WHERE tenant_id = p_tenant AND event_id = p_event
              AND budget_cycle = attempt_row.budget_cycle AND budget_state IN ('HELD','SPENT');
            next_status := CASE WHEN p_result = 'PUBLISHED' THEN 'PUBLISHED'
                WHEN p_error = 'PAYLOAD_INVALID' OR consumed >= 8 THEN 'FAILED'
                ELSE 'PENDING' END;
            UPDATE public.outbox_events
            SET status = next_status,
                published_at = CASE WHEN next_status = 'PUBLISHED' THEN now_at ELSE NULL END,
                available_at = CASE WHEN next_status = 'PENDING' THEN
                    now_at + make_interval(secs => CASE WHEN next_budget = 'RELEASED'
                        THEN 1 + random()
                        ELSE random() * least(60, power(2, greatest(consumed - 1, 0))) END)
                    ELSE available_at END,
                last_error_code = CASE WHEN consumed >= 8 AND p_result <> 'PUBLISHED'
                    THEN 'ATTEMPTS_EXHAUSTED' ELSE p_error END,
                claimed_by = NULL, claim_token = NULL, claim_until = NULL
            WHERE tenant_id = p_tenant AND id = p_event;
            RETURN true;
        END;
        $fn$
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {_SIGNATURE} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_SIGNATURE} TO relay_service")
    op.execute("RESET ROLE")


def downgrade() -> None:
    """移除确认入口，保留历史结果。"""
    op.execute("SET LOCAL ROLE relay_function_owner")
    op.execute(f"DROP FUNCTION {_SIGNATURE}")
    op.execute("RESET ROLE")

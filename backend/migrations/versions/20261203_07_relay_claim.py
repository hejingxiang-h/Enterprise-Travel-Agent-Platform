"""以专用数据库函数提供短事务领取和租约接管。"""

from alembic import op

revision = "20261203_07"
down_revision = "20261203_06"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """用 NOLOGIN 所有者部署函数，并明确授权到签名。"""
    op.execute("SET LOCAL ROLE relay_function_owner")
    op.execute("""
        CREATE FUNCTION relay_api.claim_outbox(p_instance text, p_limit integer)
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
    """)
    op.execute("REVOKE ALL ON FUNCTION relay_api.claim_outbox(text, integer) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION relay_api.claim_outbox(text, integer) TO relay_service")
    op.execute("RESET ROLE")


def downgrade() -> None:
    """移除函数，保留派发状态与历史记录。"""
    op.execute("SET LOCAL ROLE relay_function_owner")
    op.execute("DROP FUNCTION relay_api.claim_outbox(text, integer)")
    op.execute("RESET ROLE")

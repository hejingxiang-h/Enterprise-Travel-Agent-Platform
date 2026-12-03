"""持久化发布预约及不可逆的状态转移约束。"""

from alembic import op

revision = "20261203_05"
down_revision = "20261203_04"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """建立预约表，初始默认拒绝运行身份。"""
    op.execute("""
        CREATE TABLE public.outbox_publish_attempts (
            tenant_id uuid NOT NULL,
            attempt_id uuid NOT NULL,
            event_id uuid NOT NULL,
            claim_token uuid NOT NULL,
            budget_cycle integer NOT NULL,
            attempt_no bigint NOT NULL,
            status text NOT NULL,
            budget_state text NOT NULL,
            reserved_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            publish_started_at timestamptz,
            finalized_at timestamptz,
            publish_result text,
            error_code text,
            confirm_retry_count integer NOT NULL DEFAULT 0,
            CONSTRAINT pk_outbox_publish_attempts PRIMARY KEY (tenant_id, attempt_id),
            CONSTRAINT fk_outbox_publish_attempts_event FOREIGN KEY (tenant_id, event_id)
                REFERENCES public.outbox_events (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT uq_outbox_publish_attempts_claim UNIQUE (tenant_id, event_id, claim_token),
            CONSTRAINT uq_outbox_publish_attempts_number UNIQUE (tenant_id, event_id, attempt_no),
            CONSTRAINT ck_outbox_publish_attempts_count
                CHECK (budget_cycle >= 0 AND attempt_no >= 1 AND confirm_retry_count >= 0),
            CONSTRAINT ck_outbox_publish_attempts_safe_error
                CHECK (error_code IS NULL OR error_code ~ '^[A-Z][A-Z0-9_]{0,63}$'),
            CONSTRAINT ck_outbox_publish_attempts_time CHECK (
                (publish_started_at IS NULL OR publish_started_at >= reserved_at)
                AND (finalized_at IS NULL
                    OR finalized_at >= COALESCE(publish_started_at, reserved_at))
            ),
            CONSTRAINT ck_outbox_publish_attempts_shape CHECK ((
                (status = 'RESERVED' AND budget_state = 'HELD'
                    AND publish_started_at IS NULL AND finalized_at IS NULL
                    AND publish_result IS NULL AND error_code IS NULL AND confirm_retry_count = 0)
                OR (status = 'STARTED' AND budget_state = 'HELD'
                    AND publish_started_at IS NOT NULL AND finalized_at IS NULL
                    AND publish_result IS NULL AND error_code IS NULL)
                OR (status = 'FINALIZED' AND finalized_at IS NOT NULL AND (
                    (publish_result = 'NOT_ATTEMPTED' AND budget_state = 'RELEASED'
                        AND error_code IS NOT NULL)
                    OR (publish_started_at IS NOT NULL AND (
                        (publish_result = 'PUBLISHED' AND budget_state = 'SPENT'
                            AND error_code IS NULL)
                        OR (publish_result = 'PUBLISH_UNKNOWN' AND budget_state = 'SPENT'
                            AND error_code IS NOT NULL)
                        OR (publish_result = 'FAILED_CONFIRMED' AND error_code IS NOT NULL AND (
                            budget_state = 'SPENT'
                            OR (budget_state = 'RELEASED' AND error_code = 'BROKER_AUTH_FAILED')
                        ))
                    ))
                ))
            ) IS TRUE)
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_outbox_publish_attempts_active
            ON public.outbox_publish_attempts (tenant_id, event_id)
            WHERE status IN ('RESERVED', 'STARTED')
    """)
    op.execute("""
        CREATE INDEX ix_outbox_publish_attempts_budget
            ON public.outbox_publish_attempts (tenant_id, event_id, budget_cycle)
            WHERE budget_state IN ('HELD', 'SPENT')
    """)
    # 迁移身份已有 public 的 CREATE 权限，不需要数据库级 CREATE 来建立额外 schema。
    op.execute("""
        CREATE FUNCTION public.check_publish_attempt_transition()
        RETURNS trigger LANGUAGE plpgsql
        SET search_path = pg_catalog, pg_temp
        AS $$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF NEW.status <> 'RESERVED' THEN
                    RAISE EXCEPTION 'attempt must begin reserved' USING ERRCODE = '23514';
                END IF;
                RETURN NEW;
            END IF;

            IF (NEW.tenant_id, NEW.attempt_id, NEW.event_id, NEW.claim_token,
                NEW.budget_cycle, NEW.attempt_no, NEW.reserved_at)
                IS DISTINCT FROM
               (OLD.tenant_id, OLD.attempt_id, OLD.event_id, OLD.claim_token,
                OLD.budget_cycle, OLD.attempt_no, OLD.reserved_at) THEN
                RAISE EXCEPTION 'attempt identity is immutable' USING ERRCODE = '23514';
            END IF;

            IF (
                (OLD.status = 'RESERVED' AND NEW.status = 'STARTED'
                    AND NEW.confirm_retry_count = 0)
                OR (OLD.status = 'RESERVED' AND NEW.status = 'FINALIZED'
                    AND NEW.publish_result = 'NOT_ATTEMPTED'
                    AND NEW.publish_started_at IS NULL AND NEW.confirm_retry_count = 0)
                OR (OLD.status = 'STARTED' AND NEW.status = 'STARTED'
                    AND NEW.publish_started_at = OLD.publish_started_at
                    AND NEW.confirm_retry_count::bigint = OLD.confirm_retry_count::bigint + 1)
                OR (OLD.status = 'STARTED' AND NEW.status = 'FINALIZED'
                    AND NEW.publish_started_at = OLD.publish_started_at
                    AND NEW.confirm_retry_count = OLD.confirm_retry_count)
            ) IS NOT TRUE THEN
                RAISE EXCEPTION 'invalid attempt state transition' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION public.check_publish_attempt_transition() FROM PUBLIC
    """)
    op.execute("""
        CREATE TRIGGER enforce_publish_attempt_transition
        BEFORE INSERT OR UPDATE ON public.outbox_publish_attempts
        FOR EACH ROW EXECUTE FUNCTION public.check_publish_attempt_transition()
    """)
    op.execute("""
        ALTER TABLE public.outbox_publish_attempts ENABLE ROW LEVEL SECURITY
    """)
    op.execute("""
        ALTER TABLE public.outbox_publish_attempts FORCE ROW LEVEL SECURITY
    """)
    op.execute("""
        REVOKE ALL ON public.outbox_publish_attempts FROM PUBLIC
    """)


def downgrade() -> None:
    """只有空预约表允许降级，避免丢失派发结果与排查证据。"""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("LOCK TABLE public.outbox_publish_attempts IN ACCESS EXCLUSIVE MODE")
    # 独占锁下临时允许表所有者检查所有行，异常会回滚该权限变动。
    op.execute("ALTER TABLE public.outbox_publish_attempts NO FORCE ROW LEVEL SECURITY")
    op.execute("""
        DO $guard$ BEGIN
            IF EXISTS (SELECT 1 FROM public.outbox_publish_attempts) THEN
                RAISE EXCEPTION 'Publish attempt downgrade requires an empty table';
            END IF;
        END $guard$
    """)
    op.drop_table("outbox_publish_attempts", schema="public")
    op.execute("DROP FUNCTION public.check_publish_attempt_transition()")

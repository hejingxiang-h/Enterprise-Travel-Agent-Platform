"""新增独立幂等键登记和受限数据库接口。"""

from alembic import op

revision = "20261203_14"
down_revision = "20261203_13"
branch_labels = None
depends_on = None

_REGISTER = (
    "idempotency_api.register_key(uuid,text,text,bytea,bytea,smallint,smallint,smallint,uuid,uuid)"
)
_LOOKUP = "idempotency_api.lookup_key(uuid,text,text,bytea,uuid,boolean)"


def upgrade() -> None:
    """保留永久占位，过期和退休只影响业务是否继续使用。"""
    op.execute("""
        CREATE TABLE public.worker_idempotency_tenants (
            login_name name PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES public.tenants(id)
        )
    """)
    op.execute("""
        CREATE TABLE public.worker_idempotency_keys (
            tenant_id uuid NOT NULL REFERENCES public.tenants(id),
            id uuid NOT NULL,
            operation_type text NOT NULL,
            operation_scope text NOT NULL,
            key_digest bytea NOT NULL,
            request_fingerprint bytea NOT NULL,
            key_version smallint NOT NULL,
            fingerprint_version smallint NOT NULL,
            fingerprint_key_version smallint NOT NULL,
            owner_task_id uuid NOT NULL,
            owner_event_id uuid,
            created_at timestamptz NOT NULL DEFAULT now(),
            expires_at timestamptz NOT NULL,
            retired_at timestamptz,
            CONSTRAINT pk_worker_idempotency_keys PRIMARY KEY (tenant_id,id),
            CONSTRAINT uq_worker_idempotency_keys_scope
                UNIQUE (tenant_id,operation_type,operation_scope,key_digest),
            CONSTRAINT fk_worker_idempotency_keys_tenant_id_agent_tasks
                FOREIGN KEY (tenant_id,owner_task_id) REFERENCES public.agent_tasks(tenant_id,id),
            CONSTRAINT fk_worker_idempotency_keys_tenant_id_outbox_events
                FOREIGN KEY (tenant_id,owner_event_id)
                    REFERENCES public.outbox_events(tenant_id,id),
            CONSTRAINT ck_worker_idempotency_keys_digests CHECK
                (octet_length(key_digest)=32 AND octet_length(request_fingerprint)=32),
            CONSTRAINT ck_worker_idempotency_keys_lifecycle CHECK
                (expires_at > created_at AND (retired_at IS NULL OR retired_at >= created_at)),
            CONSTRAINT ck_worker_idempotency_keys_versions CHECK
                (key_version > 0 AND fingerprint_version > 0 AND fingerprint_key_version > 0),
            CONSTRAINT ck_worker_idempotency_keys_namespace CHECK
                (operation_type ~ '^[A-Z][A-Z0-9_]{0,63}$'
                 AND operation_scope ~ '^[A-Z][A-Z0-9_]{0,63}$')
        )
    """)
    op.execute("""
        ALTER TABLE public.worker_idempotency_tenants ENABLE ROW LEVEL SECURITY
    """)
    op.execute("""
        ALTER TABLE public.worker_idempotency_tenants FORCE ROW LEVEL SECURITY
    """)
    op.execute("""
        ALTER TABLE public.worker_idempotency_keys ENABLE ROW LEVEL SECURITY
    """)
    op.execute("""
        ALTER TABLE public.worker_idempotency_keys FORCE ROW LEVEL SECURITY
    """)
    op.execute("""
        CREATE POLICY idempotency_login_binding ON public.worker_idempotency_tenants
            FOR SELECT TO idempotency_function_owner USING (login_name = session_user)
    """)
    op.execute("""
        CREATE POLICY idempotency_tenant ON public.worker_idempotency_keys
            TO idempotency_function_owner
            USING (tenant_id = nullif(current_setting('app.tenant_id',true),'')::uuid
                AND EXISTS (SELECT 1 FROM public.worker_idempotency_tenants b
                            WHERE b.login_name=session_user
                              AND b.tenant_id=worker_idempotency_keys.tenant_id))
            WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id',true),'')::uuid
                AND EXISTS (SELECT 1 FROM public.worker_idempotency_tenants b
                            WHERE b.login_name=session_user
                              AND b.tenant_id=worker_idempotency_keys.tenant_id))
    """)
    op.execute("""
        GRANT SELECT ON public.worker_idempotency_tenants TO idempotency_function_owner
    """)
    op.execute("""
        GRANT SELECT, INSERT, UPDATE (retired_at)
            ON public.worker_idempotency_keys TO idempotency_function_owner
    """)
    op.execute("SET LOCAL ROLE idempotency_function_owner")
    op.execute("""
        CREATE FUNCTION idempotency_api.require_tenant(p_tenant uuid)
        RETURNS void LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $fn$
        BEGIN
            IF p_tenant IS NULL
               OR p_tenant IS DISTINCT FROM nullif(current_setting('app.tenant_id',true),'')::uuid
               OR NOT EXISTS (SELECT 1 FROM public.worker_idempotency_tenants
                              WHERE login_name=session_user AND tenant_id=p_tenant)
            THEN
                RAISE EXCEPTION USING ERRCODE='42501', MESSAGE='Registry tenant denied';
            END IF;
        END
        $fn$
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION idempotency_api.require_tenant(uuid) FROM PUBLIC
    """)
    op.execute("""
        CREATE FUNCTION idempotency_api.register_key(
            p_tenant uuid, p_type text, p_scope text, p_digest bytea, p_fingerprint bytea,
            p_key_version smallint, p_fp_version smallint, p_key_id smallint,
            p_task uuid, p_event uuid
        ) RETURNS TABLE(key_row public.worker_idempotency_keys, created boolean)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
        BEGIN
            PERFORM idempotency_api.require_tenant(p_tenant);
            -- 唯一索引负责串行化相同 Key 的写入。后续语句读取已提交的获胜行。
            INSERT INTO public.worker_idempotency_keys AS k (
                tenant_id,id,operation_type,operation_scope,key_digest,request_fingerprint,
                key_version,fingerprint_version,fingerprint_key_version,
                owner_task_id,owner_event_id,expires_at
            ) VALUES (p_tenant,gen_random_uuid(),p_type,p_scope,p_digest,p_fingerprint,
                p_key_version,p_fp_version,p_key_id,p_task,p_event,now()+interval '2160 hours')
            ON CONFLICT ON CONSTRAINT uq_worker_idempotency_keys_scope DO NOTHING
            RETURNING k.* INTO key_row;
            created := FOUND;
            IF NOT created THEN
                SELECT k.* INTO key_row FROM public.worker_idempotency_keys k
                WHERE k.tenant_id=p_tenant AND k.operation_type=p_type
                    AND k.operation_scope=p_scope AND k.key_digest=p_digest
                    AND k.owner_task_id=p_task;
                IF NOT FOUND THEN
                    RAISE EXCEPTION USING ERRCODE='42501', MESSAGE='Registry key unavailable';
                END IF;
            END IF;
            RETURN NEXT;
        END
        $fn$
    """)
    op.execute("""
        CREATE FUNCTION idempotency_api.lookup_key(
            p_tenant uuid, p_type text, p_scope text, p_digest bytea, p_task uuid, p_retire boolean
        ) RETURNS SETOF public.worker_idempotency_keys
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
        BEGIN
            PERFORM idempotency_api.require_tenant(p_tenant);
            IF p_retire THEN
                UPDATE public.worker_idempotency_keys k
                SET retired_at=greatest(clock_timestamp(), created_at)
                WHERE k.tenant_id=p_tenant AND k.operation_type=p_type
                    AND k.operation_scope=p_scope AND k.key_digest=p_digest
                    AND k.owner_task_id=p_task AND k.retired_at IS NULL;
            END IF;
            RETURN QUERY SELECT k.* FROM public.worker_idempotency_keys k
            WHERE k.tenant_id=p_tenant AND k.operation_type=p_type
                AND k.operation_scope=p_scope AND k.key_digest=p_digest
                AND k.owner_task_id=p_task;
        END
        $fn$
    """)
    for signature in (_REGISTER, _LOOKUP):
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO worker_idempotency_writer")
    op.execute("RESET ROLE")


def downgrade() -> None:
    """仅允许空注册表降级。已有记录时保留版本及全部对象。"""
    # 独占锁覆盖空表检查到 DROP 的区间，阻止并发登记穿透检查。
    op.execute("LOCK TABLE public.worker_idempotency_keys IN ACCESS EXCLUSIVE MODE")
    # FORCE RLS 会隐藏迁移角色不可见的行。事务内只为当前迁移角色打开检查视野。
    # 失败整体回滚，成功时策略随空表一起删除。
    op.execute("""
        CREATE POLICY idempotency_downgrade_preflight ON public.worker_idempotency_keys
        FOR SELECT TO CURRENT_USER USING (true)
    """)
    op.execute("""
        DO $guard$
        BEGIN
            IF EXISTS (SELECT 1 FROM public.worker_idempotency_keys) THEN
                RAISE EXCEPTION USING ERRCODE='55000',
                    MESSAGE='Cannot downgrade Migration 14: idempotency registry is not empty';
            END IF;
        END
        $guard$
    """)
    op.execute("SET LOCAL ROLE idempotency_function_owner")
    op.execute(f"DROP FUNCTION {_LOOKUP}")
    op.execute(f"DROP FUNCTION {_REGISTER}")
    op.execute("DROP FUNCTION idempotency_api.require_tenant(uuid)")
    op.execute("RESET ROLE")
    op.execute("DROP TABLE public.worker_idempotency_keys")
    op.execute("DROP TABLE public.worker_idempotency_tenants")

"""真实 PostgreSQL 基线，仅使用专门启动的隔离数据库。"""

import asyncio
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from time import perf_counter
from uuid import UUID, uuid4

import asyncpg
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi import Request
from fixture_loader import load_fixture
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import text

from app.api.tasks import Manager
from app.bootstrap.application import create_app
from app.config import Settings
from app.harness.contracts import TaskPrincipal
from app.infrastructure.database.tenant_context import tenant_transaction

pytestmark = pytest.mark.anyio

_TABLES = (
    "agent_tasks",
    "worker_operation_intents",
    "worker_side_effects",
    "worker_gateway_principals",
    "worker_gateway_leases",
    "worker_side_effect_attempts",
    "worker_side_effect_events",
    "worker_intent_task_grants",
)
_ATTEMPT_READ = "SELECT * FROM attempt_api.read_attempt($1,$2,$3,$4,NULL)"
_SETTINGS = "SELECT pg_catalog.set_config('app.tenant_id',$1,true)"


@asynccontextmanager
async def connect_as(role: str) -> AsyncIterator[asyncpg.Connection]:
    """只接受一次性 runner 指定的回环端口及固定隔离库，确认实际登录。"""
    port = os.getenv("PG_BASELINE_PORT")
    password = os.getenv("PG_BASELINE_PASSWORD")
    if not port or not password:
        pytest.skip("isolated PostgreSQL baseline runner required")
    conn = await asyncpg.connect(
        host="127.0.0.1",
        port=int(port),
        user=role,
        password=password,
        database="relay_test_baseline",
        timeout=5,
    )
    try:
        identity = await conn.fetchrow("""
            SELECT current_database(), session_user::text, rolsuper, rolbypassrls
            FROM pg_roles WHERE rolname=session_user
        """)
        assert tuple(identity) == (
            "relay_test_baseline",
            role,
            role == "postgres",
            role == "postgres",
        )
        yield conn
    finally:
        await conn.close()


@pytest.fixture
async def baseline_tasks():
    """管理员只准备独立数据库的父行，Task 与来源事件真实写入。"""
    rows = []
    async with connect_as("postgres") as conn, conn.transaction():
        for _ in range(2):
            tenant, actor, agent, session, task, event = (uuid4() for _ in range(6))
            await conn.execute(
                "INSERT INTO public.tenants(id,name,status) VALUES ($1,'baseline','ACTIVE')", tenant
            )
            await conn.execute(
                "INSERT INTO public.users(tenant_id,id,subject,status)"
                " VALUES ($1,$2,'baseline','ACTIVE')",
                tenant,
                actor,
            )
            await conn.execute(
                "INSERT INTO public.agents(tenant_id,id,code,version,graph_ref,status)"
                " VALUES ($1,$2,'baseline',1,'fixture','PUBLISHED')",
                tenant,
                agent,
            )
            await conn.execute(
                "INSERT INTO public.agent_sessions(tenant_id,id,user_id,status)"
                " VALUES ($1,$2,$3,'ACTIVE')",
                tenant,
                session,
                actor,
            )
            await conn.execute(
                """
                INSERT INTO public.agent_tasks
                    (tenant_id,id,session_id,agent_id,actor_id,thread_id,status,version,
                     deadline,input_ref,version_snapshot)
                VALUES ($1,$2,$3,$4,$5,$2::uuid::text,'PENDING',1,
                        now()+interval '1 hour','fixture:baseline','{}')
            """,
                tenant,
                task,
                session,
                agent,
                actor,
            )
            await conn.execute(
                """
                INSERT INTO public.outbox_events
                    (tenant_id,id,task_id,aggregate_type,aggregate_id,kind,
                     event_key,schema_version,payload,status,published_at)
                VALUES ($1,$2,$3,'TASK',$3,'task.created','task.created:'||$3::uuid::text,1,
                    jsonb_build_object('event_id',$2::uuid,'event_type','task.created',
                        'aggregate_type','TASK','aggregate_id',$3::uuid,'schema_version',1),
                        'PUBLISHED',now())
            """,
                tenant,
                event,
                task,
            )
            rows.append((tenant, task))
    return rows


async def test_catalog_and_migration_head():
    expected_head = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
    assert expected_head is not None
    # 目录由迁移登录读取，验收数据访问另由真实运行登录执行。
    async with connect_as("app_migrator") as conn:
        assert (
            await conn.fetchval("SELECT version_num FROM public.alembic_version") == expected_head
        )
        assert await conn.fetchval("SELECT to_regclass('public.worker_operation_ledgers')") is None
        print("SERVER", await conn.fetchval("SELECT version()"), "ALEMBIC", expected_head)
        tables = await conn.fetch(
            """
            SELECT c.relname,c.relrowsecurity,c.relforcerowsecurity,c.relowner::regrole::text owner
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='public' AND c.relname=ANY($1::text[]) ORDER BY c.relname
        """,
            _TABLES,
        )
        assert len(tables) == len(_TABLES)
        assert all(row["relrowsecurity"] and row["relforcerowsecurity"] for row in tables)
        roles = await conn.fetch("""
            SELECT rolname,rolcanlogin,rolsuper,rolbypassrls,rolinherit
            FROM pg_roles WHERE rolname NOT LIKE 'pg_%' ORDER BY rolname
        """)
        membership = await conn.fetch("""
            SELECT member::regrole::text AS member, roleid::regrole::text AS granted,
                   admin_option, inherit_option, set_option
            FROM pg_auth_members WHERE member::regrole::text NOT LIKE 'pg_%'
              AND roleid::regrole::text NOT LIKE 'pg_%'
            ORDER BY 1,2
        """)
        policies = await conn.fetch(
            """
            SELECT tablename,policyname,roles,cmd,qual,with_check FROM pg_policies
            WHERE schemaname='public' AND tablename=ANY($1::text[]) ORDER BY 1,2
        """,
            _TABLES,
        )
        access = await conn.fetch(
            """
            SELECT r.rolname,c.relname,
                has_schema_privilege(r.oid,n.oid,'USAGE') AS schema_usage,
                has_table_privilege(r.oid,c.oid,'SELECT') AS sel,
                has_table_privilege(r.oid,c.oid,'INSERT') AS ins,
                has_table_privilege(r.oid,c.oid,'UPDATE') AS upd,
                has_table_privilege(r.oid,c.oid,'DELETE') AS del,
                ARRAY(SELECT a.attname::text FROM pg_attribute a WHERE a.attrelid=c.oid
                    AND a.attnum>0 AND NOT a.attisdropped
                    AND has_column_privilege(r.oid,c.oid,a.attnum,'UPDATE')
                    ORDER BY a.attnum) AS update_columns
            FROM pg_roles r CROSS JOIN pg_class c JOIN pg_namespace n ON c.relnamespace=n.oid
            WHERE n.nspname='public' AND c.relname=ANY($1::text[])
              AND r.rolname NOT LIKE 'pg_%' AND NOT r.rolsuper ORDER BY 1,2
        """,
            _TABLES,
        )
        schemas = await conn.fetch("""
            SELECT r.rolname,n.nspname,has_schema_privilege(r.oid,n.oid,'USAGE') AS usage
            FROM pg_roles r CROSS JOIN pg_namespace n WHERE r.rolname NOT LIKE 'pg_%'
              AND n.nspname IN ('public','intent_api','ledger_api','attempt_api',
                                 'idempotency_api','relay_api','dispatch_api') ORDER BY 1,2
        """)
        functions = await conn.fetch("""
            SELECT n.nspname,p.proname,pg_get_function_identity_arguments(p.oid) AS arguments,
                   p.prosecdef,p.proconfig,r.rolname AS owner,
                   r.rolcanlogin,r.rolsuper,r.rolbypassrls,
                   ARRAY(SELECT x.rolname::text FROM pg_roles x WHERE x.rolname NOT LIKE 'pg_%'
                         AND has_function_privilege(x.oid,p.oid,'EXECUTE') ORDER BY x.rolname)
                      AS execute_roles,
                   EXISTS (SELECT 1 FROM aclexplode(coalesce(p.proacl,acldefault('f',p.proowner)))
                           WHERE grantee=0 AND privilege_type='EXECUTE') AS public_execute
            FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
            JOIN pg_roles r ON r.oid=p.proowner
            WHERE n.nspname IN ('attempt_api','intent_api','ledger_api','idempotency_api',
                                'relay_api','dispatch_api')
            ORDER BY 1,2,3
        """)
        constraints = await conn.fetch(
            """
            SELECT c.relname,g.conname,pg_get_constraintdef(g.oid) AS definition
            FROM pg_constraint g JOIN pg_class c ON c.oid=g.conrelid
            WHERE c.relnamespace='public'::regnamespace AND c.relname=ANY($1::text[])
            ORDER BY 1,2
        """,
            _TABLES,
        )
        for label, rows in (
            ("TABLE", tables),
            ("ROLE", roles),
            ("MEMBER", membership),
            ("POLICY", policies),
            ("TABLE_ACL", access),
            ("SCHEMA_ACL", schemas),
            ("FUNCTION", functions),
            ("CONSTRAINT", constraints),
        ):
            for row in rows:
                print(label, dict(row))
        attempts = [f for f in functions if f["nspname"] == "attempt_api"]
        assert len(attempts) == 3
        for f in attempts:
            assert f["owner"] == "attempt_function_owner"
            assert f["prosecdef"] and f["proconfig"] == ["search_path=pg_catalog, pg_temp"]
            assert not (
                f["rolcanlogin"] or f["rolsuper"] or f["rolbypassrls"] or f["public_execute"]
            )
            assert "baseline_reader" in f["execute_roles"]
            assert "baseline_worker" not in f["execute_roles"]


async def seed_attempt_command(
    conn: asyncpg.Connection, tenant: UUID, task: UUID, ledger: UUID, permit: UUID, version: int
) -> None:
    """只为隔离的只读回归准备新结构下的父行。"""
    await conn.execute(
        """INSERT INTO public.worker_permit_commands
          (tenant_id,task_id,ledger_id,permit_id,expected_version,issued_by,
           issued_at,expires_at,request_digest)
        VALUES ($1,$2,$3,$4,$5,gen_random_uuid(),now(),now()+interval '1h',sha256(uuid_send($4)))
        """,
        tenant,
        task,
        ledger,
        permit,
        version,
    )


async def seed_attempt(conn: asyncpg.Connection, tenant: UUID, task: UUID) -> tuple[UUID, UUID]:
    """管理员仅写入隔离库夹具，后续授权查询严格切换真实登录。"""
    draft = load_fixture(
        "travel/side_effect.json", schema="side_effect.schema.json", expected_version=1
    )
    event = await conn.fetchval(
        "SELECT id FROM public.outbox_events WHERE tenant_id=$1 AND task_id=$2", tenant, task
    )
    receipt, registry, intent, ledger, gateway, permit = (uuid4() for _ in range(6))
    async with conn.transaction():
        await conn.execute(
            """
            INSERT INTO public.worker_receipts
              (tenant_id,id,event_id,task_id,status,worker_id,received_at,updated_at)
            VALUES ($1,$2,$3,$4,'RECEIVED',gen_random_uuid(),now(),now())
        """,
            tenant,
            receipt,
            event,
            task,
        )
        await conn.execute(
            """
            INSERT INTO public.worker_idempotency_keys
              (tenant_id,id,operation_type,operation_scope,key_digest,request_fingerprint,
               key_version,fingerprint_version,fingerprint_key_version,owner_task_id,
               owner_event_id,expires_at)
            VALUES ($1,$2,'BASELINE','FIXTURE',sha256(uuid_send($2)),sha256(uuid_send($2)),
                    1,1,1,$3,$4,now()+interval '1 hour')
        """,
            tenant,
            registry,
            task,
            event,
        )
        await conn.execute(
            """
            INSERT INTO public.worker_operation_intents
              (tenant_id,operation_id,task_id,origin_event_id,action_slot,operation_type,
               operation_scope,key_version,parameter_contract_version,parameter_snapshot_ref,
               authorization_ref,request_fingerprint,fingerprint_version,fingerprint_key_version,
               parameter_snapshot_version,intent_revision,registry_id)
            VALUES ($1,$2,$3,$4,'baseline','BASELINE','FIXTURE',1,'v1','fixture:v1','fixture:v1',
                    sha256(uuid_send($5)),1,1,1,1,$5)
        """,
            tenant,
            intent,
            task,
            event,
            registry,
        )
        await conn.execute(
            """
            INSERT INTO public.worker_side_effects
              (tenant_id,id,task_id,event_id,receipt_id,idempotency_key_id,operation_id,
               effect_type,provider,provider_account_ref,connector_version,
               provider_contract_version,current_generation)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,1)
        """,
            tenant,
            ledger,
            task,
            event,
            receipt,
            registry,
            intent,
            *(
                draft[field]
                for field in (
                    "effect_type",
                    "provider",
                    "provider_account",
                    "connector_version",
                    "provider_contract_version",
                )
            ),
        )
        await conn.execute(
            """
            INSERT INTO public.worker_gateway_principals
              (login_name,tenant_id,gateway_id,status,credential_version,expires_at)
            VALUES ($1,$2,$3,'ACTIVE',1,now()+interval '1 hour')
        """,
            f"fixture_{gateway.hex}",
            tenant,
            gateway,
        )
        await conn.execute(
            """
            INSERT INTO public.worker_gateway_leases
              (tenant_id,ledger_id,gateway_id,gateway_fence,acquired_at,renewed_at,lease_until)
            VALUES ($1,$2,$3,1,now(),now(),now()+interval '30 minutes')
        """,
            tenant,
            ledger,
            gateway,
        )
        has_commands = await conn.fetchval("SELECT to_regclass('public.worker_permit_commands')")
        if has_commands:
            await seed_attempt_command(conn, tenant, task, ledger, permit, 1)
            await conn.execute(
                """
                INSERT INTO public.worker_side_effect_attempts
                  (tenant_id,task_id,ledger_id,generation,permit_id,command_permit_id,gateway_id,
                   task_fence,gateway_fence,permit_state,reserved_at,lease_until,provider_request_id)
                VALUES ($1,$2,$3,1,$4,$4,$5,0,1,'RESERVED',now(),now()+interval '10 minutes',$6)
                """,
                tenant,
                task,
                ledger,
                permit,
                gateway,
                str(permit),
            )
            return ledger, permit
        await conn.execute(
            """
            INSERT INTO public.worker_side_effect_attempts
              (tenant_id,ledger_id,generation,permit_id,gateway_id,task_fence,gateway_fence,
               permit_state,reserved_at,lease_until,provider_request_id)
            VALUES ($1,$2,1,$3,$4,0,1,'RESERVED',now(),now()+interval '10 minutes',$5)
        """,
            tenant,
            ledger,
            permit,
            gateway,
            str(permit),
        )
    return ledger, permit


async def expect_denied(conn, tenant, sql, *args):
    with pytest.raises(asyncpg.InsufficientPrivilegeError) as error:
        async with conn.transaction():
            await conn.execute(_SETTINGS, str(tenant))
            await conn.fetch(sql, *args)
    print("DENIED", conn.get_server_pid(), error.value.sqlstate, sql)


async def test_real_runtime_and_attempt_logins(baseline_tasks):
    (tenant_a, task_a), (tenant_b, task_b) = baseline_tasks
    async with connect_as("postgres") as admin:
        own = await seed_attempt(admin, tenant_a, task_a)
        other = await seed_attempt(admin, tenant_b, task_b)
        await admin.execute(
            """
            INSERT INTO public.worker_intent_task_grants VALUES ('baseline_reader',$1,$2)
        """,
            tenant_a,
            task_a,
        )

    async with connect_as("baseline_reader") as reader, connect_as("baseline_worker") as worker:
        assert reader.get_server_pid() != worker.get_server_pid()
        async with reader.transaction():
            await reader.execute(_SETTINGS, str(tenant_a))
            assert await reader.fetchval(_ATTEMPT_READ, tenant_a, task_a, *own)
            assert await reader.fetchval(_ATTEMPT_READ, tenant_a, task_a, *other) is None
        print("READER own permit found; foreign ledger under own scope returned zero rows")
        await expect_denied(reader, tenant_a, _ATTEMPT_READ, tenant_b, task_b, *other)
        # 即使拥有自己的 SQL 会话并设置 GUC，真实 LOGIN 未获 B 的 Task 授权。
        await expect_denied(reader, tenant_b, _ATTEMPT_READ, tenant_b, task_b, *other)
        await expect_denied(worker, tenant_a, _ATTEMPT_READ, tenant_a, task_a, *own)
        for conn in (reader, worker):
            for tbl in _TABLES:
                await expect_denied(conn, tenant_a, f"SELECT * FROM public.{tbl}")
            for sql in (
                "INSERT INTO public.worker_side_effect_attempts DEFAULT VALUES",
                "UPDATE public.worker_side_effect_attempts SET permit_state='CLOSED' WHERE false",
                "DELETE FROM public.worker_side_effect_attempts WHERE false",
                "SET ROLE attempt_function_owner",
            ):
                await expect_denied(conn, tenant_a, sql)
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await reader.fetch(_ATTEMPT_READ, tenant_a, task_a, *own)
        print("READER transaction-local tenant cleared after commit")

    async with connect_as("app_runtime") as runtime:
        task_query = "SELECT count(*) FROM public.agent_tasks WHERE id=$1"
        assert await runtime.fetchval(task_query, task_a) == 0
        async with runtime.transaction():
            await runtime.execute(_SETTINGS, str(tenant_a))
            assert await runtime.fetchval(task_query, task_a) == 1
            assert await runtime.fetchval(task_query, task_b) == 0
        async with runtime.transaction():
            await runtime.execute(_SETTINGS, str(tenant_b))
            assert await runtime.fetchval(task_query, task_b) == 1
        await expect_denied(runtime, tenant_a, _ATTEMPT_READ, tenant_a, task_a, *own)
        with pytest.raises(asyncpg.InsufficientPrivilegeError) as bypass:
            async with runtime.transaction():
                await runtime.execute(_SETTINGS, str(tenant_a))
                await runtime.execute("SET LOCAL row_security=off")
                await runtime.fetchval(task_query, task_a)
        assert bypass.value.sqlstate == "42501"
        print("RUNTIME row_security=off rejected; raw app_runtime SQL can set another tenant GUC")


async def test_force_rls_applies_to_actual_non_superuser_table_owner(baseline_tasks):
    (tenant_a, task_a), (_, task_b) = baseline_tasks
    async with connect_as("app_migrator") as owner:
        assert await owner.fetchval("""
            SELECT c.relowner = r.oid AND c.relforcerowsecurity
            FROM pg_class c CROSS JOIN pg_roles r
            WHERE c.oid='public.agent_tasks'::regclass AND r.rolname=session_user
        """)
        query = "SELECT count(*) FROM public.agent_tasks WHERE id=$1"
        assert await owner.fetchval(query, task_a) == 0
        async with owner.transaction():
            await owner.execute(_SETTINGS, str(tenant_a))
            assert await owner.fetchval(query, task_a) == 1
            assert await owner.fetchval(query, task_b) == 0
        print("FORCE RLS actual app_migrator table owner: unset=0; own=1; foreign=0")


_LOCK = "SELECT id FROM public.agent_tasks WHERE tenant_id=$1 AND id=$2"
_COPY_TASK = """
    INSERT INTO public.agent_tasks
        (tenant_id,id,session_id,agent_id,actor_id,previous_task_id,thread_id,status,
         version,deadline,input_ref,version_snapshot)
    SELECT tenant_id,$3,session_id,agent_id,actor_id,id,$3::uuid::text,status,
           version,deadline,input_ref,version_snapshot
    FROM public.agent_tasks WHERE tenant_id=$1 AND id=$2
"""


@asynccontextmanager
async def locked_sessions(tenant: UUID) -> AsyncIterator[tuple]:
    """两个真实 app_runtime 后端连接，事务结束后回滚并关闭。"""
    async with connect_as("app_runtime") as a, connect_as("app_runtime") as b:
        assert a.get_server_pid() != b.get_server_pid()
        tx_a, tx_b = a.transaction(), b.transaction()
        await tx_a.start()
        await tx_b.start()
        for conn in (a, b):
            await conn.execute(_SETTINGS, str(tenant))
            await conn.execute("SET LOCAL statement_timeout='8s'")
        try:
            yield a, b, tx_a, tx_b
        finally:
            for conn, tx in ((a, tx_a), (b, tx_b)):
                if conn.is_in_transaction():
                    await tx.rollback()


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        ("KEY SHARE", "NO KEY UPDATE", "00000"),
        ("SHARE", "NO KEY UPDATE", "55P03"),
        ("UPDATE", "KEY SHARE", "55P03"),
        ("UPDATE", "SHARE", "55P03"),
        ("UPDATE", "NO KEY UPDATE", "55P03"),
        ("UPDATE", "UPDATE", "55P03"),
        ("FK", "UPDATE", "55P03"),
    ],
)
async def test_lock_modes_and_rollback(baseline_tasks, left, right, expected):
    tenant, task = baseline_tasks[0]
    async with locked_sessions(tenant) as (a, b, tx_a, tx_b):
        if left == "FK":
            assert await a.execute(_COPY_TASK, tenant, task, uuid4()) == "INSERT 0 1"
            left_sql = " ".join(_COPY_TASK.split())
        else:
            left_sql = f"{_LOCK} FOR {left}"
            assert await a.fetchval(left_sql, tenant, task) == task
        right_sql = f"{_LOCK} FOR {right}"
        await b.execute("SET LOCAL lock_timeout='300ms'")
        start = perf_counter()
        if expected == "00000":
            assert await b.fetchval(right_sql, tenant, task) == task
            actual = "00000"
        else:
            with pytest.raises(asyncpg.LockNotAvailableError) as error:
                await b.fetchval(right_sql, tenant, task)
            actual = error.value.sqlstate
        elapsed = perf_counter() - start
        assert actual == expected
        await tx_b.rollback()
        await tx_a.rollback()
        async with b.transaction():
            await b.execute(_SETTINGS, str(tenant))
            assert await b.fetchval(right_sql + " NOWAIT", tenant, task) == task
        print(
            f"LOCK A={a.get_server_pid()} [{left_sql}] B={b.get_server_pid()} "
            f"[{right_sql}] expected={expected} actual={actual} elapsed_ms={elapsed * 1000:.1f} "
            "deadlock=no; A/B ROLLBACK -> B NOWAIT successful"
        )


async def test_reverse_order_detects_deadlock(baseline_tasks):
    tenant, parent = baseline_tasks[0]
    child = uuid4()
    async with connect_as("app_runtime") as setup, setup.transaction():
        await setup.execute(_SETTINGS, str(tenant))
        assert await setup.execute(_COPY_TASK, tenant, parent, child) == "INSERT 0 1"
    first, second = sorted((parent, child))
    sql = f"{_LOCK} FOR UPDATE"
    async with (
        locked_sessions(tenant) as (a, b, tx_a, tx_b),
        connect_as("app_runtime") as monitor,
    ):
        await a.fetchval(sql, tenant, first)
        await b.fetchval(sql, tenant, second)
        start = perf_counter()

        async def acquire(conn, tx, task):
            try:
                assert await conn.fetchval(sql, tenant, task) == task
                return "00000"
            except asyncpg.DeadlockDetectedError as err:
                return err.sqlstate
            finally:
                await tx.rollback()

        # 等到数据库报告 A 正被 B 阻塞，再让 B 反向请求，不用睡眠猜竞态。
        first_wait = asyncio.create_task(acquire(a, tx_a, second))
        try:
            async with asyncio.timeout(3):
                while b.get_server_pid() not in await monitor.fetchval(
                    "SELECT pg_blocking_pids($1)", a.get_server_pid()
                ):
                    await asyncio.sleep(0.01)
            outcomes = await asyncio.gather(first_wait, acquire(b, tx_b, first))
        finally:
            if not first_wait.done():
                first_wait.cancel()
                await asyncio.gather(first_wait, return_exceptions=True)
        assert sorted(outcomes) == ["00000", "40P01"]
        print(
            f"DEADLOCK A={a.get_server_pid()} {first}->{second}; "
            f"B={b.get_server_pid()} {second}->{first}; SQL=[{sql}]; "
            f"expected=40P01/00000 actual={outcomes}; "
            f"elapsed_ms={(perf_counter() - start) * 1000:.1f}; "
            "deadlock=yes; deliberately violates same-rank stable ordering"
        )


@pytest.fixture
async def attempt_read_cases(baseline_tasks):
    """准备已授权、有真实历史、有对照租户和无授权的 Task 行。"""
    (tenant_a, task_a), (tenant_b, task_b) = baseline_tasks
    sibling, active = uuid4(), uuid4()
    async with connect_as("postgres") as admin:
        assert await admin.execute(_COPY_TASK, tenant_a, task_a, sibling) == "INSERT 0 1"
        ledger, history = await seed_attempt(admin, tenant_a, task_a)
        foreign_ledger, foreign_permit = await seed_attempt(admin, tenant_b, task_b)
        async with admin.transaction():
            await admin.execute(
                """
                UPDATE public.worker_side_effect_attempts
                SET permit_state='CLOSED',closed_at=now(),close_reason='EXPIRED'
                WHERE tenant_id=$1 AND ledger_id=$2 AND generation=1
            """,
                tenant_a,
                ledger,
            )
            await seed_attempt_command(admin, tenant_a, task_a, ledger, active, 2)
            await admin.execute(
                """
                INSERT INTO public.worker_side_effect_attempts
                  (tenant_id,task_id,ledger_id,generation,permit_id,command_permit_id,gateway_id,
                   task_fence,gateway_fence,permit_state,reserved_at,lease_until,provider_request_id)
                SELECT tenant_id,task_id,ledger_id,2,$3,$3,gateway_id,task_fence,gateway_fence,
                       'RESERVED',now(),lease_until,$3::uuid::text
                FROM public.worker_side_effect_attempts
                WHERE tenant_id=$1 AND ledger_id=$2 AND generation=1
            """,
                tenant_a,
                ledger,
                active,
            )
            await admin.execute(
                """
                UPDATE public.worker_side_effects SET current_generation=2
                WHERE tenant_id=$1 AND id=$2
            """,
                tenant_a,
                ledger,
            )
            await admin.execute(
                """
                INSERT INTO public.worker_intent_task_grants VALUES ('baseline_reader',$1,$2)
            """,
                tenant_a,
                task_a,
            )
    return (
        tenant_a,
        task_a,
        ledger,
        history,
        active,
        sibling,
        tenant_b,
        task_b,
        foreign_ledger,
        foreign_permit,
    )


@pytest.mark.parametrize("api", ["read_attempt", "list_attempts", "read_current_attempt"])
async def test_attempt_api_full_authorization_matrix(attempt_read_cases, api):
    (ta, at, ledger, old, active, sibling, tb, bt, foreign, foreign_permit) = attempt_read_cases
    suffix = {
        "read_attempt": ",$4,NULL",
        "list_attempts": ",NULL,NULL,100",
        "read_current_attempt": "",
    }[api]
    query = f"SELECT * FROM attempt_api.{api}($1,$2,$3{suffix})"

    def args(tenant, task, ledger_id, permit):
        common = (tenant, task, ledger_id)
        return (*common, permit) if api == "read_attempt" else common

    own = args(ta, at, ledger, old)
    foreign_args = args(tb, bt, foreign, foreign_permit)
    async with connect_as("baseline_reader") as reader, connect_as("baseline_worker") as worker:
        async with reader.transaction():
            await reader.execute(_SETTINGS, str(ta))
            results = [json.loads(row[0]) for row in await reader.fetch(query, *own)]
            expected = {
                "read_attempt": [(old, 1, "CLOSED")],
                "list_attempts": [(active, 2, "RESERVED"), (old, 1, "CLOSED")],
                "read_current_attempt": [(active, 2, "RESERVED")],
            }[api]
            assert [
                (UUID(row["permit_id"]), row["generation"], row["permit_state"]) for row in results
            ] == expected
            for row in results:
                assert set(row) == {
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
                }
                assert UUID(row["ledger_id"]) == ledger
            assert not await reader.fetch(query, *args(ta, at, uuid4(), old))
            assert not await reader.fetch(query, *args(ta, at, foreign, foreign_permit))
            if api == "read_attempt":
                assert not await reader.fetch(query, *args(ta, at, ledger, uuid4()))
        await expect_denied(reader, ta, query, *foreign_args)
        await expect_denied(reader, tb, query, *foreign_args)
        await expect_denied(reader, ta, query, *args(ta, sibling, ledger, old))
        await expect_denied(worker, ta, query, *own)
        with pytest.raises(asyncpg.InsufficientPrivilegeError) as no_context:
            await reader.fetch(query, *own)
        assert no_context.value.sqlstate == "42501"
        print(f"ATTEMPT_MATRIX {api} authorized, historical, missing, scope, role and GUC verified")


async def test_http_identity_and_single_connection_rollback_isolation(baseline_tasks):
    """真实 ASGI 依赖与数据库池，只在测试注册固定服务端 Principal。"""
    (ta, at), (tb, bt) = baseline_tasks
    async with connect_as("postgres") as admin:
        actor_a = await admin.fetchval("SELECT actor_id FROM public.agent_tasks WHERE id=$1", at)
        actor_b = await admin.fetchval("SELECT actor_id FROM public.agent_tasks WHERE id=$1", bt)
    scopes = {
        "/api/v1/tasks/" + str(at): TaskPrincipal(ta, actor_a, frozenset({"tasks:read"})),
        "/api/v1/tasks/" + str(bt): TaskPrincipal(tb, actor_b, frozenset({"tasks:read"})),
    }
    app = create_app(
        Settings(
            _env_file=None,
            app_env="test",
            redis_url=None,
            database_url=SecretStr(os.environ["TASK_KERNEL_TEST_DATABASE_URL"]),
            database_pool_size=1,
            database_max_overflow=0,
        )
    )
    request_actor = scopes["/api/v1/tasks/" + str(at)]

    @app.middleware("http")
    async def fixed_test_identity(request: Request, call_next):
        # 身份由测试场景在服务端选择，请求头和参数始终不参与身份派生。
        if request_actor is not None:
            request.state.task_principal = request_actor
        return await call_next(request)

    failed_pid = None

    @app.get("/baseline/rollback")
    async def abort_transaction(manager: Manager):
        nonlocal failed_pid
        async with tenant_transaction(manager.session, manager.context):
            failed_pid = await manager.session.scalar(text("SELECT pg_backend_pid()"))
            assert await manager.session.scalar(text("SELECT current_setting('app.tenant_id')"))
            await manager.session.execute(
                text("UPDATE public.agent_tasks SET version=version+1 WHERE id=:id"), {"id": at}
            )
            raise RuntimeError("baseline transaction rollback")

    async def pool_state():
        async with app.state.database.session() as session:
            row = await session.execute(
                text("""
                SELECT pg_backend_pid(), nullif(current_setting('app.tenant_id',true),''),
                       (SELECT count(*) FROM public.agent_tasks WHERE id IN (:a,:b))
            """),
                {"a": at, "b": bt},
            )
            return tuple(row.one())

    async with (
        app.router.lifespan_context(app),
        AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://baseline"
        ) as client,
    ):
        uri_a, uri_b = scopes
        params = {"tenant_id": str(tb)}
        headers = {"X-Tenant-ID": str(tb), "Authorization": "Bearer untrusted-test-value"}
        request_actor = None
        assert (await client.get(uri_b, headers=headers, params=params)).status_code == 401
        assert (
            await client.post("/api/v1/tasks", headers=headers, json={"tenant_id": str(tb)})
        ).status_code == 401
        request_actor = scopes[uri_a]
        own = await client.get(uri_a, headers=headers, params=params)
        assert own.status_code == 200, own.text
        assert own.json()["data"]["id"] == str(at)
        assert (await client.get(uri_b, headers=headers, params=params)).status_code == 404
        pid, tenant, count = await pool_state()
        assert tenant is None and count == 0
        assert (await client.get("/baseline/rollback")).status_code == 500
        assert failed_pid == pid and (await pool_state()) == (pid, None, 0)
        after = await client.get(uri_a)
        assert after.json()["data"]["version"] == own.json()["data"]["version"]
        request_actor = scopes[uri_b]
        assert (await client.get(uri_b)).status_code == 200
        assert (await client.get(uri_a)).status_code == 404
        assert (await pool_state()) == (pid, None, 0)
        print(
            f"HTTP_POOL pid={pid} reused after unauthorized, success and rollback; no tenant leak"
        )


async def test_worker_dispatch_login_cannot_read_tasks_or_assume_runtime_roles(baseline_tasks):
    """以现有专用 LOGIN 实测 ACL，保留 app_runtime 信任边界原断言。"""
    tenant, task = baseline_tasks[0]
    async with connect_as("worker_dispatch_service") as worker:
        await expect_denied(worker, tenant, "SELECT id FROM public.agent_tasks WHERE id=$1", task)
        for sql in ("SET ROLE app_runtime", "SET ROLE app_migrator"):
            await expect_denied(worker, tenant, sql)

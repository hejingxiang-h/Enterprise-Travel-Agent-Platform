"""真实 PostgreSQL 的 Permit Command 签发和恢复。"""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import asyncpg
import pytest
from test_postgresql_engineering_baseline import (  # noqa: F401
    baseline_tasks,
    connect_as,
    seed_attempt,
)

from app.workers.permit_command_repository import PermitCommandRequest

pytestmark = pytest.mark.anyio
_CTX = "SELECT set_config('app.tenant_id',$1,true)"
_ISSUE = "SELECT * FROM permit_api.issue($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)"
_READ = "SELECT * FROM permit_api.read($1,$2,$3,$4)"


async def issue(conn, request):
    return await conn.fetchrow(_ISSUE, *request.model_dump().values(), request.digest())


@pytest.fixture
async def command_request(baseline_tasks):  # noqa: F811
    tenant, task = baseline_tasks[0]
    async with connect_as("postgres") as db, db.transaction():
        ledger, _ = await seed_attempt(db, tenant, task)
        intent, registry, gateway = await db.fetchrow(
            """SELECT l.operation_id,l.idempotency_key_id,g.gateway_id
               FROM public.worker_side_effects l JOIN public.worker_gateway_leases g
                 ON (l.tenant_id,l.id)=(g.tenant_id,g.ledger_id) WHERE l.tenant_id=$1""",
            tenant,
        )
        await db.execute(
            """UPDATE public.worker_side_effect_attempts
               SET permit_state='CLOSED',closed_at=now(),close_reason='EXPIRED'
               WHERE tenant_id=$1""",
            tenant,
        )
        await db.execute("UPDATE public.worker_side_effects SET version=2 WHERE id=$1", ledger)
        await db.execute("UPDATE public.agent_tasks SET status='RUNNING' WHERE id=$1", task)
        await db.execute(
            """INSERT INTO public.worker_permit_issuer_scopes
               VALUES ($1,'permit_fixture_issuer',$2,$3,gen_random_uuid(),now()+interval '1h')""",
            tenant,
            task,
            gateway,
        )
    return PermitCommandRequest(
        tenant_id=tenant,
        task_id=task,
        ledger_id=ledger,
        intent_id=intent,
        registry_id=registry,
        gateway_id=gateway,
        task_version=1,
        expected_version=2,
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )


async def test_issue_rollback_conflict_and_recover(command_request):
    req = command_request
    async with connect_as("permit_fixture_issuer") as conn:
        tx = conn.transaction()
        await tx.start()
        await conn.execute(_CTX, str(req.tenant_id))
        draft = await issue(conn, req)
        await tx.rollback()
        args = req.tenant_id, req.task_id, req.ledger_id, 2
        async with conn.transaction():
            await conn.execute(_CTX, str(req.tenant_id))
            assert not await conn.fetchrow(_READ, *args)
            for field in (
                "tenant_id",
                "task_id",
                "ledger_id",
                "intent_id",
                "registry_id",
                "gateway_id",
            ):
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    async with conn.transaction():
                        await issue(conn, req.model_copy(update={field: uuid4()}))
            with pytest.raises(asyncpg.SerializationError):
                async with conn.transaction():
                    await issue(conn, req.model_copy(update={"task_version": 99}))
            result = await issue(conn, req)
            assert result["status"] == "ISSUED" and result["applied_generation"] is None
            assert result["permit_id"] != draft["permit_id"]
            assert await issue(conn, req) == result
            with pytest.raises(asyncpg.UniqueViolationError):
                async with conn.transaction():
                    await issue(conn, req.model_copy(update={"task_version": 99}))
        async with conn.transaction():
            await conn.execute(_CTX, str(req.tenant_id))
            assert await conn.fetchrow(_READ, *args) == result
    async with connect_as("baseline_worker") as worker:
        for sql, values in (
            (_READ, args),
            ("INSERT INTO public.worker_permit_commands DEFAULT VALUES", ()),
            ("SET ROLE permit_command_owner", ()),
        ):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await worker.execute(sql, *values)


async def test_two_issuers_wait_and_return_same_permit(command_request):
    req = command_request
    async with (
        connect_as("permit_fixture_issuer") as a,
        connect_as("permit_fixture_issuer") as b,
        connect_as("postgres") as observer,
        b.transaction(),
    ):
        await b.execute(_CTX, str(req.tenant_id))
        pending = None
        try:
            async with a.transaction():
                await a.execute(_CTX, str(req.tenant_id))
                first = await issue(a, req)
                pending = asyncio.create_task(issue(b, req))
                async with asyncio.timeout(1.5):
                    while a.get_server_pid() not in await observer.fetchval(
                        "SELECT pg_blocking_pids($1)", b.get_server_pid()
                    ):
                        await asyncio.sleep(0.01)
            assert await pending == first
            assert (
                await observer.fetchval(
                    "SELECT count(*) FROM public.worker_permit_commands "
                    "WHERE ledger_id=$1 AND expected_version=2",
                    req.ledger_id,
                )
                == 1
            )
            print(
                "Permit issue: PostgreSQL blocking confirmed; one version and one original permit"
            )
        finally:
            if pending and not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)


async def test_auth01_scope_expiring_during_lock_wait_denies_revoke(baseline_tasks):  # noqa: F811
    tenant, _ = baseline_tasks[0]
    principal = uuid4()
    login = f"phase21_{principal.hex}"
    sql = "SELECT authorization_api.manage_recovery_principal($1,$2,$3,1,NULL,true)"
    async with (
        connect_as("postgres") as root,
        connect_as("postgres") as observer,
        connect_as("closure_manager") as manager,
        manager.transaction(),
    ):
        await root.execute(
            """INSERT INTO public.worker_recovery_principals
              (login_name,tenant_id,recovery_id,credential_version,status,expires_at)
              VALUES ($3,$1,$2,1,'ACTIVE',now()+interval '1h')""",
            tenant,
            principal,
            login,
        )
        scope_end = await root.fetchval(
            """INSERT INTO public.worker_authorization_management_scopes
               VALUES ($1,'closure_manager','PRINCIPAL',gen_random_uuid(),now()+interval '1 second')
               RETURNING expires_at""",
            tenant,
        )
        await manager.execute(_CTX, str(tenant))
        action = None
        try:
            async with root.transaction():
                await root.fetchval(
                    "SELECT actor_id FROM public.worker_authorization_management_scopes "
                    "WHERE tenant_id=$1 FOR NO KEY UPDATE",
                    tenant,
                )
                action = asyncio.create_task(manager.execute(sql, tenant, principal, login))
                async with asyncio.timeout(1.8):
                    while root.get_server_pid() not in await observer.fetchval(
                        "SELECT pg_blocking_pids($1)", manager.get_server_pid()
                    ):
                        await asyncio.sleep(0.01)
                    while await observer.fetchval("SELECT clock_timestamp()") < scope_end:
                        await asyncio.sleep(0.01)
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await action
            assert (
                await observer.fetchval(
                    "SELECT status FROM public.worker_recovery_principals WHERE recovery_id=$1",
                    principal,
                )
                == "ACTIVE"
            )
            print("AUTH-01: Principal scope expired while waiting; SQLSTATE 42501, no mutation")
        finally:
            if action and not action.done():
                action.cancel()
                await asyncio.gather(action, return_exceptions=True)


async def test_revoked_gateway_blocks_inflight_issue(command_request):
    req = command_request
    async with (
        connect_as("postgres") as revoker,
        connect_as("postgres") as observer,
        connect_as("permit_fixture_issuer") as issuer,
        issuer.transaction(),
    ):
        await issuer.execute(_CTX, str(req.tenant_id))
        pending = None
        try:
            async with revoker.transaction():
                await revoker.execute(
                    """UPDATE public.worker_gateway_principals
                       SET status='REVOKED',revoked_at=clock_timestamp() WHERE gateway_id=$1""",
                    req.gateway_id,
                )
                pending = asyncio.create_task(issue(issuer, req))
                async with asyncio.timeout(1.5):
                    while revoker.get_server_pid() not in await observer.fetchval(
                        "SELECT pg_blocking_pids($1)", issuer.get_server_pid()
                    ):
                        await asyncio.sleep(0.01)
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await pending
            assert not await observer.fetchval(
                "SELECT 1 FROM public.worker_permit_commands "
                "WHERE ledger_id=$1 AND expected_version=2",
                req.ledger_id,
            )
            print("Gateway revoke won true PostgreSQL row-lock race; no command committed")
        finally:
            if pending and not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)


async def test_permit_catalog_and_legacy_guard(command_request):
    req = command_request
    async with connect_as("app_migrator") as db:
        rows = await db.fetch("""
            SELECT p.proname,p.prosecdef,r.rolcanlogin,r.rolsuper,r.rolbypassrls,
                   EXISTS (SELECT 1 FROM aclexplode(p.proacl) a WHERE a.grantee=0)
            FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner
            WHERE p.pronamespace='permit_api'::regnamespace ORDER BY p.proname
        """)
        assert [row[0] for row in rows] == ["guard_attempt_history", "issue", "read"]
        assert all(tuple(row)[1:] == (True, False, False, False, False) for row in rows)
        columns = await db.fetch("""
            SELECT relrowsecurity,relforcerowsecurity FROM pg_class
            WHERE oid IN ('public.worker_permit_commands'::regclass,
                          'public.worker_permit_issuer_scopes'::regclass)
        """)
        assert [tuple(row) for row in columns] == [(True, True), (True, True)]
        print("PERMIT ACL", [tuple(row) for row in rows])
    async with connect_as("postgres") as db:
        with pytest.raises(asyncpg.CheckViolationError):
            await db.execute(
                "UPDATE public.worker_side_effect_attempts SET legacy_without_command=true "
                "WHERE tenant_id=$1",
                req.tenant_id,
            )

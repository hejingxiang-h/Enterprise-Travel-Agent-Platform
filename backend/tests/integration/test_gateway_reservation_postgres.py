"""真实 PostgreSQL 验证 Gateway 租约及预约写入边界。"""

import asyncio
import os
from uuid import uuid4

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from test_authorization_closure import _unique_login
from test_permit_command_postgres import _CTX, command_request, issue  # noqa: F401
from test_postgresql_engineering_baseline import baseline_tasks, connect_as  # noqa: F401

from app.workers.permit_command_repository import PermitCommandRepository

pytestmark = pytest.mark.anyio
_CLAIM = "SELECT * FROM reservation_api.claim_gateway_lease($1,$2,$3,$4,$5)"
_RESERVE = "SELECT * FROM reservation_api.reserve_attempt($1,$2,$3,$4,$5,$6)"
_RENEW = "SELECT * FROM reservation_api.renew_gateway_lease($1,$2,$3)"


@pytest.fixture
async def gateway_case(command_request):  # noqa: F811
    """旧租约到期后通过受限入口取得新 Fence。"""
    req = command_request
    async with connect_as("postgres") as db, db.transaction():
        login = await _unique_login(db, "gateway_reservation_runtime")
        other = await _unique_login(db, "gateway_reservation_runtime")
        await db.execute(
            """INSERT INTO public.worker_gateway_principals
               (login_name,tenant_id,gateway_id,status,credential_version,expires_at)
               VALUES ($1,$2,$3,'ACTIVE',1,now()+interval '1h')""",
            other,
            req.tenant_id,
            uuid4(),
        )
        await db.execute(
            "UPDATE public.worker_gateway_principals SET login_name=$1 WHERE gateway_id=$2",
            login,
            req.gateway_id,
        )
        await db.execute(
            "UPDATE public.agent_tasks SET lease_until=now()+interval '1h' WHERE id=$1",
            req.task_id,
        )
        await db.execute(
            """UPDATE public.worker_gateway_leases SET acquired_at=now()-interval '2h',
               renewed_at=now()-interval '2h',lease_until=now()-interval '1h' WHERE ledger_id=$1""",
            req.ledger_id,
        )
    async with connect_as("permit_fixture_issuer") as issuer, issuer.transaction():
        await issuer.execute(_CTX, str(req.tenant_id))
        command = await issue(issuer, req)
    args = req.tenant_id, req.task_id, req.ledger_id, command["permit_id"], 0
    return login, other, args


async def _claim(login, args):
    async with connect_as(login) as db, db.transaction():
        await db.execute(_CTX, str(args[0]))
        row = await db.fetchrow(_CLAIM, *args)
        assert row["gateway_fence"] == 2
        return row


async def test_atomic_reservation_commit_and_concurrent_recovery(gateway_case):
    login, _, args = gateway_case
    await _claim(login, args)
    async with (
        connect_as(login) as first,
        connect_as(login) as second,
        connect_as("postgres") as monitor,
        second.transaction(),
    ):
        await second.execute(_CTX, str(args[0]))
        pending = None
        try:
            async with first.transaction():
                await first.execute(_CTX, str(args[0]))
                attempt = await first.fetchrow(_RESERVE, *args, 2)
                pending = asyncio.create_task(second.fetchrow(_RESERVE, *args, 2))
                async with asyncio.timeout(1.5):
                    while first.get_server_pid() not in await monitor.fetchval(
                        "SELECT pg_blocking_pids($1)", second.get_server_pid()
                    ):
                        await asyncio.sleep(0.01)
            assert await pending == attempt
            assert attempt["permit_state"] == "RESERVED"
            assert attempt["generation"] == 2 and attempt["gateway_fence"] == 2
            assert attempt["task_fence"] == 0 and attempt["command_permit_id"] == args[3]
            assert tuple(
                await monitor.fetchrow(
                    "SELECT effect_status,version,current_generation "
                    "FROM public.worker_side_effects WHERE id=$1",
                    args[2],
                )
            ) == ("PENDING", 3, 2)
            assert tuple(
                await monitor.fetchrow(
                    "SELECT status,applied_sequence,applied_generation "
                    "FROM public.worker_permit_commands WHERE permit_id=$1",
                    args[3],
                )
            ) == ("APPLIED", 3, 2)
            assert tuple(
                await monitor.fetchrow(
                    "SELECT event_type,previous_status,new_status "
                    "FROM public.worker_side_effect_events "
                    "WHERE ledger_id=$1 AND sequence=3",
                    args[2],
                )
            ) == ("ATTEMPT_RESERVED", "PENDING", "PENDING")
            print("Real blocked reservation replay returned the committed permit/generation")
        finally:
            if pending and not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)


async def test_identity_and_fences(gateway_case):
    login, other, args = gateway_case
    await _claim(login, args)
    async with connect_as(other) as db, db.transaction():
        await db.execute(_CTX, str(args[0]))
        for call, values in ((_CLAIM, args), (_RESERVE, (*args, 2))):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                async with db.transaction():
                    await db.fetchval(call, *values)
    async with connect_as(login) as db, db.transaction():
        await db.execute(_CTX, str(args[0]))
        assert (await db.fetchrow(_RENEW, args[0], args[2], 2))["gateway_fence"] == 2
        for candidate, fence in ((args, 1), ((*args[:4], 9), 2)):
            with pytest.raises(asyncpg.ObjectNotInPrerequisiteStateError):
                async with db.transaction():
                    await db.fetchval(_RESERVE, *candidate, fence)
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            async with db.transaction():
                await db.fetchval(_RESERVE, args[0], uuid4(), *args[2:], 2)
    async with connect_as("baseline_worker") as db:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await db.fetchval(_RESERVE, *args, 2)


@pytest.mark.parametrize(
    ("table", "operation"),
    [
        ("worker_side_effects", "UPDATE"),
        ("worker_side_effect_attempts", "INSERT"),
        ("worker_side_effect_events", "INSERT"),
        ("worker_permit_commands", "UPDATE"),
    ],
)
async def test_write_failure_rolls_back_entire_reservation(gateway_case, table, operation):
    login, _, args = gateway_case
    before = await _claim(login, args)
    async with connect_as("postgres") as db:
        await db.execute("""
            CREATE FUNCTION public.reservation_test_abort() RETURNS trigger
            LANGUAGE plpgsql AS $body$
            BEGIN RAISE check_violation USING MESSAGE='Isolated reservation fault'; END
            $body$
        """)
        try:
            await db.execute(
                f"CREATE TRIGGER reservation_test_abort BEFORE {operation} ON public.{table} "
                "FOR EACH ROW EXECUTE FUNCTION public.reservation_test_abort()"
            )
            async with connect_as(login) as caller:
                with pytest.raises(asyncpg.CheckViolationError, match="Isolated reservation fault"):
                    async with caller.transaction():
                        await caller.execute(_CTX, str(args[0]))
                        await caller.fetchval(_RESERVE, *args, 2)
            assert (
                await db.fetchval(
                    "SELECT version FROM public.worker_side_effects WHERE id=$1",
                    args[2],
                )
                == 2
            )
            assert (
                await db.fetchval(
                    "SELECT status FROM public.worker_permit_commands WHERE permit_id=$1",
                    args[3],
                )
                == "ISSUED"
            )
            assert not await db.fetchval(
                "SELECT 1 FROM public.worker_side_effect_attempts WHERE permit_id=$1",
                args[3],
            )
            assert not await db.fetchval(
                "SELECT 1 FROM public.worker_side_effect_events WHERE ledger_id=$1",
                args[2],
            )
            assert (
                await db.fetchrow(
                    "SELECT * FROM public.worker_gateway_leases WHERE ledger_id=$1",
                    args[2],
                )
                == before
            )
            print(f"Injected {table} {operation}; no partial reservation")
        finally:
            await db.execute("DROP FUNCTION public.reservation_test_abort() CASCADE")


async def test_permit_repository_async_session_and_gateway_scope(command_request):  # noqa: F811
    req = command_request
    async with connect_as("postgres") as db, db.transaction():
        other_gateway = uuid4()
        other_issuer = await _unique_login(db, "permit_command_issuer")
        await db.execute(
            """INSERT INTO public.worker_gateway_principals
               (login_name,tenant_id,gateway_id,status,credential_version,expires_at)
               VALUES ($1,$2,$3,'ACTIVE',1,now()+interval '1h')""",
            f"scope_{other_gateway.hex}",
            req.tenant_id,
            other_gateway,
        )
        await db.execute(
            """INSERT INTO public.worker_permit_issuer_scopes
               SELECT tenant_id,$2,task_id,$3,actor_id,expires_at
               FROM public.worker_permit_issuer_scopes WHERE tenant_id=$1""",
            req.tenant_id,
            other_issuer,
            other_gateway,
        )
    url = make_url(os.environ["TASK_KERNEL_TEST_MIGRATION_URL"]).set(
        username="permit_fixture_issuer"
    )
    engine = create_async_engine(url)
    args = req.tenant_id, req.task_id, req.ledger_id, req.expected_version
    try:
        async with AsyncSession(engine) as session:
            await session.execute(
                text("SELECT set_config('app.tenant_id',:tenant,true)"),
                {"tenant": str(req.tenant_id)},
            )
            repo = PermitCommandRepository(session)
            draft = await repo.issue(req)
            assert draft.status == "ISSUED" and await repo.read(*args) == draft
            await session.rollback()
            await session.execute(
                text("SELECT set_config('app.tenant_id',:tenant,true)"),
                {"tenant": str(req.tenant_id)},
            )
            assert await repo.read(*args) is None
            committed = await repo.issue(req)
            assert committed.permit_id != draft.permit_id
            await session.commit()
        async with connect_as(other_issuer) as db, db.transaction():
            await db.execute(_CTX, str(req.tenant_id))
            assert await db.fetchrow("SELECT * FROM permit_api.read($1,$2,$3,$4)", *args) is None
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        ("UPDATE public.agent_tasks SET cancel_requested=true WHERE id=$1", "eligible"),
        ("UPDATE public.agent_tasks SET deadline=now()-interval '1m' WHERE id=$1", "eligible"),
        ("UPDATE public.agent_tasks SET status='PAUSED' WHERE id=$1", "eligible"),
        ("UPDATE public.agent_tasks SET fence=1 WHERE id=$1", "eligible"),
        ("UPDATE public.agent_tasks SET version=2 WHERE id=$1", "binding"),
    ],
)
async def test_task_changes_after_lease_are_rechecked(gateway_case, mutation, message):
    login, _, args = gateway_case
    await _claim(login, args)
    async with connect_as("postgres") as admin:
        await admin.execute(mutation, args[1])
    async with connect_as(login) as db:
        async with db.transaction():
            await db.execute(_CTX, str(args[0]))
            with pytest.raises(asyncpg.PostgresError, match=message):
                await db.fetchval(_RESERVE, *args, 2)


async def test_task_holder_blocks_reservation_until_lock_timeout(gateway_case):
    login, _, args = gateway_case
    await _claim(login, args)
    async with (
        connect_as("postgres") as holder,
        connect_as("postgres") as observer,
        connect_as(login) as caller,
        holder.transaction(),
        caller.transaction(),
    ):
        await holder.fetchval("SELECT id FROM public.agent_tasks WHERE id=$1 FOR UPDATE", args[1])
        await caller.execute(_CTX, str(args[0]))
        pending = asyncio.create_task(caller.fetchval(_RESERVE, *args, 2))
        try:
            async with asyncio.timeout(1.5):
                while holder.get_server_pid() not in await observer.fetchval(
                    "SELECT pg_blocking_pids($1)", caller.get_server_pid()
                ):
                    await asyncio.sleep(0.01)
            with pytest.raises(asyncpg.LockNotAvailableError):
                await pending
            assert (
                await observer.fetchval(
                    "SELECT status FROM public.worker_permit_commands WHERE permit_id=$1",
                    args[3],
                )
                == "ISSUED"
            )
            print("Reservation lock_timeout=55P03 after confirmed PostgreSQL blocker")
        finally:
            if not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.parametrize(
    ("mutation", "argument"),
    [
        (
            "UPDATE public.worker_gateway_principals SET status='REVOKED',revoked_at=now() "
            "WHERE login_name=$1",
            "login",
        ),
        ("UPDATE public.agent_tasks SET cancel_requested=true WHERE id=$1", "task"),
        ("UPDATE public.agent_tasks SET fence=fence+1 WHERE id=$1", "task"),
        ("UPDATE public.worker_side_effects SET version=version+1 WHERE id=$1", "ledger"),
    ],
)
async def test_reservation_rechecks_winning_mutation(gateway_case, mutation, argument):
    login, _, args = gateway_case
    await _claim(login, args)
    async with (
        connect_as("postgres") as a,
        connect_as("postgres") as observer,
        connect_as(login) as b,
        b.transaction(),
    ):
        await b.execute(_CTX, str(args[0]))
        pending = None
        try:
            async with a.transaction():
                await a.execute(
                    mutation, {"login": login, "task": args[1], "ledger": args[2]}[argument]
                )
                pending = asyncio.create_task(b.fetchval(_RESERVE, *args, 2))
                await _wait_for_block(observer, a, b)
            with pytest.raises(
                (asyncpg.InsufficientPrivilegeError, asyncpg.ObjectNotInPrerequisiteStateError)
            ):
                await pending
            assert (
                await observer.fetchval(
                    "SELECT status FROM public.worker_permit_commands WHERE permit_id=$1",
                    args[3],
                )
                == "ISSUED"
            )
        finally:
            if pending and not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)


async def _wait_for_block(observer, holder, contender):
    async with asyncio.timeout(1.5):
        while holder.get_server_pid() not in await observer.fetchval(
            "SELECT pg_blocking_pids($1)", contender.get_server_pid()
        ):
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("takeover", [False, True])
async def test_lease_write_competes_with_reservation(gateway_case, takeover):
    login, _, args = gateway_case
    await _claim(login, args)
    if takeover:
        async with connect_as("postgres") as db:
            await db.execute(
                """UPDATE public.worker_gateway_leases SET acquired_at=now()-interval '2h',
                   renewed_at=now()-interval '2h',lease_until=now()-interval '1h'
                   WHERE ledger_id=$1""",
                args[2],
            )
    async with (
        connect_as(login) as a,
        connect_as(login) as b,
        connect_as("postgres") as observer,
        b.transaction(),
    ):
        await b.execute(_CTX, str(args[0]))
        pending = None
        try:
            async with a.transaction():
                await a.execute(_CTX, str(args[0]))
                lease = await (
                    a.fetchrow(_CLAIM, *args)
                    if takeover
                    else a.fetchrow(_RENEW, args[0], args[2], 2)
                )
                assert lease["gateway_fence"] == (3 if takeover else 2)
                pending = asyncio.create_task(b.fetchrow(_RESERVE, *args, 2))
                await _wait_for_block(observer, a, b)
            if takeover:
                with pytest.raises(asyncpg.ObjectNotInPrerequisiteStateError):
                    await pending
            else:
                assert (await pending)["gateway_fence"] == 2
        finally:
            if pending and not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.parametrize(
    ("table", "mutation", "identifier"),
    [
        (
            "worker_gateway_principals",
            "created_at=now()-interval '2h',expires_at=now()-interval '1h'",
            "login_name",
        ),
        (
            "worker_gateway_leases",
            "acquired_at=now()-interval '2h',renewed_at=now()-interval '2h',"
            "lease_until=now()-interval '1h'",
            "ledger_id",
        ),
        (
            "worker_permit_commands",
            "issued_at=now()-interval '2h',expires_at=now()-interval '1h'",
            "permit_id",
        ),
        ("worker_permit_commands", "status='SUPERSEDED',resolved_at=now()", "permit_id"),
        ("worker_permit_commands", "request_digest=sha256('wrong'::bytea)", "permit_id"),
    ],
)
async def test_changed_gateway_lease_or_command_denies_reservation(
    gateway_case, table, mutation, identifier
):
    login, _, args = gateway_case
    await _claim(login, args)
    async with connect_as("postgres") as db:
        await db.execute(
            f"UPDATE public.{table} SET {mutation} WHERE {identifier}=$1",
            {"login_name": login, "ledger_id": args[2], "permit_id": args[3]}[identifier],
        )
    async with connect_as(login) as db, db.transaction():
        await db.execute(_CTX, str(args[0]))
        with pytest.raises(
            (asyncpg.InsufficientPrivilegeError, asyncpg.ObjectNotInPrerequisiteStateError)
        ):
            await db.fetchval(_RESERVE, *args, 2)

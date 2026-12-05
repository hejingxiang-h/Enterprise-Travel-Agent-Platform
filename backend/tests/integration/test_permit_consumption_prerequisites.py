"""4.2 独立前置证据，使用真实 Gateway LOGIN，不开放消费权限。"""

import asyncio
import os

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from test_gateway_reservation_postgres import gateway_case  # noqa: F401
from test_permit_command_postgres import command_request  # noqa: F401
from test_postgresql_engineering_baseline import baseline_tasks, connect_as  # noqa: F401

from app.workers.gateway_reservation_repository import (
    GatewayReservationRepository,
    ReservationTarget,
)

pytestmark = pytest.mark.anyio


async def test_real_gateway_repository_and_expired_attempt(gateway_case):  # noqa: F811
    """续租保持原 Attempt 截止；应用事务回滚不留下预约。"""
    login, _, args = gateway_case
    tenant, task, ledger, permit, task_fence = args
    target = ReservationTarget(
        tenant_id=tenant, task_id=task, ledger_id=ledger, permit_id=permit, task_fence=task_fence
    )
    url = make_url(os.environ["TASK_KERNEL_TEST_MIGRATION_URL"]).set(username=login)
    engine = create_async_engine(url)
    context = text("SELECT set_config('app.tenant_id',:tenant,true)")
    try:
        async with AsyncSession(engine) as session:
            repo = GatewayReservationRepository(session)
            async with session.begin():
                await session.execute(context, {"tenant": str(tenant)})
                lease = await repo.claim(target)
                assert lease.gateway_fence == 2
                assert (await repo.renew(tenant, ledger, 2)).gateway_fence == 2
            aborted = await session.begin()
            await session.execute(context, {"tenant": str(tenant)})
            assert (await repo.reserve(target, 2)).permit_id == permit
            await aborted.rollback()
            async with connect_as("postgres") as observer:
                assert (
                    await observer.fetchval(
                        "SELECT status FROM public.worker_permit_commands WHERE permit_id=$1",
                        permit,
                    )
                    == "ISSUED"
                )
            async with session.begin():
                await session.execute(context, {"tenant": str(tenant)})
                committed = await repo.reserve(target, 2)
            async with connect_as("postgres") as admin:
                cutoff = await admin.fetchval(
                    """UPDATE public.worker_side_effect_attempts SET
                       reserved_at=now()-interval '2 minutes',lease_until=now()-interval '1 minute'
                       WHERE permit_id=$1 RETURNING lease_until""",
                    permit,
                )
            async with session.begin():
                await session.execute(context, {"tenant": str(tenant)})
                renewed = await repo.renew(tenant, ledger, 2)
                replay = await repo.reserve(target, 2)
                assert replay.permit_id == committed.permit_id
                assert replay.generation == committed.generation
                assert replay.lease_until == cutoff < renewed.lease_until
                assert replay.permit_state == "RESERVED"
            print(
                "RESERVE-02/03/06: real repo, rollback and expired replay; renew did not revive it"
            )
    finally:
        await engine.dispose()


@pytest.mark.parametrize("mode", ["KEY SHARE", "SHARE"])
async def test_outbox_status_lock_modes(baseline_tasks, mode):  # noqa: F811
    """维护登录只在临时库测行锁语义，普通角色权限不因此扩大。"""
    tenant, task = baseline_tasks[0]
    async with (
        connect_as("postgres") as holder,
        connect_as("postgres") as writer,
        connect_as("postgres") as observer,
        holder.transaction(),
    ):
        event = await holder.fetchval(
            f"SELECT id FROM public.outbox_events WHERE tenant_id=$1 AND task_id=$2 "
            f"AND status='PUBLISHED' FOR {mode}",
            tenant,
            task,
        )
        assert event is not None
        write_test = writer.transaction()
        await write_test.start()
        try:
            await writer.execute("SET LOCAL lock_timeout='2s'")
            mutate = """UPDATE public.outbox_events SET status='PENDING',published_at=NULL
                        WHERE tenant_id=$1 AND id=$2 RETURNING status"""
            if mode == "KEY SHARE":
                assert await writer.fetchval(mutate, tenant, event) == "PENDING"
            else:
                pending = asyncio.create_task(writer.fetchval(mutate, tenant, event))
                try:
                    async with asyncio.timeout(1.5):
                        while holder.get_server_pid() not in await observer.fetchval(
                            "SELECT pg_blocking_pids($1)", writer.get_server_pid()
                        ):
                            await asyncio.sleep(0.01)
                    with pytest.raises(asyncpg.LockNotAvailableError):
                        await pending
                finally:
                    if not pending.done():
                        pending.cancel()
                        await asyncio.gather(pending, return_exceptions=True)
        finally:
            # Relay 回归遍历同一个隔离库，测试的 PENDING 行不能提交给派发扫描。
            await write_test.rollback()
        assert (
            await observer.fetchval(
                "SELECT status FROM public.outbox_events WHERE tenant_id=$1 AND id=$2",
                tenant,
                event,
            )
            == "PUBLISHED"
        )
        print(f"RESERVE-04: FOR {mode}, UPDATE blocked={mode == 'SHARE'}")


@pytest.mark.parametrize(
    ("sql", "key"),
    [
        ("UPDATE public.agent_tasks SET cancel_requested=true WHERE id=$1", "task"),
        ("UPDATE public.agent_tasks SET fence=fence+1 WHERE id=$1", "task"),
        (
            "UPDATE public.worker_permit_commands SET issued_at=now()-interval '2 minutes', "
            "expires_at=now()-interval '1 minute' WHERE permit_id=$1",
            "permit",
        ),
    ],
)
async def test_renewal_does_not_modify_business_eligibility(gateway_case, sql, key):  # noqa: F811
    login, _, args = gateway_case
    tenant, task, ledger, permit, task_fence = args
    target = ReservationTarget(
        tenant_id=tenant, task_id=task, ledger_id=ledger, permit_id=permit, task_fence=task_fence
    )
    engine = create_async_engine(
        make_url(os.environ["TASK_KERNEL_TEST_MIGRATION_URL"]).set(username=login)
    )
    context = text("SELECT set_config('app.tenant_id',:tenant,true)")
    try:
        async with AsyncSession(engine) as session:
            repo = GatewayReservationRepository(session)
            async with session.begin():
                await session.execute(context, {"tenant": str(tenant)})
                lease = await repo.claim(target)
                reserved = await repo.reserve(target, lease.gateway_fence)
            async with connect_as("postgres") as db:
                await db.execute(sql, {"task": task, "permit": permit}[key])
            async with session.begin():
                await session.execute(context, {"tenant": str(tenant)})
                assert (await repo.renew(tenant, ledger, lease.gateway_fence)).gateway_fence == 2
                assert await repo.reserve(target, lease.gateway_fence) == reserved
            async with connect_as("postgres") as db:
                assert (
                    await db.fetchval(
                        "SELECT effect_status FROM public.worker_side_effects WHERE id=$1", ledger
                    )
                    == "PENDING"
                )
                assert (
                    await db.fetchval(
                        """SELECT count(*) FROM public.worker_side_effect_events WHERE ledger_id=$1
                       AND event_type='ATTEMPT_AUTHORIZED'""",
                        ledger,
                    )
                    == 0
                )
    finally:
        await engine.dispose()

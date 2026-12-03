"""真实 PostgreSQL 验证过期 Relay 与接管者竞争失败回写。"""

import asyncio
import os

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from test_task_kernel_postgres import creation, kernel  # noqa: F401

from app.harness.relay_repository import RelayRepository
from app.harness.task_manager import TaskManager

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("order", ["old-first", "new-first", "contended"])
async def test_expired_relay_cannot_overwrite_new_failure(kernel, order):  # noqa: F811
    url = os.getenv("TASK_KERNEL_TEST_RELAY_URL")
    if not url:
        pytest.skip("requires isolated PostgreSQL Relay login")
    _, database, provisioner, (fixture, _) = kernel
    async with database.session() as session:
        task = (await TaskManager(session, fixture[0]).create(creation(fixture))).task
    engine = create_async_engine(url, pool_size=4, max_overflow=0, hide_parameters=True)
    repository = RelayRepository(engine)
    sql = text(
        "SELECT relay_api.finalize_publish(:tenant,:event,:token,:worker,:attempt,"
        ":result,:error,false)"
    )
    try:
        old = next(
            c
            for c in await repository.claim("race-a", 16)
            if c.payload["aggregate_id"] == str(task.id)
        )
        previous = await repository.reserve(old, "race-a")
        assert previous and await repository.start(old, "race-a", previous)
        key = {"event": old.event_id, "tenant": old.tenant_id}
        async with provisioner.begin() as conn:
            await conn.execute(text("SET LOCAL ROLE relay_function_owner"))
            await conn.execute(
                text("UPDATE outbox_events SET claim_until=clock_timestamp() WHERE id=:event"),
                key,
            )
        # A 仍在运行，但数据库时钟已将它隔离。此时 B 尚未取得新代。
        assert not await repository.finalize(
            old, "race-a", previous, "PUBLISH_UNKNOWN", "PUBLISH_TIMEOUT"
        )
        assert not await repository.start(old, "race-a", previous)
        new = next(c for c in await repository.claim("race-b", 16) if c.event_id == old.event_id)
        assert new.recovered and new.claim_token != old.claim_token and new.payload == old.payload
        replacement = await repository.reserve(new, "race-b")
        assert replacement and await repository.start(new, "race-b", replacement)

        gate = asyncio.Event()
        registered: asyncio.Queue[int] = asyncio.Queue()
        finished = {"race-a": asyncio.Event(), "race-b": asyncio.Event()}

        async def failing(claim, worker, attempt, result, code):
            async with engine.begin() as conn:
                pid = await conn.scalar(text("SELECT pg_backend_pid()"))
                registered.put_nowait(pid)
                await gate.wait()
                if order == "old-first" and worker == "race-b":
                    await finished["race-a"].wait()
                if order == "new-first" and worker == "race-a":
                    await finished["race-b"].wait()
                value = await conn.scalar(
                    sql,
                    {
                        **key,
                        "token": claim.claim_token,
                        "worker": worker,
                        "attempt": attempt,
                        "result": result,
                        "error": code,
                    },
                )
            finished[worker].set()
            return value

        async with asyncio.timeout(12), asyncio.TaskGroup() as group:
            # 真正并发分支先持有行锁，并通过数据库目录确认两条 SQL 均已进入锁等待。
            async with provisioner.begin() as blocker:
                if order == "contended":
                    await blocker.execute(text("SET LOCAL ROLE relay_function_owner"))
                    await blocker.execute(
                        text("SELECT id FROM outbox_events WHERE id=:event FOR UPDATE"), key
                    )
                a = group.create_task(
                    failing(old, "race-a", previous, "PUBLISH_UNKNOWN", "PUBLISH_TIMEOUT")
                )
                b = group.create_task(
                    failing(new, "race-b", replacement, "FAILED_CONFIRMED", "BROKER_AUTH_FAILED")
                )
                pids = [await registered.get(), await registered.get()]
                gate.set()
                if order == "contended":
                    while True:
                        count = await blocker.scalar(
                            text(
                                "SELECT count(*) FROM unnest(CAST(:pids AS integer[])) p(pid) "
                                "WHERE cardinality(pg_blocking_pids(p.pid)) > 0"
                            ),
                            {"pids": pids},
                        )
                        if count == 2:
                            break
                        await asyncio.sleep(0)
        assert (a.result(), b.result()) == (False, True)
        assert not await repository.finalize(
            old, "race-a", previous, "PUBLISH_UNKNOWN", "PUBLISH_TIMEOUT"
        )
        assert await repository.finalize(
            new, "race-b", replacement, "FAILED_CONFIRMED", "BROKER_AUTH_FAILED"
        )
        async with provisioner.begin() as conn:
            await conn.execute(text("SET LOCAL ROLE relay_function_owner"))
            event = await conn.execute(
                text(
                    "SELECT id,status,claim_token,claimed_by,claim_until,publish_attempts "
                    "FROM outbox_events WHERE id=:event FOR UPDATE NOWAIT"
                ),
                key,
            )
            assert event.one() == (old.event_id, "PENDING", None, None, None, 2)
            attempts = await conn.execute(
                text(
                    "SELECT attempt_id,claim_token,status,publish_result,error_code,budget_state,"
                    "budget_cycle,confirm_retry_count FROM outbox_publish_attempts "
                    "WHERE event_id=:event ORDER BY attempt_no FOR UPDATE NOWAIT"
                ),
                key,
            )
            assert attempts.all() == [
                (
                    previous,
                    old.claim_token,
                    "FINALIZED",
                    "PUBLISH_UNKNOWN",
                    "CLAIM_EXPIRED",
                    "SPENT",
                    0,
                    0,
                ),
                (
                    replacement,
                    new.claim_token,
                    "FINALIZED",
                    "FAILED_CONFIRMED",
                    "BROKER_AUTH_FAILED",
                    "RELEASED",
                    0,
                    0,
                ),
            ]
        assert engine.pool.checkedout() == 0
        print(f"Lease failure race order={order} event_id={old.event_id}: A=false B=true")
    finally:
        await engine.dispose()

"""真实 PostgreSQL 查询连接中断、失效池恢复和旧代拒绝。"""

import asyncio
import os
from datetime import timedelta
from time import monotonic

import pytest
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import create_async_engine
from test_task_kernel_postgres import creation, kernel  # noqa: F401

from app.harness.relay_publisher import EventMessage, Publisher, PublishResult
from app.harness.relay_repository import RelayRepository
from app.harness.task_manager import TaskManager

pytestmark = pytest.mark.anyio


async def test_relay_reconnect_before_claim_and_after_claim(kernel):  # noqa: F811
    url = os.getenv("TASK_KERNEL_TEST_RELAY_URL")
    broker = os.getenv("RELAY_TEST_BROKER_URL")
    if not url or not broker:
        pytest.skip("requires isolated PostgreSQL and Redis")
    _, database, provisioner, (fixture, _) = kernel
    async with database.session() as session:
        task = (await TaskManager(session, fixture[0]).create(creation(fixture))).task
    engine = create_async_engine(url, pool_size=1, max_overflow=0, hide_parameters=True)
    killer = create_async_engine(url, hide_parameters=True)
    repository = RelayRepository(engine)
    queue = "travel.harness.relay_test"

    async def break_idle_connection():
        # 精确终止该用例的一条 Relay 后端连接，其他会话和库不受影响。
        async with engine.connect() as connection:
            pid = await connection.scalar(text("SELECT pg_backend_pid()"))
        async with killer.connect() as connection:
            assert await connection.scalar(
                text("SELECT pg_terminate_backend(:pid,1000)"),
                {
                    "pid": pid,
                },
            )

    try:
        await break_idle_connection()
        with pytest.raises(DBAPIError):
            await repository.claim("interrupted", 16)
        claims = await repository.claim("interrupted", 16)
        claim = next(c for c in claims if c.payload["aggregate_id"] == str(task.id))
        await break_idle_connection()
        with pytest.raises(DBAPIError):
            await repository.reserve(claim, "interrupted")
        attempt = await repository.reserve(claim, "interrupted")
        assert attempt is not None
        async with Publisher(SecretStr(broker)).prepare(
            EventMessage.model_validate(claim.payload)
        ) as prepared:
            assert prepared is not None and await repository.start(claim, "interrupted", attempt)
            assert await prepared.send() == (PublishResult.PUBLISHED, None)
        await break_idle_connection()
        with pytest.raises(DBAPIError):
            await repository.finalize(claim, "interrupted", attempt, "PUBLISHED", None)

        # 模拟数据库恢复已经晚于租约。测试只调整数据库时钟下对应事件的截止值。
        async with provisioner.begin() as connection:
            await connection.execute(text("SET LOCAL ROLE relay_function_owner"))
            await connection.execute(
                text("UPDATE outbox_events SET claim_until=clock_timestamp() WHERE id=:event"),
                {"event": claim.event_id},
            )
        claims = await repository.claim("new-generation", 16)
        replacement = next(c for c in claims if c.event_id == claim.event_id)
        assert replacement.recovered and replacement.claim_token != claim.claim_token
        assert not await repository.finalize(claim, "interrupted", attempt, "PUBLISHED", None)
        assert not await repository.start(claim, "interrupted", attempt)
        new_attempt = await repository.reserve(replacement, "new-generation")
        assert new_attempt and await repository.start(replacement, "new-generation", new_attempt)
        competing_old = RelayRepository(killer)
        assert await asyncio.gather(
            competing_old.finalize(claim, "interrupted", attempt, "PUBLISHED", None),
            competing_old.finalize(
                claim, "interrupted", attempt, "PUBLISH_UNKNOWN", "PUBLISH_TIMEOUT"
            ),
            repository.finalize(replacement, "new-generation", new_attempt, "PUBLISHED", None),
        ) == [False, False, True]
        async with provisioner.begin() as connection:
            await connection.execute(text("SET LOCAL ROLE relay_function_owner"))
            for margin in (timedelta(0), timedelta(seconds=10)):
                boundary = await connection.execute(
                    text(
                        "WITH frozen AS (SELECT clock_timestamp() AS ts) "
                        "SELECT relay_api.lease_allows(ts+CAST(:margin AS interval),"
                        " ts+delta*interval '1 ms',CAST(:margin AS interval)) "
                        "FROM frozen CROSS JOIN (VALUES (-1),(0),(1)) AS timing(delta) "
                        "ORDER BY delta"
                    ),
                    {"margin": margin},
                )
                assert list(boundary.scalars()) == [True, False, False]
            assert (
                await connection.scalar(
                    text(
                        "SELECT publish_result FROM outbox_publish_attempts "
                        "WHERE attempt_id=:attempt"
                    ),
                    {"attempt": attempt},
                )
                == "PUBLISH_UNKNOWN"
            )
        assert engine.pool.checkedout() == 0
        async with Redis.from_url(broker) as redis:
            assert await redis.llen(queue) == 1
    finally:
        async with Redis.from_url(broker) as redis:
            await redis.delete(queue)
        await engine.dispose()
        await killer.dispose()


async def test_single_batch_pool_faults_at_three_boundaries(kernel):  # noqa: F811
    url = os.getenv("TASK_KERNEL_TEST_RELAY_URL")
    broker = os.getenv("RELAY_TEST_BROKER_URL")
    if not url or not broker:
        pytest.skip("requires isolated PostgreSQL and Redis")
    _, database, _, (fixture, _) = kernel
    async with database.session() as session:
        tasks = [
            (await TaskManager(session, fixture[0]).create(creation(fixture))).task
            for _ in range(3)
        ]
    engine = create_async_engine(
        url, pool_size=1, max_overflow=0, pool_timeout=0.15, hide_parameters=True
    )
    killer = create_async_engine(url, hide_parameters=True)
    repo = RelayRepository(engine)
    queue = "travel.harness.relay_test"
    try:
        batch = {c.payload["aggregate_id"]: c for c in await repo.claim("pool-batch", 16)}
        a, b, c = [batch[str(task.id)] for task in tasks]
        assert engine.pool.checkedout() == 0
        pool_timeouts = 0
        async with engine.connect() as held:
            assert engine.pool.checkedout() == 1
            a_waiter = asyncio.create_task(repo.reserve(a, "pool-batch"))
            with pytest.raises(PoolTimeout):
                await a_waiter
            pool_timeouts += 1
            pid = await held.scalar(text("SELECT pg_backend_pid()"))
        async with killer.connect() as connection:
            assert await connection.scalar(
                text("SELECT pg_terminate_backend(:pid,1000)"), {"pid": pid}
            )
        with pytest.raises(DBAPIError):
            await repo.reserve(b, "pool-batch")
        start_recovery = monotonic()
        assert await repo.reserve(b, "pool-batch") is not None
        recovery_seconds = monotonic() - start_recovery
        attempt = await repo.reserve(c, "pool-batch")
        assert attempt is not None
        async with Publisher(SecretStr(broker)).prepare(
            EventMessage.model_validate(c.payload)
        ) as prepared:
            assert prepared is not None and await repo.start(c, "pool-batch", attempt)
            assert await prepared.send() == (PublishResult.PUBLISHED, None)
        async with engine.connect():
            with pytest.raises(PoolTimeout):
                await repo.finalize(c, "pool-batch", attempt, "PUBLISHED", None)
            pool_timeouts += 1
        assert await repo.finalize(c, "pool-batch", attempt, "PUBLISHED", None, retry=True)
        assert await repo.reserve(a, "pool-batch") is not None
        assert not await repo.start(c, "pool-batch", attempt)
        assert engine.pool.checkedout() == 0
        async with Redis.from_url(broker) as redis:
            assert await redis.llen(queue) == 1
        print(
            f"Relay pool fixture max=1 active_while_held=1 waiting_per_probe=1 "
            f"timeout_count={pool_timeouts} active_after=0 recovery_seconds={recovery_seconds:.3f}"
        )
    finally:
        async with Redis.from_url(broker) as redis:
            await redis.delete(queue)
        await engine.dispose()
        await killer.dispose()

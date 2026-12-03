"""在真实事件跨 Broker 边界后停止并恢复验收 Redis 容器。"""

import asyncio
import json
import os
import re

import pytest
from pydantic import SecretStr
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from test_relay_publisher_redis import withheld_publish_reply
from test_task_kernel_postgres import creation, kernel  # noqa: F401

from app.harness.relay_breaker import RelayBreaker
from app.harness.relay_publisher import Publisher
from app.harness.relay_repository import RelayRepository
from app.harness.relay_runner import RelayRunner
from app.harness.task_manager import TaskManager

pytestmark = pytest.mark.anyio


async def docker_action(*args):
    """外部命令仅操作验收脚本创建的隔离容器。"""
    child = await asyncio.create_subprocess_exec(
        "docker", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    output, _ = await asyncio.wait_for(child.communicate(), timeout=20)
    assert child.returncode == 0
    return output.decode().strip()


async def test_live_redis_stop_breaks_dispatch_and_recovers(kernel):  # noqa: F811
    url = os.getenv("TASK_KERNEL_TEST_RELAY_URL")
    broker_url = os.getenv("RELAY_TEST_BROKER_URL")
    container = os.getenv("RELAY_TEST_REDIS_CONTAINER")
    if not url or not broker_url or not container:
        pytest.skip("requires isolated PostgreSQL and restartable Redis container")
    assert re.fullmatch(r"travel-relay-schema-[a-f0-9]{8}-redis", container)
    _, database, provisioner, (fixture, _) = kernel
    async with database.session() as session:
        tasks = [
            (await TaskManager(session, fixture[0]).create(creation(fixture))).task
            for _ in range(3)
        ]
    engine = create_async_engine(url, hide_parameters=True)
    queue = "travel.harness.relay_test"
    clock = 0.0
    try:
        async with Redis.from_url(broker_url, socket_connect_timeout=1) as redis:
            async with withheld_publish_reply(broker_url) as (proxy, crossed):
                runner = RelayRunner(
                    RelayRepository(engine), Publisher(SecretStr(proxy)), redis, "broker-stop", 1
                )
                runner.breaker = RelayBreaker(clock=lambda: clock)
                async with asyncio.TaskGroup() as group:
                    first = group.create_task(runner.tick())
                    await asyncio.wait_for(crossed.wait(), 15)
                    async with asyncio.timeout(2):
                        while not (rows_before := await redis.lrange(queue, 0, -1)):
                            await asyncio.sleep(0.02)
                    assert len(rows_before) == 1
                    first_id = json.loads(rows_before[0])["headers"]["id"]
                    await docker_action("stop", "-t", "0", container)
                assert first.result() == 1
            assert await docker_action("inspect", "-f", "{{.State.Running}}", container) == "false"
            assert runner.breaker.is_open and await runner.tick() == 0
            async with provisioner.begin() as connection:
                await connection.execute(text("SET LOCAL ROLE relay_function_owner"))
                rows = (
                    await connection.execute(
                        text(
                            "SELECT e.id,e.status,e.claim_token,a.status,a.publish_result "
                            "FROM outbox_events e LEFT JOIN outbox_publish_attempts a "
                            "ON a.tenant_id=e.tenant_id AND a.event_id=e.id "
                            "WHERE e.aggregate_id=ANY(:tasks)"
                        ),
                        {"tasks": [task.id for task in tasks]},
                    )
                ).all()
                assert len(rows) == 3
                assert all(r[1:3] == ("PENDING", None) for r in rows)
                first_row = next(r for r in rows if str(r.id) == first_id)
                assert first_row[3:] == ("FINALIZED", "PUBLISH_UNKNOWN")
                assert sum(r[3] is None for r in rows) == 2
                await connection.execute(
                    text("UPDATE outbox_events SET available_at=clock_timestamp() WHERE id=:event"),
                    {"event": first_row.id},
                )
            await docker_action("start", container)
            assert await docker_action("inspect", "-f", "{{.State.Running}}", container) == "true"
            for _ in range(20):
                try:
                    if await redis.ping():
                        break
                except RedisError:
                    await asyncio.sleep(0.1)
            assert await redis.ping()
            clock = 6.0
            runner.publisher = Publisher(SecretStr(broker_url))
            runner.concurrency = 3
            assert await runner.tick() == 3
            assert not runner.breaker.is_open
            messages = await redis.lrange(queue, 0, -1)
            delivered_ids = [json.loads(message)["headers"]["id"] for message in messages]
            assert set(delivered_ids) == {str(row.id) for row in rows}
            assert delivered_ids.count(first_id) in (1, 2)
            print("Redis stop/restart fixture:", len(rows_before), len(messages), delivered_ids)
            await redis.delete(queue)
    finally:
        await docker_action("start", container)
        async with Redis.from_url(broker_url, socket_connect_timeout=1) as cleanup:
            for _ in range(20):
                try:
                    await cleanup.delete(queue)
                    break
                except RedisError:
                    await asyncio.sleep(0.1)
        await engine.dispose()


async def test_graceful_relay_stop_drains_inflight_without_claiming_next(kernel):  # noqa: F811
    url = os.getenv("TASK_KERNEL_TEST_RELAY_URL")
    broker_url = os.getenv("RELAY_TEST_BROKER_URL")
    if not url or not broker_url:
        pytest.skip("requires isolated PostgreSQL and Redis")
    _, database, provisioner, (fixture, _) = kernel
    async with database.session() as session:
        tasks = [
            (await TaskManager(session, fixture[0]).create(creation(fixture))).task
            for _ in range(2)
        ]
    engine = create_async_engine(url, hide_parameters=True)
    stop = asyncio.Event()
    queue = "travel.harness.relay_test"
    try:
        async with withheld_publish_reply(broker_url) as (proxy, crossed):
            async with Redis.from_url(broker_url) as redis:
                runner = RelayRunner(
                    RelayRepository(engine), Publisher(SecretStr(proxy)), redis, "graceful", 1
                )
                runner.breaker = RelayBreaker()
                async with asyncio.TaskGroup() as group:
                    running = group.create_task(runner.run(stop))
                    try:
                        await asyncio.wait_for(crossed.wait(), 15)
                    finally:
                        stop.set()
                    await asyncio.wait_for(running, 8)
                assert runner.metrics.counters["relay_claim_total"] == 1
                assert await redis.llen(queue) == 1
                await redis.delete(queue)
        async with provisioner.begin() as connection:
            await connection.execute(text("SET LOCAL ROLE relay_function_owner"))
            result = await connection.execute(
                text(
                    "SELECT e.status,e.claim_token,a.publish_result FROM outbox_events e "
                    "LEFT JOIN outbox_publish_attempts a "
                    "ON a.tenant_id=e.tenant_id AND a.event_id=e.id "
                    "WHERE e.aggregate_id=ANY(:tasks)"
                ),
                {"tasks": [t.id for t in tasks]},
            )
            assert sorted(result.all(), key=lambda row: row[2] or "") == [
                ("PENDING", None, None),
                ("PENDING", None, "PUBLISH_UNKNOWN"),
            ]
        assert engine.pool.checkedout() == 0
    finally:
        async with Redis.from_url(broker_url) as redis:
            await redis.delete(queue)
        await engine.dispose()

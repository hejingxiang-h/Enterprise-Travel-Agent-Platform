"""在真实 PostgreSQL 上验证任务内核，测试身份通过受信依赖注入。"""

import asyncio
import logging
import os
import sys
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import insert, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from app.api.tasks import get_task_principal
from app.bootstrap.application import create_app
from app.config import Settings
from app.core.errors import BusinessError
from app.harness.contracts import CreateTask, TaskCommand, TaskPrincipal
from app.harness.outbox import OutboxEvent
from app.harness.relay_breaker import RelayBreaker
from app.harness.relay_observability import RelayMetrics
from app.harness.relay_publisher import EventMessage, Publisher, PublishResult
from app.harness.relay_repository import RelayRepository
from app.harness.relay_runner import RelayRunner
from app.harness.repository import TaskRepository
from app.harness.state_machine import TaskAction, TaskState
from app.harness.task_manager import TaskManager
from app.infrastructure.database.session import DatabaseUnavailable, create_database
from app.infrastructure.database.tenant_context import AuthenticatedTenant, tenant_transaction

pytestmark = pytest.mark.anyio


async def _counts(session):
    """在当前租户事务获取三表行数。"""
    return tuple(
        (
            await session.execute(
                text(
                    "SELECT (SELECT count(*) FROM agent_tasks), "
                    "(SELECT count(*) FROM agent_task_events), (SELECT count(*) FROM outbox_events)"
                )
            )
        ).one()
    )


async def test_relay_runner_auth_breaker_and_end_to_end_dispatch(kernel):
    relay_url = os.getenv("TASK_KERNEL_TEST_RELAY_URL")
    redis_url = os.getenv("RELAY_TEST_BROKER_URL")
    bad_url = os.getenv("RELAY_TEST_BAD_BROKER_URL")
    if not relay_url or not redis_url or not bad_url:
        pytest.skip("requires isolated PostgreSQL and authenticated Redis")
    _, database, provisioner, (fixture, _) = kernel
    principal = fixture[0]
    async with database.session() as session:
        task = (await TaskManager(session, principal).create(creation(fixture))).task

    # Relay 全局按可领取时间排序。隔离库还有其他测试的待派发事件，
    # 将本用例事件排在最前，保持对真实领取和确认路径的断言确定。
    async with provisioner.begin() as connection:
        await connection.execute(text("SET LOCAL ROLE relay_function_owner"))
        await connection.execute(
            text(
                "UPDATE outbox_events SET available_at=TIMESTAMPTZ '2000-01-01 00:00:00+00' "
                "WHERE tenant_id=:tenant AND task_id=:task"
            ),
            {"tenant": principal.tenant_id, "task": task.id},
        )

    engine = create_async_engine(relay_url, hide_parameters=True)
    queue = "travel.harness.relay_test"
    try:
        async with Redis.from_url(redis_url) as redis:
            runner = RelayRunner(
                RelayRepository(engine), Publisher(SecretStr(bad_url)), redis, "auth-test", 1
            )
            now = 0.0
            # 探测认证修复时钟，但整个 DB 和 Celery 发布路径均使用真实依赖。
            runner.breaker = RelayBreaker(clock=lambda: now)
            assert await runner.tick() == 1
            assert runner.breaker.is_open
            assert await runner.tick() == 0
            assert await redis.llen(queue) == 0

            async with provisioner.begin() as connection:
                await connection.execute(text("SET LOCAL ROLE relay_function_owner"))
                result = await connection.execute(
                    text(
                        "SELECT e.id,e.status,a.publish_result,a.budget_state "
                        "FROM outbox_events e JOIN outbox_publish_attempts a "
                        "ON a.tenant_id=e.tenant_id AND a.event_id=e.id "
                        "WHERE e.tenant_id=:tenant AND e.aggregate_id=:task"
                    ),
                    {"tenant": principal.tenant_id, "task": task.id},
                )
                event_id, status, outcome, budget = result.one()
                assert (status, outcome, budget) == ("PENDING", "FAILED_CONFIRMED", "RELEASED")
                await connection.execute(
                    text(
                        "UPDATE outbox_events "
                        "SET available_at=TIMESTAMPTZ '2000-01-01 00:00:00+00' WHERE id=:id"
                    ),
                    {"id": event_id},
                )
            runner.publisher = Publisher(SecretStr(redis_url))
            now = 6.0
            assert await runner.tick() == 1
            try:
                assert not runner.breaker.is_open
                assert await redis.llen(queue) == 1
                async with database.session() as session:
                    async with tenant_transaction(
                        session, AuthenticatedTenant(principal.tenant_id)
                    ):
                        assert (
                            await session.scalar(
                                text("SELECT status FROM outbox_events WHERE id=:id"),
                                {"id": event_id},
                            )
                            == "PUBLISHED"
                        )
            finally:
                await redis.delete(queue)
    finally:
        await engine.dispose()


async def test_relay_exhausted_pool_does_not_claim_or_send(kernel):
    relay_url = os.getenv("TASK_KERNEL_TEST_RELAY_URL")
    redis_url = os.getenv("RELAY_TEST_BROKER_URL")
    if not relay_url or not redis_url:
        pytest.skip("requires isolated PostgreSQL and authenticated Redis")
    _, database, _, (fixture, _) = kernel
    principal = fixture[0]
    async with database.session() as session:
        await TaskManager(session, principal).create(creation(fixture))
    engine = create_async_engine(
        relay_url, pool_size=1, max_overflow=0, pool_timeout=0.1, hide_parameters=True
    )
    try:
        async with Redis.from_url(redis_url) as redis:
            runner = RelayRunner(
                RelayRepository(engine), Publisher(SecretStr(redis_url)), redis, "pool-test", 1
            )
            runner.breaker = RelayBreaker()
            async with engine.connect():
                assert await runner.tick() == 0
            assert runner.metrics.counters["relay_publish_total"] == 0
            assert not runner.metrics.database_ok
            async with database.session() as session:
                async with tenant_transaction(session, AuthenticatedTenant(principal.tenant_id)):
                    assert (
                        await session.execute(
                            text("SELECT status,publish_attempts FROM outbox_events")
                        )
                    ).one() == ("PENDING", 0)
    finally:
        await engine.dispose()


async def test_sent_event_retries_database_confirmation_without_republishing(kernel):
    relay_url = os.getenv("TASK_KERNEL_TEST_RELAY_URL")
    redis_url = os.getenv("RELAY_TEST_BROKER_URL")
    if not relay_url or not redis_url:
        pytest.skip("requires isolated PostgreSQL and Redis")
    _, database, provisioner, (fixture, _) = kernel
    async with database.session() as session:
        task = (await TaskManager(session, fixture[0]).create(creation(fixture))).task
    engine = create_async_engine(
        relay_url, pool_size=1, max_overflow=0, pool_timeout=2, hide_parameters=True
    )
    repository = RelayRepository(engine)
    publisher = Publisher(SecretStr(redis_url))
    queue = "travel.harness.relay_test"
    try:
        claim = next(
            c
            for c in await repository.claim("confirm-retry", 16)
            if c.payload["aggregate_id"] == str(task.id)
        )
        attempt = await repository.reserve(claim, "confirm-retry")
        assert attempt is not None
        async with Redis.from_url(redis_url) as redis:
            try:
                async with publisher.prepare(EventMessage.model_validate(claim.payload)) as ready:
                    assert ready is not None
                    assert await repository.start(claim, "confirm-retry", attempt)
                    result, error = await ready.send()
                assert result == PublishResult.PUBLISHED
                runner = RelayRunner(repository, publisher, redis, "confirm-retry")
                async with asyncio.TaskGroup() as tasks:
                    async with engine.connect():
                        tasks.create_task(runner._confirm(claim, attempt, result, error))
                        # 第一笔确认耗尽一秒预算，后续只重试数据库。
                        await asyncio.sleep(1.2)
                assert await redis.llen(queue) == 1
            finally:
                await redis.delete(queue)
        async with provisioner.begin() as connection:
            await connection.execute(text("SET LOCAL ROLE relay_function_owner"))
            row = (
                await connection.execute(
                    text(
                        "SELECT publish_result,confirm_retry_count FROM outbox_publish_attempts "
                        "WHERE attempt_id=:attempt"
                    ),
                    {"attempt": attempt},
                )
            ).one()
            assert row == ("PUBLISHED", 1)
    finally:
        await engine.dispose()


async def test_bulk_relay_claims_and_backlog_metrics(kernel, caplog):
    relay_url = os.getenv("TASK_KERNEL_TEST_RELAY_URL")
    if not relay_url:
        pytest.skip("requires isolated PostgreSQL relay credentials")
    _, database, provisioner, (fixture, _) = kernel
    principal = fixture[0]
    engine = create_async_engine(relay_url, hide_parameters=True)
    repository = RelayRepository(engine)
    try:
        initial = await repository.stats()
        before = {status: count for status, count, _ in initial}
        event_ids = set()
        async with database.session() as session:
            for _ in range(24):
                task = (await TaskManager(session, principal).create(creation(fixture))).task
                async with tenant_transaction(session, AuthenticatedTenant(principal.tenant_id)):
                    event_ids.add(
                        await session.scalar(
                            text("SELECT id FROM outbox_events WHERE task_id=:task"),
                            {"task": task.id},
                        )
                    )
        accumulated = await repository.stats()
        after = {status: count for status, count, _ in accumulated}
        assert after["PENDING"] == before.get("PENDING", 0) + len(event_ids)
        metrics = RelayMetrics(backlog_rows=after["PENDING"], backlog_seconds=0.001)
        relay_logger = logging.getLogger("app.harness.relay_observability")
        relay_logger.addHandler(caplog.handler)
        try:
            assert "relay_backlog_alert 0" in metrics.render(initial)
            assert "relay_backlog_alert 1" in metrics.render(accumulated)
            assert "relay_backlog_alert 1" in metrics.render(await repository.stats())
            assert [r.message for r in caplog.records].count("relay_backlog_opened") == 1
        finally:
            relay_logger.removeHandler(caplog.handler)
        claims = [
            claim
            for batch in await asyncio.gather(
                *(repository.claim(f"bulk-{i}", 16) for i in range(6))
            )
            for claim in batch
        ]
        assert event_ids <= {claim.event_id for claim in claims}
        assert len({claim.event_id for claim in claims}) == len(claims)
        assert "relay_backlog_alert 0" in metrics.render(await repository.stats())

        # 同一批的过期记录再次竞争，每条只能由一代接管。
        async with provisioner.begin() as connection:
            await connection.execute(text("SET LOCAL ROLE relay_function_owner"))
            await connection.execute(
                text(
                    "UPDATE outbox_events SET claim_until=clock_timestamp() "
                    "WHERE tenant_id=:tenant AND status='PUBLISHING'"
                ),
                {"tenant": principal.tenant_id},
            )
        replacements = [
            claim
            for batch in await asyncio.gather(
                *(repository.claim(f"takeover-{i}", 16) for i in range(6))
            )
            for claim in batch
            if claim.event_id in event_ids
        ]
        old = {claim.event_id: claim.claim_token for claim in claims}
        assert len(replacements) == len(event_ids)
        assert all(
            claim.recovered and old[claim.event_id] != claim.claim_token for claim in replacements
        )
        # 已验证的合成积压退出候选，避免影响其后的故障用例。
        async with provisioner.begin() as connection:
            await connection.execute(text("SET LOCAL ROLE relay_function_owner"))
            await connection.execute(
                text(
                    "UPDATE outbox_events SET status='FAILED',claim_until=NULL,"
                    "claim_token=NULL,claimed_by=NULL WHERE tenant_id=:tenant"
                ),
                {"tenant": principal.tenant_id},
            )
    finally:
        await engine.dispose()


async def test_outbox_global_event_id_rejects_duplicate_across_tenants(kernel):
    _, database, provisioner, (fixture_a, fixture_b) = kernel
    a, b = fixture_a[0], fixture_b[0]
    async with database.session() as session:
        await TaskManager(session, a).create(creation(fixture_a))
        async with tenant_transaction(session, AuthenticatedTenant(a.tenant_id)):
            event_id = await session.scalar(text("SELECT id FROM outbox_events"))

        # 直接准备租户 B 的 Task，确保事件键无冲突，唯一冲突只能来自全局 ID。
        task_id = uuid4()
        async with provisioner.begin() as connection:
            await connection.execute(
                text("SELECT set_config('app.tenant_id', :tenant, true)"),
                {"tenant": str(b.tenant_id)},
            )
            await connection.execute(
                text(
                    "INSERT INTO agent_tasks (tenant_id,id,session_id,agent_id,actor_id,"
                    "thread_id,status,version,deadline,input_ref,version_snapshot) "
                    "VALUES (:tenant,:task,:session,:agent,:actor,:thread,'PENDING',1,"
                    "now() + interval '1 hour','fixture:1','{}')"
                ),
                {
                    "tenant": b.tenant_id,
                    "task": task_id,
                    "session": fixture_b[2],
                    "agent": fixture_b[1],
                    "actor": b.actor_id,
                    "thread": f"{b.tenant_id}:{task_id}",
                },
            )
        with pytest.raises(DBAPIError) as error:
            async with tenant_transaction(session, AuthenticatedTenant(b.tenant_id)):
                await session.execute(
                    insert(OutboxEvent).values(
                        tenant_id=b.tenant_id,
                        id=event_id,
                        task_id=task_id,
                        aggregate_id=task_id,
                        aggregate_type="TASK",
                        schema_version=1,
                        kind="task.created",
                        event_key=f"task.created:{task_id}",
                        payload={
                            "event_id": str(event_id),
                            "event_type": "task.created",
                            "aggregate_type": "TASK",
                            "aggregate_id": str(task_id),
                            "schema_version": 1,
                        },
                    )
                )
        assert error.value.orig.sqlstate == "23505"
        assert "uq_outbox_events_id" in str(error.value.orig)


async def test_relay_claim_concurrency_and_login_privileges(kernel):
    relay_url = os.getenv("TASK_KERNEL_TEST_RELAY_URL")
    if not relay_url:
        pytest.skip("requires isolated PostgreSQL relay credentials")
    _, database, _, fixtures = kernel
    for fixture in fixtures:
        async with database.session() as session:
            await TaskManager(session, fixture[0]).create(creation(fixture))

    engine = create_async_engine(relay_url, hide_parameters=True)
    blocker = asyncio.Event()
    acquired = asyncio.Event()
    try:

        async def hold_first_claim():
            # 同一数据库函数在首个事务尚未提交时持锁，验证另一连接不等待该行。
            async with engine.begin() as connection:
                first = (
                    (await connection.execute(text("SELECT * FROM relay_api.claim_outbox('a', 1)")))
                    .mappings()
                    .one()
                )
                acquired.set()
                await blocker.wait()
                return first

        async with asyncio.TaskGroup() as group:
            first_task = group.create_task(hold_first_claim())
            try:
                await asyncio.wait_for(acquired.wait(), timeout=5)
                claims = await asyncio.wait_for(RelayRepository(engine).claim("b", 1), timeout=5)
                assert len(claims) == 1
            finally:
                blocker.set()
        assert first_task.result()["event_id"] != claims[0].event_id
        remainder = await RelayRepository(engine).claim("c", 16)
        assert {first_task.result()["event_id"], claims[0].event_id}.isdisjoint(
            claim.event_id for claim in remainder
        )

        for statement in (
            "UPDATE outbox_events SET status='FAILED'",
            "SELECT status FROM outbox_publish_attempts",
            "SET ROLE relay_function_owner",
        ):
            with pytest.raises(DBAPIError) as error:
                async with engine.begin() as connection:
                    await connection.execute(text(statement))
            assert error.value.orig.sqlstate == "42501"
    finally:
        await engine.dispose()


async def test_relay_reservation_is_one_shot_and_fenced_after_takeover(kernel):
    relay_url = os.getenv("TASK_KERNEL_TEST_RELAY_URL")
    if not relay_url:
        pytest.skip("requires isolated PostgreSQL relay credentials")
    _, database, provisioner, fixtures = kernel
    fixture = fixtures[0]
    async with database.session() as session:
        await TaskManager(session, fixture[0]).create(creation(fixture))

    engine = create_async_engine(relay_url, hide_parameters=True)
    repository = RelayRepository(engine)
    try:
        claim = (await repository.claim("old", 1))[0]
        attempt = await repository.reserve(claim, "old")
        assert attempt is not None
        assert await repository.reserve(claim, "old") == attempt
        assert await repository.start(claim, "old", attempt)
        assert not await repository.start(claim, "old", attempt)
        assert await repository.reserve(claim, "old") is None

        # 只在隔离数据库中推进数据库侧截止，避免依赖本机时钟和固定睡眠。
        async with provisioner.begin() as connection:
            await connection.execute(text("SET LOCAL ROLE relay_function_owner"))
            await connection.execute(
                text(
                    "UPDATE outbox_events SET claim_until=clock_timestamp()-interval '1 sec' "
                    "WHERE tenant_id=:tenant AND id=:event"
                ),
                {"tenant": claim.tenant_id, "event": claim.event_id},
            )
        assert not await repository.start(claim, "old", attempt)
        claims = await repository.claim("replacement", 16)
        replacement = next(c for c in claims if c.event_id == claim.event_id)
        assert replacement.claim_token != claim.claim_token
        assert await repository.reserve(claim, "old") is None
        assert not await repository.finalize(claim, "old", attempt, "PUBLISHED", None)
        new_attempt = await repository.reserve(replacement, "replacement")
        assert new_attempt is not None and new_attempt != attempt
        assert await repository.start(replacement, "replacement", new_attempt)
        assert await repository.finalize(
            replacement, "replacement", new_attempt, "PUBLISHED", None, retry=True
        )
        assert await repository.finalize(
            replacement, "replacement", new_attempt, "PUBLISHED", None, retry=True
        )

        async with provisioner.begin() as connection:
            await connection.execute(text("SET LOCAL ROLE relay_function_owner"))
            result = await connection.execute(
                text(
                    "SELECT status,budget_state,publish_result FROM outbox_publish_attempts "
                    "WHERE tenant_id=:tenant AND attempt_id=:attempt"
                ),
                {"tenant": claim.tenant_id, "attempt": attempt},
            )
            assert result.one() == ("FINALIZED", "SPENT", "PUBLISH_UNKNOWN")
            outcome = await connection.execute(
                text(
                    "SELECT status,published_at FROM outbox_events "
                    "WHERE tenant_id=:tenant AND id=:event"
                ),
                {"tenant": claim.tenant_id, "event": claim.event_id},
            )
            status, published_at = outcome.one()
            assert status == "PUBLISHED" and published_at is not None
    finally:
        await engine.dispose()


async def test_relay_budget_and_send_cutoff_use_database_time(kernel):
    relay_url = os.getenv("TASK_KERNEL_TEST_RELAY_URL")
    if not relay_url:
        pytest.skip("requires isolated PostgreSQL relay credentials")
    _, database, provisioner, (fixture, _) = kernel
    async with database.session() as session:
        task = (await TaskManager(session, fixture[0]).create(creation(fixture))).task
    engine = create_async_engine(relay_url, hide_parameters=True)
    repository = RelayRepository(engine)

    async def set_time(field: str, *, lease: bool = False) -> None:
        # 字段及表达式只来自本测试，避免依赖主机时钟。
        expression = "clock_timestamp() + interval '10 seconds'" if lease else "clock_timestamp()"
        async with provisioner.begin() as connection:
            await connection.execute(text("SET LOCAL ROLE relay_function_owner"))
            await connection.execute(
                text(f"UPDATE outbox_events SET {field}={expression} WHERE id=:event"),
                {"event": event_id},
            )

    try:
        claim = next(
            c
            for c in await repository.claim("budget-cutoff", 16)
            if c.payload["aggregate_id"] == str(task.id)
        )
        event_id = claim.event_id
        unused = await repository.reserve(claim, "budget-cutoff")
        assert unused is not None
        await set_time("claim_until", lease=True)
        assert not await repository.start(claim, "budget-cutoff", unused)
        assert await repository.finalize(
            claim, "budget-cutoff", unused, "NOT_ATTEMPTED", "DISPATCH_WINDOW_CLOSED"
        )
        for step in range(8):
            await set_time("available_at")
            claimed = next(
                c for c in await repository.claim("budget-cutoff", 16) if c.event_id == event_id
            )
            attempt = await repository.reserve(claimed, "budget-cutoff")
            assert attempt is not None
            assert await repository.start(claimed, "budget-cutoff", attempt)
            assert await repository.finalize(
                claimed, "budget-cutoff", attempt, "PUBLISH_UNKNOWN", "PUBLISH_TIMEOUT"
            ), step
        assert all(c.event_id != event_id for c in await repository.claim("budget-cutoff", 16))
        async with provisioner.begin() as connection:
            await connection.execute(text("SET LOCAL ROLE relay_function_owner"))
            row = (
                await connection.execute(
                    text(
                        "SELECT status,publish_attempts,last_error_code "
                        "FROM outbox_events WHERE id=:event"
                    ),
                    {"event": event_id},
                )
            ).one()
            assert row == ("FAILED", 9, "ATTEMPTS_EXHAUSTED")
    finally:
        await engine.dispose()


async def test_dispatch_resolver_returns_only_trusted_fields(kernel):
    relay_url = os.getenv("TASK_KERNEL_TEST_RELAY_URL")
    worker_url = os.getenv("TASK_KERNEL_TEST_DISPATCH_URL")
    if not relay_url or not worker_url:
        pytest.skip("requires isolated real Relay and Worker locator logins")
    _, database, _, (fixture, _) = kernel
    async with database.session() as session:
        task = (await TaskManager(session, fixture[0]).create(creation(fixture))).task
    relay = create_async_engine(relay_url, hide_parameters=True)
    worker = create_async_engine(worker_url, hide_parameters=True)
    repository = RelayRepository(relay)
    try:
        # 前面的模块测试可能已登记事件，本用例只选新建 Task 的事件。
        claims = await repository.claim("resolver-test", 16)
        claim = next(c for c in claims if c.payload["aggregate_id"] == str(task.id))
        locator = text("SELECT * FROM dispatch_api.resolve_outbox(:event)")
        async with worker.connect() as connection:
            assert await connection.scalar(text("SELECT current_user")) == "worker_dispatch_service"
            assert (await connection.execute(locator, {"event": claim.event_id})).all() == []
            assert (await connection.execute(locator, {"event": uuid4()})).all() == []
        attempt = await repository.reserve(claim, "resolver-test")
        assert attempt is not None
        assert await repository.start(claim, "resolver-test", attempt)
        async with worker.connect() as connection:
            row = (await connection.execute(locator, {"event": claim.event_id})).mappings().one()
            assert dict(row) == {
                "tenant_id": fixture[0].tenant_id,
                "aggregate_id": task.id,
                "event_type": "task.created",
                "aggregate_type": "TASK",
                "schema_version": 1,
                "eligible": True,
            }
        for engine, statement in (
            (relay, "SELECT * FROM dispatch_api.resolve_outbox(:event)"),
            (worker, "SELECT payload FROM outbox_events WHERE id=:event"),
        ):
            with pytest.raises(DBAPIError) as failure:
                async with engine.begin() as connection:
                    await connection.execute(text(statement), {"event": claim.event_id})
            assert failure.value.orig.sqlstate == "42501"
    finally:
        await relay.dispose()
        await worker.dispose()


@pytest.mark.parametrize("worker_first", [True, False])
async def test_receipt_compensation_lock_order_contract(kernel, worker_first):
    """只验证与未来消费端的行锁契约。夹具表未进入生产 Migration。"""
    relay_url = os.getenv("TASK_KERNEL_TEST_RELAY_URL")
    if not relay_url:
        pytest.skip("requires isolated PostgreSQL")
    _, database, provisioner, (fixture, _) = kernel
    principal = fixture[0]
    async with database.session() as session:
        task = (await TaskManager(session, principal).create(creation(fixture))).task
        async with tenant_transaction(session, AuthenticatedTenant(principal.tenant_id)):
            event = await session.scalar(text("SELECT id FROM outbox_events"))
    key = {"tenant": principal.tenant_id, "event": event}
    table = f"relay_receipt_fixture_{uuid4().hex}"
    async with provisioner.begin() as connection:
        await connection.execute(
            text(
                f"CREATE TABLE {table} (tenant_id uuid, event_id uuid, status text NOT NULL,"
                " PRIMARY KEY (tenant_id,event_id), FOREIGN KEY (tenant_id,event_id)"
                " REFERENCES outbox_events(tenant_id,id))"
            )
        )
        await connection.execute(text(f"GRANT SELECT, INSERT ON {table} TO relay_function_owner"))
        await connection.execute(text("SET LOCAL ROLE relay_function_owner"))
        await connection.execute(
            text(
                "UPDATE outbox_events SET status='PUBLISHED', published_at=clock_timestamp() "
                "WHERE tenant_id=:tenant AND id=:event"
            ),
            key,
        )
    try:
        lock_event = text(
            "SELECT id FROM outbox_events WHERE tenant_id=:tenant AND id=:event FOR UPDATE"
        )
        query_receipt = text(
            f"SELECT status FROM {table} WHERE tenant_id=:tenant AND event_id=:event"
        )
        register = text(
            f"INSERT INTO {table} (tenant_id,event_id,status) VALUES (:tenant,:event,'RECEIVED')"
        )
        holding = asyncio.Event()
        waiting = asyncio.Event()

        async def first_operation():
            async with provisioner.begin() as connection:
                await connection.execute(text("SET LOCAL ROLE relay_function_owner"))
                assert await connection.scalar(lock_event, key) == event
                assert await connection.scalar(query_receipt, key) is None
                if worker_first:
                    await connection.execute(register, key)
                else:
                    await connection.execute(
                        text(
                            "UPDATE outbox_events SET status='PENDING', published_at=NULL "
                            "WHERE tenant_id=:tenant AND id=:event"
                        ),
                        key,
                    )
                holding.set()
                await asyncio.wait_for(waiting.wait(), timeout=5)

        async def second_operation():
            await asyncio.wait_for(holding.wait(), timeout=5)
            async with provisioner.begin() as connection:
                await connection.execute(text("SET LOCAL ROLE relay_function_owner"))
                waiting.set()
                assert await connection.scalar(lock_event, key) == event
                if worker_first:
                    # 补偿检查等待同一 Outbox 后才能读取已提交回执。
                    assert await connection.scalar(query_receipt, key) == "RECEIVED"
                else:
                    await connection.execute(register, key)

        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(first_operation())
            tasks.create_task(second_operation())
        async with provisioner.begin() as connection:
            await connection.execute(text("SET LOCAL ROLE relay_function_owner"))
            assert await connection.scalar(lock_event, key) == event
            assert await connection.scalar(query_receipt, key) == "RECEIVED"
            assert await connection.scalar(
                text("SELECT status FROM outbox_events WHERE tenant_id=:tenant AND id=:event"),
                key,
            ) == ("PUBLISHED" if worker_first else "PENDING")
        async with database.session() as session:
            assert (await TaskManager(session, principal).get(task.id)).status == TaskState.PENDING
    finally:
        async with provisioner.begin() as connection:
            await connection.execute(text(f"DROP TABLE {table}"))


@pytest.mark.parametrize("after_started", [False, True])
async def test_relay_process_crash_leaves_recoverable_attempt(kernel, after_started):
    relay_url = os.getenv("TASK_KERNEL_TEST_RELAY_URL")
    redis_url = os.getenv("RELAY_TEST_BROKER_URL")
    if not relay_url or (after_started and not redis_url):
        pytest.skip("requires isolated PostgreSQL and Redis for the post-publish crash")
    _, database, provisioner, (fixture, _) = kernel
    async with database.session() as session:
        task = (await TaskManager(session, fixture[0]).create(creation(fixture))).task
    child_code = """
import asyncio, os, sys
from sqlalchemy.ext.asyncio import create_async_engine
from pydantic import SecretStr
from app.harness.relay_publisher import EventMessage, Publisher, PublishResult
from app.harness.relay_repository import RelayRepository

async def main():
    engine = create_async_engine(os.environ["TASK_KERNEL_TEST_RELAY_URL"], hide_parameters=True)
    repo = RelayRepository(engine)
    claim = next(c for c in await repo.claim("crash-probe", 16)
                 if c.payload["aggregate_id"] == sys.argv[1])
    attempt = await repo.reserve(claim, "crash-probe")
    assert attempt is not None
    if sys.argv[2] == "True":
        assert await repo.start(claim, "crash-probe", attempt)
        publisher = Publisher(SecretStr(os.environ["RELAY_TEST_BROKER_URL"]))
        assert (await publisher.publish(EventMessage.model_validate(claim.payload)))[0] is (
            PublishResult.PUBLISHED
        )
    print(claim.event_id, attempt, flush=True)
    await asyncio.Event().wait()

asyncio.run(main())
"""
    child = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        child_code,
        str(task.id),
        str(after_started),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        assert child.stdout is not None
        event, attempt = (await asyncio.wait_for(child.stdout.readline(), 20)).decode().split()
    finally:
        if child.returncode is None:
            child.kill()
        await child.wait()

    async with provisioner.begin() as connection:
        await connection.execute(text("SET LOCAL ROLE relay_function_owner"))
        await connection.execute(
            text("UPDATE outbox_events SET claim_until=clock_timestamp() WHERE id=:event"),
            {"event": event},
        )
    engine = create_async_engine(relay_url, hide_parameters=True)
    try:
        repository = RelayRepository(engine)
        claims = await repository.claim("crash-recovery", 16)
        replacement = next(c for c in claims if str(c.event_id) == event)
        assert replacement.recovered
        async with provisioner.begin() as connection:
            await connection.execute(text("SET LOCAL ROLE relay_function_owner"))
            row = (
                await connection.execute(
                    text(
                        "SELECT status,budget_state,publish_result FROM outbox_publish_attempts "
                        "WHERE attempt_id=:attempt"
                    ),
                    {"attempt": attempt},
                )
            ).one()
            expected = (
                ("SPENT", "PUBLISH_UNKNOWN") if after_started else ("RELEASED", "NOT_ATTEMPTED")
            )
            assert row == ("FINALIZED", *expected)
        if after_started:
            queue = "travel.harness.relay_test"
            async with Redis.from_url(redis_url) as redis:
                try:
                    assert await redis.llen(queue) == 1
                    new_attempt = await repository.reserve(replacement, "crash-recovery")
                    assert new_attempt is not None
                    assert await repository.start(replacement, "crash-recovery", new_attempt)
                    publisher = Publisher(SecretStr(redis_url))
                    message = EventMessage.model_validate(replacement.payload)
                    assert await publisher.publish(message) == (PublishResult.PUBLISHED, None)
                    assert await redis.llen(queue) == 2
                    assert await repository.finalize(
                        replacement, "crash-recovery", new_attempt, "PUBLISHED", None
                    )
                finally:
                    await redis.delete(queue)
    finally:
        await engine.dispose()


async def test_outbox_create_idempotency_constraints_and_rls(kernel):
    _, database, _, (fixture_a, fixture_b) = kernel
    a, b = fixture_a[0], fixture_b[0]
    request = creation(fixture_a)

    async def submit():
        async with database.session() as session:
            return await TaskManager(session, a).create(request)

    receipt, duplicate = await asyncio.gather(submit(), submit())
    assert receipt == duplicate == await submit()
    async with database.session() as session:
        async with tenant_transaction(session, AuthenticatedTenant(a.tenant_id)):
            assert await _counts(session) == (1, 1, 1)
            event_id, task_id, payload, status, created, available = (
                await session.execute(
                    text(
                        "SELECT id,task_id,payload,status,created_at,available_at "
                        "FROM outbox_events"
                    )
                )
            ).one()
            assert task_id == receipt.task.id and status == "PENDING" and created == available
            assert payload == {
                "event_id": str(event_id),
                "event_type": "task.created",
                "aggregate_type": "TASK",
                "aggregate_id": str(task_id),
                "schema_version": 1,
            }
            assert await session.scalar(text("SELECT current_user")) == "app_runtime"
        async with tenant_transaction(session, AuthenticatedTenant(b.tenant_id)):
            assert (
                await session.execute(
                    text("SELECT id FROM outbox_events WHERE id=:id"), {"id": event_id}
                )
            ).all() == []
        assert await session.scalar(text("SELECT count(*) FROM outbox_events")) == 0
        await session.rollback()

        altered = request.model_copy(update={"reason": "different"})
        with pytest.raises(BusinessError) as conflict:
            await TaskManager(session, a).create(altered)
        assert conflict.value.code == 40903

        for tenant, sqlstate in ((b.tenant_id, "42501"), (a.tenant_id, "23505")):
            with pytest.raises(DBAPIError) as error:
                async with tenant_transaction(session, AuthenticatedTenant(tenant)):
                    new_id = uuid4()
                    await session.execute(
                        insert(OutboxEvent).values(
                            tenant_id=a.tenant_id,
                            id=new_id,
                            task_id=task_id,
                            aggregate_id=task_id,
                            aggregate_type="TASK",
                            schema_version=1,
                            kind="task.created",
                            event_key=f"task.created:{task_id}",
                            payload={**payload, "event_id": str(new_id)},
                        )
                    )
            assert error.value.orig.sqlstate == sqlstate
        with pytest.raises(DBAPIError) as status_error:
            async with tenant_transaction(session, AuthenticatedTenant(a.tenant_id)):
                await session.execute(text("UPDATE outbox_events SET status='FAILED'"))
        assert status_error.value.orig.sqlstate == "42501"
        async with tenant_transaction(session, AuthenticatedTenant(a.tenant_id)):
            assert await _counts(session) == (1, 1, 1)
    print("Outbox: simultaneous and replayed create -> (1,1,1), RLS 42501, duplicate 23505")


@pytest.mark.parametrize(
    ("table", "timing"),
    [
        ("outbox_events", "BEFORE"),
        ("agent_tasks", "BEFORE"),
        ("outbox_events", "DEFERRED"),
    ],
)
async def test_outbox_atomic_rollback(kernel, table: str, timing: str):
    """真实触发器注入写失败和提交失败，再用原命令验证可重试。"""
    _, database, provisioner, (fixture_a, _) = kernel
    principal = fixture_a[0]
    request = creation(fixture_a)
    trigger = (
        f"CREATE CONSTRAINT TRIGGER outbox_fault AFTER INSERT ON {table} "
        "DEFERRABLE INITIALLY DEFERRED"
        if timing == "DEFERRED"
        else f"CREATE TRIGGER outbox_fault BEFORE INSERT ON {table}"
    )
    # BEFORE Outbox 时 Task/事件已 flush。DEFERRED 则在同一事务真正提交时运行。
    precondition = (
        ""
        if table == "agent_tasks"
        else """
        IF NOT EXISTS (SELECT 1 FROM agent_task_events
                       WHERE tenant_id=NEW.tenant_id AND task_id=NEW.task_id
                         AND command_id IS NOT NULL)
        THEN RAISE EXCEPTION 'missing transaction precondition'; END IF;
    """
    )
    async with provisioner.begin() as ddl:
        await ddl.execute(
            text(f"""
            CREATE FUNCTION outbox_fault() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN {precondition} RAISE EXCEPTION 'outbox acceptance fault'; END $$
        """)
        )
        await ddl.execute(text(trigger + " FOR EACH ROW EXECUTE FUNCTION outbox_fault()"))
    try:
        async with database.session() as session:
            with pytest.raises(DBAPIError, match="outbox acceptance fault"):
                await TaskManager(session, principal).create(request)
            async with tenant_transaction(session, AuthenticatedTenant(principal.tenant_id)):
                assert await _counts(session) == (0, 0, 0)
    finally:
        async with provisioner.begin() as ddl:
            await ddl.execute(text(f"DROP TRIGGER outbox_fault ON {table}"))
            await ddl.execute(text("DROP FUNCTION outbox_fault()"))
    async with database.session() as session:
        await TaskManager(session, principal).create(request)
        async with tenant_transaction(session, AuthenticatedTenant(principal.tenant_id)):
            assert await _counts(session) == (1, 1, 1)
    print(f"Outbox rollback: {table}/{timing} -> (0,0,0); same command retry -> (1,1,1)")


@pytest.fixture
async def kernel():
    """迁移角色预置两租户的数据，后续业务始终由运行角色执行。"""
    runtime = os.getenv("TASK_KERNEL_TEST_DATABASE_URL")
    migration = os.getenv("TASK_KERNEL_TEST_MIGRATION_URL")
    if not runtime or not migration:
        pytest.skip("requires explicitly configured isolated PostgreSQL test database")
    settings = Settings(_env_file=None, database_url=SecretStr(runtime), database_pool_size=3)
    database = create_database(settings)
    provisioner = create_async_engine(migration, hide_parameters=True)
    fixtures = []
    try:
        for _ in range(2):
            tenant, actor, agent, session = (uuid4() for _ in range(4))
            values = {"t": tenant, "u": actor, "a": agent, "s": session}
            async with provisioner.begin() as connection:
                await connection.execute(
                    text("SELECT set_config('app.tenant_id', :tenant, true)"),
                    {"tenant": str(tenant)},
                )
                for statement in (
                    "INSERT INTO tenants (id,name,status) VALUES (:t,'test','ACTIVE')",
                    "INSERT INTO users (tenant_id,id,subject,status)"
                    " VALUES (:t,:u,'test-user','ACTIVE')",
                    "INSERT INTO agents (tenant_id,id,code,version,graph_ref,status)"
                    " VALUES (:t,:a,'test-agent',1,'fixture','PUBLISHED')",
                    "INSERT INTO agent_sessions (tenant_id,id,user_id,status)"
                    " VALUES (:t,:s,:u,'ACTIVE')",
                ):
                    await connection.execute(text(statement), values)
            fixtures.append(
                (
                    TaskPrincipal(tenant, actor, frozenset({"tasks:read", "tasks:write"})),
                    agent,
                    session,
                )
            )
        yield settings, database, provisioner, fixtures
    finally:
        await provisioner.dispose()
        await database.close()


def creation(fixture):
    _, agent, session = fixture
    return CreateTask(
        command_id=uuid4(),
        expected_version=0,
        reason="acceptance",
        session_id=session,
        agent_id=agent,
        input_ref="fixture:1",
        deadline=datetime.now(UTC) + timedelta(hours=1),
    )


def command(version: int) -> TaskCommand:
    return TaskCommand(command_id=uuid4(), expected_version=version, reason="acceptance")


async def test_api_and_replay(kernel):
    settings, _, _, fixtures = kernel
    app = create_app(settings)
    payload = creation(fixtures[0]).model_dump(mode="json")
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        route = "/api/v1/tasks"
        forged = {"X-Tenant-ID": str(fixtures[0][0].tenant_id)}
        assert (await client.post(route, json=payload, headers=forged)).status_code == 401
        app.dependency_overrides[get_task_principal] = lambda: fixtures[0][0]
        assert (
            await client.post(route, json={**payload, "tenant_id": str(uuid4())})
        ).status_code == 422
        response = await client.post(route, json=payload)
        assert response.status_code == 201, response.text
        assert response.headers["x-request-id"]
        original = response.json()["data"]
        identifier = original["task"]["id"]
        task_route = f"{route}/{identifier}"
        assert (await client.get(task_route)).json()["data"]["status"] == "PENDING"
        assert (await client.get(route, params={"limit": 1})).json()["data"]["items"]
        other = creation(fixtures[0]).model_dump(mode="json")
        assert (await client.post(route, json=other)).status_code == 201
        page = (await client.get(route, params={"limit": 1})).json()["data"]
        follow = (
            await client.get(
                route, params={"limit": 1, "cursor": page["next_cursor"], "status": "PENDING"}
            )
        ).json()["data"]
        assert follow["items"][0]["id"] != page["items"][0]["id"]
        assert (
            await client.post(task_route + "/pause", json=command(1).model_dump(mode="json"))
        ).status_code == 409
        cancelled = await client.post(
            task_route + "/cancel", json=command(1).model_dump(mode="json")
        )
        assert cancelled.json()["data"]["task"]["status"] == "CANCELLED"
        assert (await client.post(route, json=payload)).json()["data"] == original
        assert (
            await client.post(route, json={**payload, "reason": "different"})
        ).status_code == 409
        app.dependency_overrides[get_task_principal] = lambda: fixtures[1][0]
        assert (await client.get(task_route, headers=forged)).status_code == 404
        assert (
            await client.post(task_route + "/cancel", json=command(2).model_dump(mode="json"))
        ).status_code == 404
        assert (await client.get(route)).json()["data"]["items"] == []
        print("API request example:", "POST /api/v1/tasks", payload)
        print("API response example:", response.status_code, response.json(), cancelled.json())


async def test_http_pause_resume_and_cancel_running_task(kernel):
    """通过真实 HTTP 处理链验证运行中任务命令，测试专用 SQL 模拟 Runtime 安全点。"""
    settings, database, _, fixtures = kernel
    fixture = fixtures[0]
    principal = fixture[0]
    app = create_app(settings)
    app.dependency_overrides[get_task_principal] = lambda: principal

    async def set_runtime_state(task_id: str, previous: TaskState, target: TaskState) -> None:
        async with (
            database.session() as session,
            tenant_transaction(session, AuthenticatedTenant(principal.tenant_id)),
        ):
            result = await session.execute(
                text(
                    "UPDATE agent_tasks SET status=:target "
                    "WHERE id=CAST(:task_id AS uuid) AND status=:previous"
                ),
                {"target": target.value, "task_id": task_id, "previous": previous.value},
            )
            assert result.rowcount == 1

    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        route = "/api/v1/tasks"
        created = await client.post(route, json=creation(fixture).model_dump(mode="json"))
        assert created.status_code == 201, created.text
        task_id = created.json()["data"]["task"]["id"]
        await set_runtime_state(task_id, TaskState.PENDING, TaskState.RUNNING)
        pause = await client.post(
            f"{route}/{task_id}/pause", json=command(1).model_dump(mode="json")
        )
        assert pause.status_code == 200, pause.text
        assert pause.json()["data"]["event_type"] == "PAUSE_REQUESTED"
        assert pause.json()["data"]["task"]["status"] == "RUNNING"

        await set_runtime_state(task_id, TaskState.RUNNING, TaskState.PAUSED)
        paused = await client.get(f"{route}/{task_id}")
        resume = await client.post(
            f"{route}/{task_id}/resume",
            json=command(paused.json()["data"]["version"]).model_dump(mode="json"),
        )
        assert resume.status_code == 200, resume.text
        assert resume.json()["data"]["event_type"] == "RESUME_REQUESTED"
        assert resume.json()["data"]["task"]["status"] == "PAUSED"
        assert (await client.get(f"{route}/{task_id}")).json()["data"]["status"] == "PAUSED"

        second = await client.post(route, json=creation(fixture).model_dump(mode="json"))
        assert second.status_code == 201, second.text
        running_id = second.json()["data"]["task"]["id"]
        await set_runtime_state(running_id, TaskState.PENDING, TaskState.RUNNING)
        cancel = await client.post(
            f"{route}/{running_id}/cancel", json=command(1).model_dump(mode="json")
        )
        assert cancel.status_code == 200, cancel.text
        assert cancel.json()["data"]["event_type"] == "CANCEL_REQUESTED"
        assert (await client.get(f"{route}/{running_id}")).json()["data"]["status"] == "CANCELLING"
        print("HTTP task command evidence:", pause.json(), resume.json(), cancel.json())


async def test_runtime_rls_select_hides_other_tenant_task(kernel):
    """按 task_id 直接查询，故意省略租户过滤以隔离验证 PostgreSQL RLS。"""
    _, database, _, (fixture_a, fixture_b) = kernel
    principal_a, principal_b = fixture_a[0], fixture_b[0]
    statement = text("SELECT id FROM agent_tasks WHERE id=:task_id")
    async with database.session() as session:
        created = await TaskManager(session, principal_a).create(creation(fixture_a))
        params = {"task_id": created.task.id}
        async with tenant_transaction(session, AuthenticatedTenant(principal_a.tenant_id)):
            assert (await session.execute(statement, params)).scalars().all() == [created.task.id]
        async with tenant_transaction(session, AuthenticatedTenant(principal_b.tenant_id)):
            assert await session.scalar(text("SELECT current_user")) == "app_runtime"
            assert (await session.execute(statement, params)).all() == []
    print("Direct RLS SELECT: app_runtime sees own task, tenant B matches 0 rows")


async def test_concurrent_commands_and_cas(kernel, monkeypatch):
    _, database, _, fixtures = kernel
    fixture = fixtures[0]
    create = creation(fixture)

    async def submit():
        async with database.session() as session:
            return await TaskManager(session, fixture[0]).create(create)

    one, two = await asyncio.gather(submit(), submit())
    assert one == two
    task_id = one.task.id
    barrier = asyncio.Barrier(2)
    native = TaskRepository.get
    pids = set()
    observed = []

    async def read_both(repository, key):
        task = await native(repository, key)
        if len(observed) < 2:
            observed.append(task.version)
            pids.add(await repository.session.scalar(text("SELECT pg_backend_pid()")))
            await barrier.wait()
        return task

    monkeypatch.setattr(TaskRepository, "get", read_both)

    async def cancel():
        async with database.session() as session:
            try:
                return await TaskManager(session, fixture[0]).execute(
                    task_id, TaskAction.CANCEL, command(1)
                )
            except BusinessError as error:
                return error

    results = await asyncio.gather(cancel(), cancel())
    failures = [r for r in results if isinstance(r, BusinessError)]
    assert observed == [1, 1] and len(pids) == 2
    assert len(failures) == 1 and failures[0].code == 40901
    assert failures[0].data == {"version": 2, "status": "CANCELLED"}
    async with database.session() as session:
        history = await TaskManager(session, fixture[0]).history(task_id, 0, 10)
        assert [event.event_sequence for event in history] == [1, 2]
    print("CAS:", sorted(pids), observed, failures[0].data)


async def test_pause_resume_rollback_and_permissions(kernel, monkeypatch):
    from app.harness import task_manager

    _, database, _, fixtures = kernel
    fixture = fixtures[0]
    principal = fixture[0]
    async with database.session() as session:
        manager = TaskManager(session, principal)
        original = await manager.create(creation(fixture))
        task_id = original.task.id
        # 由真实 SQL 模拟后续 Runtime 已进入执行/安全暂停。
        async with tenant_transaction(session, AuthenticatedTenant(principal.tenant_id)):
            await session.execute(
                text("UPDATE agent_tasks SET status='RUNNING' WHERE id=:id"), {"id": task_id}
            )
        pause = await manager.execute(task_id, TaskAction.PAUSE, command(1))
        assert pause.event_type == "PAUSE_REQUESTED" and pause.task.status == TaskState.RUNNING
        async with tenant_transaction(session, AuthenticatedTenant(principal.tenant_id)):
            await session.execute(
                text("UPDATE agent_tasks SET status='PAUSED' WHERE id=:id"), {"id": task_id}
            )
        resume = command(2)
        append = task_manager.append_event

        async def broken(*args):
            await append(*args)
            await session.execute(text("SELECT 1 / 0"))

        monkeypatch.setattr(task_manager, "append_event", broken)
        with pytest.raises(DBAPIError):
            await manager.execute(task_id, TaskAction.RESUME, resume)
        assert (await manager.get(task_id)).version == 2
        assert len(await manager.history(task_id, 0, 10)) == 2
        monkeypatch.setattr(task_manager, "append_event", append)
        result = await manager.execute(task_id, TaskAction.RESUME, resume)
        assert result.event_type == "RESUME_REQUESTED" and result.task.status == TaskState.PAUSED
        reader = TaskPrincipal(principal.tenant_id, principal.actor_id, frozenset({"tasks:read"}))
        with pytest.raises(BusinessError, match="permission denied"):
            await TaskManager(session, reader).execute(task_id, TaskAction.CANCEL, command(3))


async def test_real_rls_constraints_and_connection_loss(kernel):
    settings, database, provisioner, fixtures = kernel
    a, b = fixtures[0][0], fixtures[1][0]
    async with database.session() as session:
        task = (await TaskManager(session, a).create(creation(fixtures[0]))).task
        actual = (
            await session.execute(
                text(
                    "SELECT current_user, rolbypassrls, rolsuper "
                    "FROM pg_roles WHERE rolname=current_user"
                )
            )
        ).one()
        assert tuple(actual) == ("app_runtime", False, False)
        assert await session.scalar(text("SELECT count(*) FROM agent_tasks")) == 0
        await session.rollback()
        async with tenant_transaction(session, AuthenticatedTenant(b.tenant_id)):
            result = await session.execute(
                text("UPDATE agent_tasks SET version=99 WHERE id=:id"), {"id": task.id}
            )
            assert result.rowcount == 0
        async with tenant_transaction(session, AuthenticatedTenant(a.tenant_id)):
            assert await session.scalar(text("SELECT count(*) FROM agent_tasks")) == 1
        for sql in (
            "DELETE FROM agent_tasks WHERE id=:id",
            "INSERT INTO agent_tasks (tenant_id,id,session_id,agent_id,actor_id,"
            "previous_task_id,thread_id,status,version,deadline,input_ref,result_ref,"
            "version_snapshot,counters,cancel_requested,lease_until,fence,updated_at,created_at) "
            "SELECT :b, id, session_id, agent_id, actor_id, "
            "previous_task_id, thread_id, status, version, deadline, input_ref, result_ref, "
            "version_snapshot,counters,cancel_requested,lease_until,fence,updated_at,created_at "
            "FROM agent_tasks WHERE id=:id",
        ):
            with pytest.raises(DBAPIError) as error:
                async with tenant_transaction(session, AuthenticatedTenant(a.tenant_id)):
                    await session.execute(text(sql), {"id": task.id, "b": b.tenant_id})
            assert error.value.orig.sqlstate == "42501"
        with pytest.raises(DBAPIError) as duplicate:
            async with tenant_transaction(session, AuthenticatedTenant(a.tenant_id)):
                await session.execute(
                    text(
                        "INSERT INTO agent_task_events "
                        "(tenant_id,id,task_id,event_sequence,actor_id,"
                        "command_id,event_type,current_status,event_payload) "
                        "SELECT tenant_id,:new,id,900,actor_id,"
                        "(SELECT command_id FROM agent_task_events "
                        "WHERE task_id=:id LIMIT 1),'TEST','PENDING','{}'::jsonb "
                        "FROM agent_tasks WHERE id=:id"
                    ),
                    {"new": uuid4(), "id": task.id},
                )
        assert duplicate.value.orig.sqlstate == "23505"
    async with provisioner.connect() as connection:
        rows = (
            await connection.execute(
                text(
                    "SELECT relname,relrowsecurity,relforcerowsecurity "
                    "FROM pg_class WHERE relname IN ('agent_tasks','agent_task_events')"
                )
            )
        ).all()
        assert len(rows) == 2 and all(row[1:] == (True, True) for row in rows)
    # 同运行角色终止自己的测试连接，确认池丢弃死连接后复用正常。
    killer = create_database(settings)
    try:
        with pytest.raises(DatabaseUnavailable):
            async with database.session() as broken:
                pid = await broken.scalar(text("SELECT pg_backend_pid()"))
                async with killer.session() as other:
                    assert await other.scalar(
                        text("SELECT pg_terminate_backend(:pid)"), {"pid": pid}
                    )
                await broken.execute(text("SELECT 1"))
        assert await database.ping()
    finally:
        await killer.close()
    print("PostgreSQL identity and policies:", actual, rows, "duplicate SQLSTATE 23505")


async def test_equal_task_id_across_tenants_and_foreign_key(kernel):
    _, database, _, fixtures = kernel
    (a, _, _), (b, agent, owned) = fixtures
    async with database.session() as session:
        task_id = (await TaskManager(session, a).create(creation(fixtures[0]))).task.id
        values = {
            "tenant": b.tenant_id,
            "actor": a.actor_id,
            "task": task_id,
            "agent": agent,
            "owned": owned,
            "thread": str(task_id),
        }
        insert = text(
            "INSERT INTO agent_tasks (tenant_id,id,session_id,agent_id,actor_id,thread_id,status,"
            "version,deadline,input_ref,version_snapshot) "
            "VALUES (:tenant,:task,:owned,:agent,:actor,:thread,'PENDING',1,"
            "CURRENT_TIMESTAMP + interval '1 hour','fixture','{}'::jsonb)"
        )
        with pytest.raises(DBAPIError) as error:
            async with tenant_transaction(session, AuthenticatedTenant(b.tenant_id)):
                await session.execute(insert, values)
        assert error.value.orig.sqlstate == "23503"
        values["actor"] = b.actor_id
        async with tenant_transaction(session, AuthenticatedTenant(b.tenant_id)):
            await session.execute(insert, values)
        assert (await TaskManager(session, a).get(task_id)).session_id == fixtures[0][2]
        assert (await TaskManager(session, b).get(task_id)).session_id == owned
        print("Same task UUID isolated; cross-tenant actor FK rejected with SQLSTATE 23503")

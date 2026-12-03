"""同一 PostgreSQL 批次用真实 Broker 注入三种不同的发布结果。"""

import asyncio
import os

import pytest
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from test_relay_publisher_redis import withheld_publish_reply
from test_task_kernel_postgres import creation, kernel  # noqa: F401

from app.harness.relay_publisher import EventMessage, Publisher, PublishResult
from app.harness.relay_repository import RelayRepository
from app.harness.task_manager import TaskManager

pytestmark = pytest.mark.anyio


async def test_mixed_batch_keeps_each_confirmation_independent(kernel):  # noqa: F811
    relay = os.getenv("TASK_KERNEL_TEST_RELAY_URL")
    broker = os.getenv("RELAY_TEST_BROKER_URL")
    bad = os.getenv("RELAY_TEST_BAD_BROKER_URL")
    if not relay or not broker or not bad:
        pytest.skip("requires isolated PostgreSQL and Redis")
    _, database, provisioner, (fixture, _) = kernel
    async with database.session() as session:
        tasks = [
            (await TaskManager(session, fixture[0]).create(creation(fixture))).task
            for _ in range(3)
        ]
    engine = create_async_engine(relay, hide_parameters=True)
    repository = RelayRepository(engine)
    queue = "travel.harness.relay_test"
    try:
        batch = {
            claim.payload["aggregate_id"]: claim for claim in await repository.claim("mixed", 16)
        }
        selected = [batch[str(task.id)] for task in tasks]

        async def deliver(claim, url):
            attempt = await repository.reserve(claim, "mixed")
            assert attempt is not None
            async with Publisher(SecretStr(url)).prepare(
                EventMessage.model_validate(claim.payload)
            ) as prepared:
                assert prepared is not None and await repository.start(claim, "mixed", attempt)
                result, error = await prepared.send()
            assert await repository.finalize(claim, "mixed", attempt, result, error)
            return result, attempt

        async with (
            withheld_publish_reply(broker) as (proxy, forwarded),
            Redis.from_url(broker) as r,
        ):
            try:
                outcomes = await asyncio.gather(
                    *(
                        deliver(c, url)
                        for c, url in zip(selected, (broker, bad, proxy), strict=True)
                    )
                )
                assert [result for result, _ in outcomes] == [
                    PublishResult.PUBLISHED,
                    PublishResult.FAILED_CONFIRMED,
                    PublishResult.PUBLISH_UNKNOWN,
                ]
                assert forwarded.is_set() and await r.llen(queue) == 2
            finally:
                await r.delete(queue)
        next_events = set()
        for claim, (_, attempt), status, budget in zip(
            selected,
            outcomes,
            ("PUBLISHED", "PENDING", "PENDING"),
            ("SPENT", "RELEASED", "SPENT"),
            strict=True,
        ):
            async with provisioner.begin() as connection:
                await connection.execute(text("SET LOCAL ROLE relay_function_owner"))
                row = await connection.execute(
                    text(
                        "SELECT e.status,e.claim_token,a.status,a.budget_state,"
                        "a.confirm_retry_count "
                        "FROM outbox_events e JOIN outbox_publish_attempts a USING (tenant_id) "
                        "WHERE e.id=:event AND a.event_id=e.id AND a.attempt_id=:attempt"
                    ),
                    {"event": claim.event_id, "attempt": attempt},
                )
                assert row.one() == (status, None, "FINALIZED", budget, 0)
                if status == "PENDING":
                    next_events.add(claim.event_id)
                    await connection.execute(
                        text(
                            "UPDATE outbox_events SET available_at=clock_timestamp() WHERE id=:id"
                        ),
                        {"id": claim.event_id},
                    )
        next_batch = {claim.event_id for claim in await repository.claim("mixed-retry", 16)}
        assert next_events <= next_batch
        assert selected[0].event_id not in next_batch
    finally:
        await engine.dispose()

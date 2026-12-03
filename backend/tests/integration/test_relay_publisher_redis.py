"""以独立 Redis Broker 和握手阻断代理验证 Relay 发布边界。"""

import asyncio
import json
import os
from contextlib import asynccontextmanager, suppress
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from pydantic import SecretStr
from redis.asyncio import Redis

from app.harness.relay_publisher import EventMessage, Publisher, PublishResult

pytestmark = pytest.mark.anyio


def event_message() -> EventMessage:
    """构造隔离队列定位信息。"""
    return EventMessage(
        event_id=str(uuid4()),
        event_type="task.created",
        aggregate_type="TASK",
        aggregate_id=str(uuid4()),
        schema_version=1,
    )


async def test_relay_publisher_same_id_success_and_auth_error():
    url = os.getenv("RELAY_TEST_BROKER_URL")
    bad_url = os.getenv("RELAY_TEST_BAD_BROKER_URL")
    if not url or not bad_url:
        pytest.skip("requires isolated Redis Broker with authentication")
    event = event_message()
    publisher = Publisher(SecretStr(url))
    queue = "travel.harness.relay_test"
    async with Redis.from_url(url) as broker:
        assert await broker.llen(queue) == 0
        try:
            assert await publisher.publish(event) == (PublishResult.PUBLISHED, None)
            assert await publisher.publish(event) == (PublishResult.PUBLISHED, None)
            assert await Publisher(SecretStr(bad_url)).publish(event) == (
                PublishResult.FAILED_CONFIRMED,
                "BROKER_AUTH_FAILED",
            )
            messages = await broker.lrange(queue, 0, -1)
            assert [json.loads(message)["headers"]["id"] for message in messages] == [
                event.event_id,
                event.event_id,
            ]
        finally:
            await broker.delete(queue)


async def test_redis_pre_dispatch_timeout_proves_no_publish():
    received = asyncio.Event()
    closed = asyncio.Event()

    async def block_reply(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            if await reader.read(8192):
                received.set()
                await reader.read()
        finally:
            writer.close()
            await writer.wait_closed()
            closed.set()

    server = await asyncio.start_server(block_reply, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        publisher = Publisher(SecretStr(f"redis://127.0.0.1:{port}/0"))
        assert await publisher.publish(event_message(), 5) == (
            PublishResult.NOT_ATTEMPTED,
            "BROKER_NOT_REACHED",
        )
        assert received.is_set()
        await asyncio.wait_for(closed.wait(), timeout=2)


@asynccontextmanager
async def withheld_publish_reply(url):
    """转发到真实 Redis，仅扣留 LPUSH 之后的应答。"""
    parsed = urlsplit(url)
    forwarded = asyncio.Event()

    async def drop_publish_reply(
        client: asyncio.StreamReader, client_writer: asyncio.StreamWriter
    ) -> None:
        broker, broker_writer = await asyncio.open_connection(parsed.hostname, parsed.port)
        drop = asyncio.Event()

        async def forward_request() -> None:
            tail = b""
            with suppress(ConnectionError):
                while chunk := await client.read(8192):
                    if b"\r\nLPUSH\r\n" in (tail + chunk).upper():
                        drop.set()
                    tail = chunk[-16:]
                    broker_writer.write(chunk)
                    await broker_writer.drain()
                    if drop.is_set():
                        forwarded.set()

        async def forward_response() -> None:
            with suppress(ConnectionError):
                while chunk := await broker.read(8192):
                    if not drop.is_set():
                        client_writer.write(chunk)
                        await client_writer.drain()

        async with asyncio.TaskGroup() as tasks:
            request = tasks.create_task(forward_request())
            response = tasks.create_task(forward_response())
            try:
                await asyncio.wait([request, response], return_when=asyncio.FIRST_COMPLETED)
            finally:
                request.cancel()
                response.cancel()
                broker_writer.close()
                client_writer.close()

    server = await asyncio.start_server(drop_publish_reply, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    proxy = parsed._replace(netloc=f":{parsed.password}@127.0.0.1:{port}").geturl()
    async with server:
        yield proxy, forwarded


async def test_relay_publish_timeout_remains_unknown_after_broker_accepts():
    url = os.getenv("RELAY_TEST_BROKER_URL")
    if not url:
        pytest.skip("requires isolated Redis Broker")
    queue = "travel.harness.relay_test"
    message = event_message()
    async with withheld_publish_reply(url) as (proxy, forwarded), Redis.from_url(url) as broker:
        try:
            outcome, _ = await Publisher(SecretStr(proxy)).publish(message)
            assert outcome == PublishResult.PUBLISH_UNKNOWN
            assert forwarded.is_set()
            assert await broker.llen(queue) == 1
            item = await broker.lindex(queue, 0)
            assert json.loads(item)["headers"]["id"] == message.event_id
        finally:
            await broker.delete(queue)

"""真实 PostgreSQL 与 Celery ingress。测试库保留 3.3-B 真实权限。"""

import asyncio
import json
import os
import re
import sys
from contextlib import asynccontextmanager
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import pytest
from celery import Celery
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from test_task_kernel_postgres import creation, kernel  # noqa: F401

from app.harness.relay_publisher import EventMessage, Publisher, PublishResult
from app.harness.task_manager import TaskManager
from app.workers.consumer import EntryMetrics, WorkerConsumer
from app.workers.entry_context import current_tenant
from app.workers.entry_errors import (
    DatabaseLocatorUnavailable,
    EventIdentityMismatch,
    EventNotFound,
    TenantResolutionFailed,
    WorkerIdentityUnauthorized,
    WorkerRuntimeNotReady,
)
from app.workers.entry_identity import WorkerLocator
from app.workers.entry_probe import ProbeSettings, create_entry_app
from app.workers.event_envelope import ENTRY_QUEUE, ENTRY_TASK

pytestmark = pytest.mark.anyio


@pytest.fixture
async def published_events(kernel):  # noqa: F811
    """通过真实 TaskManager 建立事件。仅管理员夹具模拟 Broker 已确认状态。"""
    admin = os.getenv("TASK_KERNEL_TEST_ADMIN_URL")
    if not admin:
        pytest.skip("requires isolated PostgreSQL test fixtures")
    _, database, _, fixtures = kernel
    engine = create_async_engine(admin, hide_parameters=True)
    events = []
    try:
        async with database.session() as session:
            for fixture in fixtures:
                task = (await TaskManager(session, fixture[0]).create(creation(fixture))).task
                async with engine.begin() as connection:
                    payload = await connection.scalar(
                        text(
                            "UPDATE outbox_events "
                            "SET status='PUBLISHED',published_at=clock_timestamp()"
                            " WHERE tenant_id=:tenant AND task_id=:task RETURNING payload"
                        ),
                        {"tenant": fixture[0].tenant_id, "task": task.id},
                    )
                events.append((fixture[0].tenant_id, EventMessage.model_validate(payload)))
        yield events
        async with engine.connect() as connection:
            for tenant, event in events:
                state = await connection.execute(
                    text(
                        "SELECT t.status,t.version,e.status,e.publish_attempts,"
                        "(SELECT count(*) FROM agent_tasks WHERE tenant_id=:tenant) "
                        "FROM agent_tasks t JOIN outbox_events e ON e.tenant_id=t.tenant_id "
                        "AND e.task_id=t.id WHERE t.tenant_id=:tenant AND e.id=:event"
                    ),
                    {"tenant": tenant, "event": event.event_id},
                )
                assert state.one() == ("PENDING", 1, "PUBLISHED", 0, 1)
    finally:
        await engine.dispose()


async def test_worker_locator_roles_and_trusted_tenant(published_events):
    urls = [
        os.getenv(f"TASK_KERNEL_TEST_{role}_URL")
        for role in ("DISPATCH", "DATABASE", "RELAY", "OPERATOR")
    ]
    if not all(urls):
        pytest.skip("requires all isolated PostgreSQL service roles")
    tenant, event = published_events[0]
    other_tenant, other = published_events[1]
    engines = [create_async_engine(url, hide_parameters=True) for url in urls]
    worker, *denied = engines
    statement = text("SELECT * FROM dispatch_api.resolve_outbox(:event)")
    params = {"event": UUID(event.event_id)}
    try:
        async with worker.connect() as connection:
            row = (await connection.execute(statement, params)).mappings().one()
            assert set(row) == {
                "tenant_id",
                "aggregate_id",
                "event_type",
                "aggregate_type",
                "schema_version",
                "eligible",
            }
            assert row["tenant_id"] == tenant
        for engine in denied:
            async with engine.connect() as connection:
                with pytest.raises(DBAPIError) as error:
                    await connection.execute(statement, params)
                assert error.value.orig.sqlstate == "42501"
            with pytest.raises(WorkerIdentityUnauthorized):
                await WorkerLocator(engine, tenant).resolve(event)
        for statement_to_deny in (
            "SELECT id FROM agent_tasks",
            "SELECT id FROM outbox_events",
            "SELECT attempt_id FROM outbox_publish_attempts",
            "UPDATE agent_tasks SET status='PENDING' WHERE false",
            "UPDATE outbox_events SET status='PENDING' WHERE false",
            "UPDATE outbox_publish_attempts SET status='RESERVED' WHERE false",
        ):
            async with worker.connect() as connection:
                with pytest.raises(DBAPIError) as error:
                    await connection.execute(text(statement_to_deny))
                assert error.value.orig.sqlstate == "42501"
        locator = WorkerLocator(worker, tenant)
        consumer = WorkerConsumer(locator, EntryMetrics(), "integration")
        result = await consumer.validate_delivery(event.model_dump(), event.event_id, ENTRY_QUEUE)
        assert (result.event_id, result.tenant_id, result.aggregate_id) == (
            UUID(event.event_id),
            tenant,
            UUID(event.aggregate_id),
        )
        assert current_tenant() is None
        with pytest.raises(TenantResolutionFailed):
            await locator.resolve(other)
        assert (await WorkerLocator(worker, other_tenant).resolve(other)).tenant_id == other_tenant
        with pytest.raises(EventNotFound):
            await locator.resolve(event.model_copy(update={"event_id": str(uuid4())}))
        with pytest.raises(EventIdentityMismatch):
            await locator.resolve(event.model_copy(update={"aggregate_id": str(uuid4())}))
        with pytest.raises(WorkerRuntimeNotReady):
            consumer.execute_business()
        assert current_tenant() is None
        dead = create_async_engine(make_url(urls[0]).set(port=1), hide_parameters=True)
        try:
            with pytest.raises(DatabaseLocatorUnavailable):
                await WorkerLocator(dead, tenant).resolve(event)
        finally:
            await dead.dispose()
        print("PostgreSQL Locator: dedicated login allowed, three other roles denied, row scope OK")
    finally:
        for engine in engines:
            await engine.dispose()


@pytest.fixture
async def isolated_broker_identity():
    """从隔离容器控制面取得实际实例 ID，独立于待校验的网络地址。"""
    broker = os.getenv("RELAY_TEST_BROKER_URL")
    container = os.getenv("RELAY_TEST_REDIS_CONTAINER")
    if not broker or not container:
        pytest.skip("requires the dedicated Redis test container")
    assert re.fullmatch(r"travel-relay-schema-[0-9a-f]{8}-redis", container)
    url = urlsplit(broker)
    process = await asyncio.create_subprocess_exec(
        "docker",
        "exec",
        "-e",
        "REDISCLI_AUTH",
        container,
        "redis-cli",
        "INFO",
        "server",
        env={**os.environ, "REDISCLI_AUTH": url.password or ""},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    output, _ = await asyncio.wait_for(process.communicate(), 15)
    identity = re.search(rb"(?m)^run_id:([0-9a-f]{40})\r?$", output)
    assert process.returncode == 0 and identity is not None
    return (f"{url.hostname}:{url.port}",), identity[1].decode()


async def test_real_broker_instance_starts_only_with_provisioned_identity(
    isolated_broker_identity, tmp_path
):
    endpoints, run_id = isolated_broker_identity
    database = os.getenv("TASK_KERNEL_TEST_DISPATCH_URL")
    if not database:
        pytest.skip("requires isolated Worker DB configuration")
    settings = ProbeSettings(
        worker_entry_isolated=True,
        worker_entry_database_url=SecretStr(database),
        worker_entry_broker_url=SecretStr(os.environ["RELAY_TEST_BROKER_URL"]),
        worker_entry_broker_allowlist=endpoints,
        worker_entry_broker_run_id=SecretStr(run_id),
        worker_entry_tenant_id=uuid4(),
        worker_entry_metrics_path=tmp_path / "broker-entry.prom",
    )
    app = await asyncio.to_thread(create_entry_app, settings)
    app.close()
    assert settings.worker_entry_metrics_path.exists()
    for wrong in ("", "1" * 40 if run_id != "1" * 40 else "2" * 40):
        with pytest.raises(WorkerRuntimeNotReady):
            await asyncio.to_thread(
                create_entry_app,
                settings.model_copy(update={"worker_entry_broker_run_id": SecretStr(wrong)}),
            )
    print("Real isolation broker: matching run_id allowed; missing and non-matching IDs rejected")


async def test_isolated_celery_worker_receives_real_relay_messages(
    published_events, tmp_path, isolated_broker_identity
):
    broker = os.getenv("RELAY_TEST_BROKER_URL")
    database = os.getenv("TASK_KERNEL_TEST_DISPATCH_URL")
    if not broker or not database:
        pytest.skip("requires isolated Redis and PostgreSQL")
    tenant, event = published_events[0]
    _, foreign = published_events[1]
    endpoints, run_id = isolated_broker_identity
    client = Celery("worker-entry-test-publisher", broker=broker, set_as_current=False)

    @asynccontextmanager
    async def worker(dsn, name):
        metrics = tmp_path / f"{name}.prom"
        log = tmp_path / f"{name}.log"
        with log.open("wb") as output:
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "app.workers.entry_probe",
                env={
                    **os.environ,
                    "WORKER_ENTRY_ISOLATED": "true",
                    "WORKER_ENTRY_DATABASE_URL": dsn,
                    "WORKER_ENTRY_BROKER_URL": broker,
                    "WORKER_ENTRY_BROKER_ALLOWLIST": json.dumps(endpoints),
                    "WORKER_ENTRY_BROKER_RUN_ID": run_id,
                    "WORKER_ENTRY_TENANT_ID": str(tenant),
                    "WORKER_ENTRY_METRICS_PATH": str(metrics),
                },
                stdout=output,
                stderr=output,
            )
            try:
                yield metrics, log
            finally:
                if process.returncode is None:
                    process.terminate()
                await process.wait()

                # 保留真实 Worker 诊断，先移除连接地址、Broker 身份和敏感参数。
                if log.exists():
                    raw = log.read_text(encoding="utf-8", errors="replace")
                    raw = raw.replace(run_id, "[broker-id]")
                    for url in (broker, database, dsn):
                        raw = raw.replace(url, "[connection-url]")
                    raw = re.sub(
                        r"(?:rediss?|postgres(?:ql)?(?:\+asyncpg)?)://[^\s\x22']+",
                        "[connection-url]",
                        raw,
                    )
                    print(f"WORKER_CHILD {name} exit={process.returncode}\n{raw}")

    async def await_count(metrics, total):
        async with asyncio.timeout(25):
            while True:
                try:
                    output = metrics.read_text(encoding="utf-8")
                except FileNotFoundError:
                    pass
                except PermissionError:
                    if os.name != "nt":
                        raise
                    # Windows 下读取可能撞上 Worker 原子发布指标文件，仍在原有时限内重试。
                else:
                    if f"worker_message_received_total {total}\n" in output:
                        return output
                await asyncio.sleep(0.1)

    def send(payload, task_id):
        client.send_task(
            ENTRY_TASK,
            kwargs={"event": payload},
            task_id=task_id,
            queue=ENTRY_QUEUE,
            retry=False,
            ignore_result=True,
        )

    def read_records(log):
        return [
            json.loads(line[line.index('{"timestamp":') :])
            for line in log.read_text(encoding="utf-8", errors="replace").splitlines()
            if '{"timestamp":' in line and '"validation_result":' in line
        ]

    async def await_records(log, total):
        async with asyncio.timeout(10):
            while len(records := read_records(log)) < total:
                await asyncio.sleep(0.05)
        return records

    try:
        configuration = ProbeSettings(
            worker_entry_database_url=SecretStr(database),
            worker_entry_broker_url=SecretStr(broker),
            worker_entry_broker_allowlist=endpoints,
            worker_entry_broker_run_id=SecretStr(run_id),
            worker_entry_tenant_id=tenant,
            worker_entry_metrics_path=tmp_path / "disabled.prom",
        )
        with pytest.raises(WorkerRuntimeNotReady):
            create_entry_app(configuration)
        async with worker(database, "live") as (metrics, log):
            for _ in range(2):
                assert await Publisher(SecretStr(broker)).publish(event) == (
                    PublishResult.PUBLISHED,
                    None,
                )
            print("RELAY published=2; isolated broker publish returned PUBLISHED")
            send({**event.model_dump(), "tenant_id": str(tenant)}, event.event_id)
            send(event.model_dump(), "worker-test-id-must-not-be-logged")
            send(foreign.model_dump(), foreign.event_id)
            missing = str(uuid4())
            send({**event.model_dump(), "event_id": missing}, missing)
            client.send_task(
                "harness.unregistered",
                kwargs={"body": "worker-test-body-must-not-be-logged"},
                queue=ENTRY_QUEUE,
                retry=False,
                ignore_result=True,
            )
            output = await await_count(metrics, 7)
            assert "worker_message_validation_failed_total 3" in output
            assert "worker_identity_rejected_total 1" in output
            assert "worker_locator_failure_total 2" in output
            assert "worker_locator_duration_seconds_count 4" in output
            assert str(tenant) not in output and "{" not in output
            records = await await_records(log, 6)
        accepted = [r for r in records if r.get("outcome") == "validated_only"]
        assert [r["event_id"] for r in accepted] == [event.event_id, event.event_id]
        assert {r.get("error_code") for r in records if "error_code" in r} == {
            "InvalidEventEnvelope",
            "EventIdentityMismatch",
            "TenantResolutionFailed",
            "EventNotFound",
        }
        bad = make_url(database).set(port=1).render_as_string(hide_password=False)
        async with worker(bad, "database-unavailable") as (metrics, dead_log):
            send(event.model_dump(), event.event_id)
            assert "worker_locator_failure_total 1" in await await_count(metrics, 1)
            failed_records = await await_records(dead_log, 1)
        assert [r.get("error_code") for r in failed_records] == ["DatabaseLocatorUnavailable"]
        assert str(tenant) not in log.read_text(encoding="utf-8", errors="replace")
        assert "worker-test-body-must-not-be-logged" not in log.read_text(
            encoding="utf-8", errors="replace"
        )
        assert "worker-test-id-must-not-be-logged" not in log.read_text(
            encoding="utf-8", errors="replace"
        )
        print("Celery Redis: two original IDs validated only; five rejected; DB outage rejected")
        print(json.dumps(accepted[0], ensure_ascii=False))
        print(output)
    finally:
        client.close()

"""以隔离 PostgreSQL 验证消费角色、RLS、事务和真实并发。"""

import asyncio
import os
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_task_kernel_postgres import kernel  # noqa: F401
from test_worker_entry_postgres import published_events  # noqa: F401

from app.infrastructure.database.tenant_context import AuthenticatedTenant, tenant_transaction
from app.workers.consumer import EntryMetrics, WorkerConsumer
from app.workers.entry_context import current_tenant, worker_tenant
from app.workers.entry_identity import LocatedEvent, WorkerLocator
from app.workers.event_envelope import ENTRY_QUEUE
from app.workers.receipt_models import ReceiptRejection, ReceiptStatus
from app.workers.receipt_repository import (
    CompletionEvidence,
    InvalidReceiptTransition,
    ReceiptRepository,
    ReceiptTransition,
)
from app.workers.receipt_service import ReceiptService

pytestmark = pytest.mark.anyio


@pytest.fixture
async def receipts(published_events):  # noqa: F811
    """映射独立租户登录，容器隔离允许管理员控制测试夹具。"""
    names = ("ADMIN", "DISPATCH", "RECEIPT_A", "RECEIPT_B")
    urls = [os.getenv(f"TASK_KERNEL_TEST_{name}_URL") for name in names]
    if not all(urls):
        pytest.skip("requires isolation verifier with -WorkerReceipt")
    admin, locator, *writers = [create_async_engine(url, hide_parameters=True) for url in urls]
    try:
        async with admin.begin() as conn:
            for (tenant, _), writer in zip(published_events, writers, strict=True):
                await conn.execute(
                    text("""
                        INSERT INTO worker_receipt_tenants (login_name, tenant_id)
                        VALUES (:name, :tenant)
                        ON CONFLICT(login_name) DO UPDATE SET tenant_id=excluded.tenant_id
                    """),
                    {"name": writer.url.username, "tenant": tenant},
                )
        yield admin, locator, writers, published_events
    finally:
        async with admin.begin() as conn:
            for tenant, _ in published_events:
                await conn.execute(
                    text("DELETE FROM worker_receipts WHERE tenant_id=:tenant"), {"tenant": tenant}
                )
                await conn.execute(
                    text("DELETE FROM worker_receipt_evidence WHERE tenant_id=:tenant"),
                    {"tenant": tenant},
                )
                await conn.execute(
                    text("DELETE FROM worker_receipt_tenants WHERE tenant_id=:tenant"),
                    {"tenant": tenant},
                )
        for engine in (admin, locator, *writers):
            await engine.dispose()


def service(locator, writer, tenant, verifier=None):
    return ReceiptService(
        WorkerConsumer(WorkerLocator(locator, tenant), EntryMetrics(), "test"),
        async_sessionmaker(writer),
        uuid4(),
        verifier,
    )


def args(event):
    return event.model_dump(), event.event_id, ENTRY_QUEUE


@pytest.mark.parametrize("worker_count", [2, 10])
async def test_concurrent_registration_and_cas(receipts, worker_count):
    admin, locator, (writer, _), ((tenant, event), _) = receipts
    workers = [service(locator, writer, tenant) for _ in range(worker_count)]
    gate = asyncio.Barrier(worker_count)

    async def register(worker):
        await gate.wait()
        return await worker.receive(*args(event))

    async with admin.begin() as connection:
        await connection.execute(
            text("SELECT id FROM outbox_events WHERE id=:id FOR UPDATE"),
            {"id": UUID(event.event_id)},
        )
        pending = asyncio.gather(*(register(worker) for worker in workers))
        async with asyncio.timeout(6), admin.connect() as monitor:
            while True:
                await monitor.execute(text("SELECT pg_stat_clear_snapshot()"))
                if await monitor.scalar(
                    text("""
                        SELECT EXISTS (
                            SELECT 1 FROM pg_stat_activity
                            WHERE usename='receipt_test_a' AND wait_event_type='Lock'
                              AND cardinality(pg_blocking_pids(pid)) > 0
                        )
                    """)
                ):
                    break
                await asyncio.sleep(0.02)
            print(f"Observed PostgreSQL Outbox row lock wait, workers={worker_count}")
    results = await pending
    assert sorted(outcome for outcome, _ in results) == [
        *(["ALREADY_RECEIVED"] * (worker_count - 1)),
        "CREATED",
    ]
    assert len({receipt.id for _, receipt in results}) == 1

    gate = asyncio.Barrier(worker_count)

    async def advance(worker):
        await gate.wait()
        return await worker.transition(
            *args(event), ReceiptTransition(ReceiptStatus.RECEIVED, ReceiptStatus.PROCESSING)
        )

    results = await asyncio.gather(*(advance(worker) for worker in workers), return_exceptions=True)
    assert sum(not isinstance(result, Exception) for result in results) == 1
    assert (
        sum(isinstance(result, InvalidReceiptTransition) for result in results) == worker_count - 1
    )
    assert current_tenant() is None
    print(f"Exactly one Receipt insert and one state CAS, workers={worker_count}")


async def test_states_queries_and_transaction_rollback(receipts):
    admin, locator, (writer, _), ((tenant, event), _) = receipts
    located = await WorkerLocator(locator, tenant).resolve(event)
    assert current_tenant() is None
    sessions = async_sessionmaker(writer)
    with pytest.raises(RuntimeError, match="rollback"):
        async with sessions() as session:
            with worker_tenant(located) as context:
                async with tenant_transaction(session, context):
                    repo = ReceiptRepository(session, located, uuid4())
                    record, created = await repo.apply()
                    assert created and await repo.get(record.id) == record
                    raise RuntimeError("rollback")
    assert current_tenant() is None
    async with writer.connect() as connection:
        assert (
            await connection.scalar(text("SELECT nullif(current_setting('app.tenant_id',true),'')"))
            is None
        )

    token = uuid4()

    async def verified(provided_event, evidence):
        return provided_event == located and evidence.evidence_id == token

    worker = service(locator, writer, tenant, verified)
    outcome, record = await worker.receive(*args(event))
    assert outcome == "CREATED"
    processing = await worker.transition(
        *args(event), ReceiptTransition(ReceiptStatus.RECEIVED, ReceiptStatus.PROCESSING)
    )
    assert record.received_at <= processing.processing_started_at
    with pytest.raises(InvalidReceiptTransition):
        await worker.transition(
            *args(event),
            ReceiptTransition(
                ReceiptStatus.PROCESSING,
                ReceiptStatus.COMPLETED,
                evidence=CompletionEvidence(uuid4()),
            ),
        )
    with pytest.raises(InvalidReceiptTransition):
        await worker.transition(
            *args(event),
            ReceiptTransition(
                ReceiptStatus.PROCESSING,
                ReceiptStatus.COMPLETED,
                evidence=CompletionEvidence(token),
            ),
        )
    async with admin.begin() as connection:
        await connection.execute(
            text("""
                INSERT INTO worker_receipt_evidence (tenant_id, event_id, evidence_id)
                VALUES (:tenant, :event, :proof)
            """),
            {"tenant": tenant, "event": located.event_id, "proof": token},
        )
    completed = await worker.transition(
        *args(event),
        ReceiptTransition(
            ReceiptStatus.PROCESSING, ReceiptStatus.COMPLETED, evidence=CompletionEvidence(token)
        ),
    )
    assert completed.completed_at >= processing.processing_started_at
    assert await worker.receive(*args(event)) == ("ALREADY_COMPLETED", completed)
    assert current_tenant() is None


async def test_different_tenants_rls_and_role_boundaries(receipts):
    admin, locator, (a, b), ((tenant_a, first), (tenant_b, second)) = receipts
    first_worker = service(locator, a, tenant_a)
    second_worker = service(locator, b, tenant_b)
    gate = asyncio.Barrier(2)

    async def register(worker, event):
        await gate.wait()
        return await worker.receive(*args(event))

    results = await asyncio.gather(register(first_worker, first), register(second_worker, second))
    assert [result for result, _ in results] == ["CREATED", "CREATED"]
    assert await first_worker.receive(*args(second)) == ("INVALID_EVENT", None)
    rejected = await second_worker.transition(
        *args(second),
        ReceiptTransition(
            ReceiptStatus.RECEIVED,
            ReceiptStatus.TERMINAL_REJECTED,
            reason=ReceiptRejection.EXECUTION_NOT_PERMITTED,
        ),
    )
    assert rejected.rejected_at is not None and rejected.completed_at is None
    assert await second_worker.receive(*args(second)) == ("ALREADY_TERMINAL_REJECTED", rejected)

    for engine in (a, locator):
        for sql in (
            "UPDATE worker_receipts SET status='PROCESSING' WHERE false",
            "DELETE FROM worker_receipts WHERE false",
            "SELECT id FROM worker_receipts",
        ):
            async with engine.connect() as connection:
                with pytest.raises(DBAPIError) as error:
                    await connection.execute(text(sql))
                assert error.value.orig.sqlstate == "42501"
    async with a.begin() as connection:
        await connection.execute(
            text("SELECT set_config('app.tenant_id',:v,true)"), {"v": str(tenant_b)}
        )
        with pytest.raises(DBAPIError) as error:
            await connection.execute(
                text("SELECT * FROM relay_api.read_receipt(:tenant,:event,NULL)"),
                {"tenant": tenant_b, "event": UUID(second.event_id)},
            )
        assert error.value.orig.sqlstate == "42501"
    async with admin.begin() as connection:
        assert (
            await connection.execute(
                text("""
            SELECT relrowsecurity,relforcerowsecurity FROM pg_class
                    WHERE oid='worker_receipts'::regclass
        """)
            )
        ).one() == (True, True)
        await connection.execute(text("SET LOCAL ROLE relay_function_owner"))
        assert await connection.scalar(text("SELECT count(*) FROM worker_receipts")) == 0
        await connection.execute(
            text("SELECT set_config('app.tenant_id',:v,true)"), {"v": str(tenant_a)}
        )
        assert list(await connection.scalars(text("SELECT tenant_id FROM worker_receipts"))) == [
            tenant_a
        ]
    print("FORCE RLS verified, cross-tenant role denied, direct SELECT/UPDATE/DELETE denied")


async def test_connection_failure_does_not_create_terminal_receipt(receipts):
    _, locator, (writer, _), ((tenant, event), _) = receipts
    unavailable = create_async_engine(make_url(writer.url).set(port=1), hide_parameters=True)
    try:
        assert await service(locator, unavailable, tenant).receive(*args(event)) == (
            "RETRYABLE_ERROR",
            None,
        )
        assert current_tenant() is None
        outcome, receipt = await service(locator, writer, tenant).receive(*args(event))
        assert outcome == "CREATED" and receipt.status == ReceiptStatus.RECEIVED
    finally:
        await unavailable.dispose()


async def test_database_unique_fk_check_and_outbox_identity(receipts):
    admin, locator, (writer, _), ((tenant, event), (other_tenant, _)) = receipts
    worker = service(locator, writer, tenant)
    assert (await worker.receive(*args(event)))[0] == "CREATED"
    bogus = LocatedEvent(UUID(event.event_id), tenant, uuid4())
    async with async_sessionmaker(writer)() as session:
        with pytest.raises(DBAPIError) as error:
            async with tenant_transaction(session, AuthenticatedTenant(bogus.tenant_id)):
                await ReceiptRepository(session, bogus, uuid4()).apply()
        assert error.value.orig.sqlstate == "P3201"

    for fixture_tenant, event_id, status, expected in (
        (tenant, UUID(event.event_id), "RECEIVED", "23505"),
        (other_tenant, uuid4(), "RECEIVED", "23503"),
        (tenant, uuid4(), "COMPLETED", "23514"),
    ):
        with pytest.raises(DBAPIError) as error:
            async with admin.begin() as connection:
                await connection.execute(
                    text("""
                    INSERT INTO worker_receipts (tenant_id,id,event_id,task_id,status,worker_id,
                                                 received_at,updated_at)
                    VALUES (:tenant,gen_random_uuid(),:event,:task,:status,
                                gen_random_uuid(),now(),now())
                """),
                    {
                        "tenant": fixture_tenant,
                        "event": event_id,
                        "status": status,
                        "task": UUID(event.aggregate_id),
                    },
                )
        assert error.value.orig.sqlstate == expected
    print("Database enforced unique event ID, composite foreign key and lifecycle CHECK")


async def test_completion_evidence_database_foreign_key(receipts):
    """直接写表验证外键，独立于受限函数的证据存在性检查。"""
    admin, locator, (writer, other_writer), ((tenant, event), (other_tenant, other)) = receipts
    worker = service(locator, writer, tenant)
    _, received = await worker.receive(*args(event))
    assert received.evidence_id is None
    processing = await worker.transition(
        *args(event), ReceiptTransition(ReceiptStatus.RECEIVED, ReceiptStatus.PROCESSING)
    )
    assert processing.evidence_id is None
    other_worker = service(locator, other_writer, other_tenant)
    assert (await other_worker.receive(*args(other)))[1].evidence_id is None
    rejected = await other_worker.transition(
        *args(other),
        ReceiptTransition(
            ReceiptStatus.RECEIVED, ReceiptStatus.TERMINAL_REJECTED, ReceiptRejection.EVENT_REVOKED
        ),
    )
    assert rejected.evidence_id is None

    proof = uuid4()
    insert = text("""
        INSERT INTO worker_receipt_evidence (tenant_id, event_id, evidence_id)
        VALUES (:tenant, :event, :proof)
    """)
    own = {"tenant": tenant, "event": processing.event_id, "proof": proof}
    foreign = {"tenant": other_tenant, "event": UUID(other.event_id), "proof": proof}
    complete = text("""
        UPDATE worker_receipts SET status='COMPLETED', evidence_id=:proof,
            completed_at=statement_timestamp(), updated_at=statement_timestamp()
        WHERE tenant_id=:tenant AND event_id=:event
        RETURNING evidence_id
    """)

    async with admin.begin() as connection:
        await connection.execute(insert, foreign)
    for rejected_proof in (uuid4(), proof):
        with pytest.raises(DBAPIError) as error:
            async with admin.begin() as connection:
                await connection.execute(complete, {**own, "proof": rejected_proof})
        assert error.value.orig.sqlstate == "23503"
        assert (
            error.value.orig.__cause__.constraint_name == "fk_worker_receipts_completion_evidence"
        )

    async with admin.begin() as connection:
        await connection.execute(insert, own)
        assert await connection.scalar(complete, own) == proof
    with pytest.raises(DBAPIError) as error:
        async with admin.begin() as connection:
            await connection.execute(
                text("""
                    DELETE FROM worker_receipt_evidence
                    WHERE tenant_id=:tenant AND event_id=:event AND evidence_id=:proof
                """),
                own,
            )
    assert error.value.orig.sqlstate == "23503"
    assert error.value.orig.__cause__.constraint_name == "fk_worker_receipts_completion_evidence"
    print(
        "Composite FK: missing/foreign evidence rejected, valid proof pinned, NULL states allowed"
    )


async def test_processing_worker_instance_boundary(receipts):
    """同租户同数据库登录仍按应用实例绑定 CAS，命令不能传入 Worker 标识。"""
    admin, locator, (writer, _), ((tenant, event), _) = receipts
    event_id = UUID(event.event_id)
    proof = uuid4()

    async def verified(located, evidence):
        return located.event_id == event_id and evidence.evidence_id == proof

    async with admin.begin() as connection:
        await connection.execute(
            text("""
                INSERT INTO worker_receipt_evidence (tenant_id, event_id, evidence_id)
                VALUES (:tenant, :event, :proof)
            """),
            {"tenant": tenant, "event": event_id, "proof": proof},
        )
    worker_a = service(locator, writer, tenant, verified)
    worker_b = service(locator, writer, tenant, verified)
    _, received = await worker_a.receive(*args(event))
    processing = await worker_a.transition(
        *args(event), ReceiptTransition(ReceiptStatus.RECEIVED, ReceiptStatus.PROCESSING)
    )
    assert processing.worker_id == received.worker_id
    completion = ReceiptTransition(
        ReceiptStatus.PROCESSING, ReceiptStatus.COMPLETED, evidence=CompletionEvidence(proof)
    )
    with pytest.raises(InvalidReceiptTransition):
        await worker_b.transition(*args(event), completion)
    with pytest.raises(TypeError, match="worker_id"):
        await worker_b.transition(*args(event), completion, worker_id=processing.worker_id)
    assert await worker_b.receive(*args(event)) == ("ALREADY_PROCESSING", processing)
    completed = await worker_a.transition(*args(event), completion)
    assert completed.status is ReceiptStatus.COMPLETED
    assert completed.worker_id == processing.worker_id and completed.evidence_id == proof
    assert "worker_receipt_transition_total 2" in worker_a.render_metrics().splitlines()
    assert "worker_receipt_transition_total 0" in worker_b.render_metrics().splitlines()
    print("Same-login Worker B denied, Worker A completed, metrics isolated by instance")

"""通过真实 PostgreSQL 角色验证操作意图仓储与恢复。"""

import asyncio
import os
import sys
from contextlib import asynccontextmanager
from dataclasses import replace
from uuid import uuid4

import pytest
from alembic import command
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_side_effect_foundation_postgres import deployment  # noqa: F401
from test_task_kernel_postgres import kernel  # noqa: F401
from test_worker_entry_postgres import published_events  # noqa: F401
from test_worker_idempotency_postgres import (
    CONTRACT,
    KEYS,
    PARAMS,
    registry_db,  # noqa: F401
    service,
)

from app.infrastructure.database.tenant_context import AuthenticatedTenant, tenant_transaction
from app.workers.idempotency_contracts import OperationIdentity, RequestFingerprinter
from app.workers.operation_intent_repository import IntentMetrics, OperationIntentRepository
from app.workers.operation_intent_schema import (
    IntentBindingConflict,
    IntentConflict,
    IntentDraft,
    IntentFingerprintConflict,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
async def intents(deployment):  # noqa: F811
    url = os.getenv("TASK_KERNEL_TEST_INTENT_URL")
    if not url:
        pytest.skip("isolated Intent PostgreSQL login required")
    config, (admin, registry_db_engine, _, (owner, other)) = deployment
    engine = create_async_engine(url, hide_parameters=True)
    assert (engine.url.host, engine.url.port, engine.url.database) == (
        admin.url.host,
        admin.url.port,
        admin.url.database,
    )
    await asyncio.to_thread(command.upgrade, config, "20261203_16")
    tenant = AuthenticatedTenant(owner.tenant_id)
    binding = {"tenant": owner.tenant_id, "task": owner.owner_task_id}
    async with admin.begin() as conn:
        await conn.execute(
            text("""
            INSERT INTO worker_intent_task_grants(login_name,tenant_id,task_id)
            VALUES ('intent_test_a',:tenant,:task)
        """),
            binding,
        )
    metrics = IntentMetrics()

    @asynccontextmanager
    async def repo(task=owner.owner_task_id, context=tenant, key_version=1):
        async with async_sessionmaker(engine)() as session, tenant_transaction(session, context):
            yield OperationIntentRepository(
                session, context.tenant_id, task, RequestFingerprinter(key_version, KEYS), metrics
            )

    draft = IntentDraft(
        action_slot="flight",
        origin_event_id=owner.owner_event_id,
        intent_revision=1,
        parameter_contract_version="v1",
        parameter_snapshot_ref="snapshot:fixture",
        authorization_ref="auth:fixture",
        parameter_snapshot_version=1,
    )
    try:
        yield admin, registry_db_engine, owner, other, repo, draft, metrics
    finally:
        await engine.dispose()
        async with admin.begin() as conn:
            await conn.execute(
                text("DELETE FROM worker_operation_intents WHERE tenant_id=:tenant"), binding
            )
        await asyncio.to_thread(command.downgrade, config, "20261203_14")


async def test_create_duplicate_history_and_restore(intents):
    _, _, _, _, repo, draft, metrics = intents
    with pytest.raises(ValidationError):
        IntentDraft.model_validate({**draft.model_dump(), "operation_id": uuid4()})
    async with repo() as r:
        first = await r.create(draft, CONTRACT, PARAMS)
        assert await r.find(operation_id=first.operation_id) == first
        assert await r.find(action_slot=draft.action_slot, intent_revision=1) == first
        assert await r.create(draft, CONTRACT, PARAMS) == first
    async with repo(key_version=2) as r:
        assert await r.restore(draft.action_slot, 1, 1, CONTRACT, PARAMS) == first
        assert await r.create(draft, CONTRACT, PARAMS) == first
        with pytest.raises(IntentFingerprintConflict):
            await r.restore(draft.action_slot, 1, 2, CONTRACT, PARAMS)
        with pytest.raises(IntentFingerprintConflict):
            await r.create(draft, CONTRACT, {"amount": 9})
        with pytest.raises(IntentConflict):
            await r.create(
                draft.model_copy(update={"authorization_ref": "other"}), CONTRACT, PARAMS
            )
        assert await r.find(operation_id=first.operation_id) == first
        successor = await r.create(
            draft.model_copy(
                update={"intent_revision": 2, "supersedes_operation_id": first.operation_id}
            ),
            CONTRACT,
            {"amount": 9},
        )
        assert successor.operation_id != first.operation_id
        assert await r.find(action_slot=draft.action_slot, intent_revision=1) == first
        assert await r.restore(draft.action_slot, 2, 1, CONTRACT, {"amount": 9}) == successor
    # 新 Python 进程没有旧 Repository、连接池、指标或缓存。
    script = """
import asyncio, os, sys
from uuid import UUID
from pydantic import SecretBytes
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from app.infrastructure.database.tenant_context import AuthenticatedTenant, tenant_transaction
from app.workers.idempotency_contracts import OperationContract, RequestFingerprinter
from app.workers.operation_intent_repository import IntentMetrics, OperationIntentRepository

async def run():
    tenant, task = map(UUID, sys.argv[1:3])
    engine = create_async_engine(os.environ["TASK_KERNEL_TEST_INTENT_URL"], hide_parameters=True)
    try:
        async with async_sessionmaker(engine)() as session, tenant_transaction(
            session, AuthenticatedTenant(tenant)
        ):
            repo = OperationIntentRepository(
                session, tenant, task, RequestFingerprinter(1, {1: SecretBytes(b"a" * 32)}),
                IntentMetrics(),
            )
            contract = OperationContract(
                "REGISTRY_TEST", "FIXTURE", frozenset({"amount"}), contract_version="v1"
            )
            result = await repo.restore("flight", 1, 1, contract, {"amount": 5})
            print(result.operation_id)
    finally:
        await engine.dispose()

asyncio.run(run())
"""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        script,
        str(first.tenant_id),
        str(first.task_id),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        async with asyncio.timeout(20):
            output, _ = await process.communicate()
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    assert process.returncode == 0
    assert output.decode().strip() == str(first.operation_id)
    print("Fresh Python worker process recovered the same operation_id")
    assert "operation_intent_restore_total 2" in metrics.render()
    print("Stable operation_id across sessions/key rotation; immutable fingerprint and history")


async def test_concurrent_create_uses_one_database_row(intents):
    admin, _, owner, _, repo, draft, metrics = intents
    barrier = asyncio.Barrier(10)

    async def create():
        async with repo() as r:
            await barrier.wait()
            return await r.create(draft, CONTRACT, PARAMS)

    rows = await asyncio.gather(*(create() for _ in range(10)))
    assert len({r.operation_id for r in rows}) == 1
    async with admin.connect() as conn:
        assert (
            await conn.scalar(
                text("SELECT count(*) FROM worker_operation_intents WHERE tenant_id=:tenant"),
                {"tenant": owner.tenant_id},
            )
            == 1
        )
    assert "operation_intent_created_total 1" in metrics.render()
    assert "operation_intent_reused_total 9" in metrics.render()
    print("Ten concurrent submissions persisted one intent")


async def test_scope_and_direct_mutation_denied(intents):
    admin, _, owner, other, repo, draft, _ = intents
    async with repo() as r:
        intent = await r.create(draft, CONTRACT, PARAMS)
    for task, scope in (
        (uuid4(), AuthenticatedTenant(owner.tenant_id)),
        (other.owner_task_id, AuthenticatedTenant(other.tenant_id)),
    ):
        with pytest.raises(DBAPIError) as error:
            async with repo(task, scope) as r:
                await r.find(operation_id=intent.operation_id)
        assert error.value.orig.sqlstate == "42501"
    engine = create_async_engine(os.environ["TASK_KERNEL_TEST_INTENT_URL"], hide_parameters=True)
    try:
        for sql in (
            "SELECT operation_id FROM worker_operation_intents",
            "UPDATE worker_operation_intents SET request_fingerprint=decode('00','hex')",
            "UPDATE worker_operation_intents SET registry_id=NULL",
        ):
            with pytest.raises(DBAPIError) as error:
                async with engine.begin() as conn:
                    await conn.execute(text(sql))
            assert error.value.orig.sqlstate == "42501"
        async with admin.connect() as conn:
            assert await conn.scalar(
                text("""
                SELECT relrowsecurity AND relforcerowsecurity FROM pg_class
                WHERE oid='worker_operation_intents'::regclass
            """)
            )
    finally:
        await engine.dispose()


async def test_registry_binding_conflict_and_retry(intents):
    admin, registry_engine, owner, _, repo, draft, metrics = intents
    tenant = AuthenticatedTenant(owner.tenant_id)
    registry = service(registry_engine, active=2)
    async with repo() as r:
        created = await r.create(draft, CONTRACT, PARAMS)
    identity = OperationIdentity(
        owner.tenant_id, created.operation_id, owner.owner_task_id, owner.owner_event_id
    )
    wrong = (
        await registry.register_key(
            tenant,
            OperationIdentity(owner.tenant_id, uuid4(), owner.owner_task_id, owner.owner_event_id),
            CONTRACT,
            PARAMS,
        )
    ).entry
    correct = (await registry.register_key(tenant, identity, CONTRACT, PARAMS)).entry
    # 与真实登记同租户、同 Task、同摘要，故意替换其源事件测试 DB 边界。
    second = uuid4()
    async with admin.begin() as conn:
        await conn.execute(
            text("""
            INSERT INTO outbox_events (
                tenant_id,id,task_id,aggregate_id,aggregate_type,kind,event_key,schema_version,payload
            ) VALUES (
                :tenant,:event,:task,:task,'TASK','task.intent.fixture','intent:second',1,
                jsonb_build_object('event_id', CAST(:event AS uuid),
                    'event_type','task.intent.fixture','aggregate_type','TASK',
                    'aggregate_id',CAST(:task AS uuid),'schema_version',1)
            )
        """),
            {"tenant": owner.tenant_id, "task": owner.owner_task_id, "event": second},
        )
        await conn.execute(
            text("UPDATE worker_idempotency_keys SET owner_event_id=:event WHERE id=:id"),
            {"event": second, "id": correct.id},
        )
    try:
        async with repo() as r:
            for invalid in (wrong.id, correct.id):
                with pytest.raises(IntentBindingConflict):
                    await r.bind(created.operation_id, invalid, 1, CONTRACT, PARAMS)
            assert (await r.find(operation_id=created.operation_id)).registry_id is None
    finally:
        async with admin.begin() as conn:
            await conn.execute(
                text("UPDATE worker_idempotency_keys SET owner_event_id=:event WHERE id=:id"),
                {"event": owner.owner_event_id, "id": correct.id},
            )
            await conn.execute(text("DELETE FROM outbox_events WHERE id=:event"), {"event": second})
    async with repo() as r:
        bound = await r.bind(created.operation_id, correct.id, 1, CONTRACT, PARAMS)
        assert bound.registry_id == correct.id
        assert bound.request_fingerprint == created.request_fingerprint
        assert await r.bind(created.operation_id, correct.id, 1, CONTRACT, PARAMS) == bound
        with pytest.raises(IntentBindingConflict):
            await r.bind(created.operation_id, wrong.id, 1, CONTRACT, PARAMS)
    assert "operation_intent_binding_conflict_total 3" in metrics.render()
    print("Wrong Event/Registry rejected, valid retry binds with independently rotated HMAC")


async def test_database_disconnect_rolls_back_and_restores(intents):
    admin, _, owner, _, repo, draft, _ = intents
    # 用后端 PID 终止持久事务，验证真实断连而非模拟异常。
    engine = create_async_engine(os.environ["TASK_KERNEL_TEST_INTENT_URL"], hide_parameters=True)
    try:
        with pytest.raises(DBAPIError):
            async with (
                async_sessionmaker(engine)() as session,
                tenant_transaction(session, AuthenticatedTenant(owner.tenant_id)),
            ):
                r = OperationIntentRepository(
                    session,
                    owner.tenant_id,
                    owner.owner_task_id,
                    RequestFingerprinter(1, KEYS),
                    IntentMetrics(),
                )
                aborted = await r.create(draft, CONTRACT, PARAMS)
                pid = await session.scalar(text("SELECT pg_backend_pid()"))
                async with admin.begin() as conn:
                    assert await conn.scalar(
                        text("SELECT pg_terminate_backend(:pid, 5000)"), {"pid": pid}
                    )
                await session.execute(text("SELECT 1"))
    finally:
        await engine.dispose()
    async with repo() as r:
        assert await r.restore(draft.action_slot, 1, 1, CONTRACT, PARAMS) is None
        committed = await r.create(draft, CONTRACT, PARAMS)
        assert committed.operation_id != aborted.operation_id
    async with repo() as r:
        assert await r.restore(draft.action_slot, 1, 1, CONTRACT, PARAMS) == committed
    print("Terminated PostgreSQL transaction rolled back; reconnect restored committed identity")


async def test_historical_parameter_contract_is_required(intents):
    _, registry_engine, owner, _, repo, draft, _ = intents
    v1 = replace(CONTRACT, contract_version="v1")
    v2 = replace(CONTRACT, contract_version="v2")
    async with repo() as r:
        with pytest.raises(IntentFingerprintConflict, match="contract version mismatch"):
            await r.create(draft, v2, PARAMS)
        assert await r.find(action_slot=draft.action_slot, intent_revision=1) is None
        first = await r.create(draft, v1, PARAMS)
        assert await r.restore(draft.action_slot, 1, 1, v1, PARAMS) == first

    registry = service(registry_engine)
    identity = OperationIdentity(
        owner.tenant_id, first.operation_id, owner.owner_task_id, owner.owner_event_id
    )
    registered = await registry.register_key(
        AuthenticatedTenant(owner.tenant_id), identity, v1, PARAMS
    )
    async with repo(key_version=2) as r:
        assert await r.restore(draft.action_slot, 1, 1, v1, PARAMS) == first
        with pytest.raises(IntentFingerprintConflict, match="contract version mismatch"):
            await r.restore(draft.action_slot, 1, 1, v2, PARAMS)
        with pytest.raises(IntentFingerprintConflict, match="historical parameter contract"):
            await r.restore(draft.action_slot, 1, 1, None, PARAMS)
        with pytest.raises(IntentFingerprintConflict, match="contract version mismatch"):
            await r.bind(first.operation_id, registered.entry.id, 1, v2, PARAMS)
        assert await r.find(operation_id=first.operation_id) == first
        successor = await r.create(
            draft.model_copy(
                update={
                    "intent_revision": 2,
                    "parameter_contract_version": "v2",
                    "supersedes_operation_id": first.operation_id,
                }
            ),
            v2,
            PARAMS,
        )
        assert successor.parameter_contract_version == "v2"
        assert successor.operation_id != first.operation_id
        assert await r.restore(draft.action_slot, 2, 1, v2, PARAMS) == successor
        assert await r.find(operation_id=first.operation_id) == first
    print("Contract v1 restored after key rotation; v2 mismatch denied; v2 revision persisted")

"""在真实 PostgreSQL 验证台账登记、首条审计及角色边界。"""

import asyncio
import os
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
from alembic import command
from fixture_loader import load_fixture
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_operation_intent_postgres import intents  # noqa: F401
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
from app.workers.side_effect_repository import LedgerConflict, LedgerDraft, SideEffectRepository

pytestmark = pytest.mark.anyio


@pytest.fixture
async def ledger_setup(intents, deployment):  # noqa: F811
    """授权的真实登录调用数据库函数，管理员只准备隔离夹具。"""
    url = os.getenv("TASK_KERNEL_TEST_LEDGER_REPOSITORY_URL")
    if not url:
        pytest.skip("isolated Ledger database login required")
    config, _ = deployment
    admin, registry_db_engine, owner, other, intent_repo, draft, _ = intents
    tenant = AuthenticatedTenant(owner.tenant_id)
    params = {
        "tenant": owner.tenant_id,
        "task": owner.owner_task_id,
        "event": owner.owner_event_id,
        "receipt": uuid4(),
    }
    engine = create_async_engine(url, hide_parameters=True)
    assert (engine.url.host, engine.url.port, engine.url.database) == (
        admin.url.host,
        admin.url.port,
        admin.url.database,
    )
    await asyncio.to_thread(command.upgrade, config, "20261203_17")
    async with admin.begin() as conn:
        await conn.execute(
            text("""
            INSERT INTO worker_receipts
                (tenant_id,id,event_id,task_id,status,worker_id,received_at,updated_at)
            VALUES (:tenant,:receipt,:event,:task,'RECEIVED',gen_random_uuid(),now(),now())
        """),
            params,
        )

    async def make_intent(slot):
        async with intent_repo() as r:
            original = await r.create(
                draft.model_copy(update={"action_slot": slot}), CONTRACT, PARAMS
            )
        identity = OperationIdentity(
            owner.tenant_id, original.operation_id, owner.owner_task_id, owner.owner_event_id
        )
        registration = await service(registry_db_engine, active=2).register_key(
            tenant, identity, CONTRACT, PARAMS
        )
        async with intent_repo() as r:
            return await r.bind(original.operation_id, registration.entry.id, 1, CONTRACT, PARAMS)

    @asynccontextmanager
    async def repo(scope=tenant, task=owner.owner_task_id):
        async with async_sessionmaker(engine)() as session, tenant_transaction(session, scope):
            yield SideEffectRepository(session, scope, task, RequestFingerprinter(1, KEYS))

    sample = LedgerDraft.model_validate(
        {
            **load_fixture(
                "travel/side_effect.json", schema="side_effect.schema.json", expected_version=1
            ),
            "receipt_id": params["receipt"],
        }
    )
    try:
        yield admin, engine, config, owner, other, repo, make_intent, sample
    finally:
        await engine.dispose()
        async with admin.begin() as conn:
            for table in ("worker_side_effect_events", "worker_side_effects", "worker_receipts"):
                await conn.execute(
                    text(f"DELETE FROM public.{table} WHERE tenant_id=:tenant"), params
                )


async def _audit(admin, ledger_id):
    async with admin.connect() as conn:
        return (
            await conn.execute(
                text("""
            SELECT sequence,previous_status,new_status,generation,event_type
            FROM worker_side_effect_events WHERE ledger_id=:id ORDER BY sequence
        """),
                {"id": ledger_id},
            )
        ).all()


async def test_create_concurrent_replay_filters_and_multiple_operations(ledger_setup):
    admin, _, _, _, _, repo, make_intent, sample = ledger_setup
    one, two = await make_intent("one"), await make_intent("two")
    gate = asyncio.Barrier(8)

    async def create():
        async with repo() as r:
            await gate.wait()
            return await r.create(sample, one, CONTRACT, 1, PARAMS)

    rows = await asyncio.gather(*(create() for _ in range(8)))
    assert len({r.id for r in rows}) == 1
    first = rows[0]
    assert (first.effect_status, first.version, first.current_generation) == ("PENDING", 1, 0)
    assert await _audit(admin, first.id) == [(1, None, "PENDING", None, "CREATED")]
    async with repo() as r:
        assert await r.get(first.id) == first
        assert await r.create(sample, one, CONTRACT, 1, PARAMS) == first
        second = await r.create(sample, two, CONTRACT, 1, PARAMS)
        assert second.id != first.id
        assert await r.list(operation_id=one.operation_id) == [first]
        assert await r.list(registry_id=two.registry_id) == [second]
        assert set(x.id for x in await r.list(event_id=first.event_id, status="PENDING")) == {
            first.id,
            second.id,
        }
    assert await _audit(admin, first.id) == [(1, None, "PENDING", None, "CREATED")]
    print(
        "8 concurrent requests yielded one Ledger and one CREATED; two operations stayed distinct"
    )


async def test_identity_fingerprint_and_lifecycle_rejections(ledger_setup):
    admin, engine, _, owner, _, repo, make_intent, sample = ledger_setup
    first, second = await make_intent("identity"), await make_intent("wrong")
    checks = (
        (sample, first.model_copy(update={"origin_event_id": uuid4()}), PARAMS),
        (sample.model_copy(update={"receipt_id": uuid4()}), first, PARAMS),
        (sample, first.model_copy(update={"operation_id": uuid4()}), PARAMS),
        (sample, first.model_copy(update={"registry_id": second.registry_id}), PARAMS),
        (sample, first, {"amount": 9}),
    )
    for row, intent, values in checks:
        with pytest.raises(LedgerConflict):
            async with repo() as r:
                await r.create(row, intent, CONTRACT, 1, values)
    # 绕过 Python 提前校验，实际调用受限 SQL，证明错误摘要在数据库被拒绝。
    with pytest.raises(DBAPIError) as error:
        async with (
            async_sessionmaker(engine)() as session,
            tenant_transaction(session, AuthenticatedTenant(owner.tenant_id)),
        ):
            await session.execute(
                text("""
                SELECT ledger_api.create_or_read_ledger(
                    :tenant,:task,:event,:receipt,:operation,:registry,
                    decode(repeat('00',32),'hex'),'v1',1,'{}'::jsonb
                )
            """),
                {
                    "tenant": owner.tenant_id,
                    "task": owner.owner_task_id,
                    "event": first.origin_event_id,
                    "receipt": sample.receipt_id,
                    "operation": first.operation_id,
                    "registry": first.registry_id,
                },
            )
    assert error.value.orig.sqlstate == "P3702"
    for intent, assignment in (
        (first, "retired_at=now()"),
        (second, "created_at=now()-interval '2 days',expires_at=now()-interval '1 day'"),
    ):
        async with admin.begin() as conn:
            await conn.execute(
                text(f"UPDATE worker_idempotency_keys SET {assignment} WHERE id=:id"),
                {"id": intent.registry_id},
            )
        with pytest.raises(LedgerConflict):
            async with repo() as r:
                await r.create(sample, intent, CONTRACT, 1, PARAMS)
    async with repo() as r:
        assert await r.list() == []
    print("Wrong Event, Receipt, Intent, Registry, proof, retirement and expiry were rejected")


async def test_acl_force_rls_and_initial_audit_failure_roll_back(ledger_setup):
    admin, engine, config, owner, other, repo, make_intent, sample = ledger_setup
    intent = await make_intent("rollback")
    for scope, task in (
        (AuthenticatedTenant(owner.tenant_id), uuid4()),
        (AuthenticatedTenant(other.tenant_id), other.owner_task_id),
    ):
        with pytest.raises(DBAPIError) as error:
            async with repo(scope, task) as r:
                await r.list()
        assert error.value.orig.sqlstate == "42501"
    for sql in (
        "SELECT * FROM worker_side_effects",
        "INSERT INTO worker_side_effects DEFAULT VALUES",
        "UPDATE worker_side_effects SET version=2 WHERE false",
        "DELETE FROM worker_side_effects WHERE false",
        "INSERT INTO worker_side_effect_events DEFAULT VALUES",
    ):
        with pytest.raises(DBAPIError) as error:
            async with engine.begin() as conn:
                await conn.execute(text(sql))
        assert error.value.orig.sqlstate == "42501"
    async with admin.begin() as conn:
        assert await conn.scalar(
            text("""
            SELECT count(*)=2 FROM pg_class WHERE relname IN
                ('worker_side_effects','worker_side_effect_events')
            AND relrowsecurity AND relforcerowsecurity
        """)
        )
        assert not await conn.scalar(
            text("""
            SELECT has_schema_privilege('app_runtime','ledger_api','USAGE')
        """)
        )
        assert await conn.scalar(
            text("""
            SELECT has_function_privilege('intent_test_a',
                'ledger_api.read_ledger(uuid,uuid,uuid,uuid,uuid,uuid,text,integer)','EXECUTE')
        """)
        )
        assert await conn.scalar(
            text("""
            SELECT count(*)=2 FROM pg_proc p
            JOIN pg_namespace n ON n.oid=p.pronamespace
            WHERE n.nspname='ledger_api' AND p.proname IN ('read_ledger','create_or_read_ledger')
              AND p.prosecdef AND 'search_path=pg_catalog, pg_temp'=ANY(p.proconfig)
              AND NOT has_function_privilege('app_runtime',p.oid,'EXECUTE')
              AND NOT EXISTS (
                  SELECT 1 FROM aclexplode(p.proacl) a
                  WHERE a.grantee=0 AND a.privilege_type='EXECUTE'
              )
        """)
        )
        await conn.execute(
            text("""
            CREATE FUNCTION public.test_abort_created() RETURNS trigger LANGUAGE plpgsql
            AS $$ BEGIN RAISE EXCEPTION 'fixture audit failure'; END $$
        """)
        )
        await conn.execute(
            text("""
            CREATE TRIGGER test_abort_created BEFORE INSERT ON public.worker_side_effect_events
            FOR EACH ROW EXECUTE FUNCTION public.test_abort_created()
        """)
        )
    try:
        with pytest.raises(DBAPIError) as error:
            async with repo() as r:
                await r.create(sample, intent, CONTRACT, 1, PARAMS)
        assert error.value.orig.sqlstate == "P0001"
        async with repo() as r:
            assert await r.list() == []
    finally:
        async with admin.begin() as conn:
            await conn.execute(
                text("DROP TRIGGER test_abort_created ON public.worker_side_effect_events")
            )
            await conn.execute(text("DROP FUNCTION public.test_abort_created()"))
    with pytest.raises(RuntimeError, match="rollback"):
        async with repo() as r:
            aborted = await r.create(sample, intent, CONTRACT, 1, PARAMS)
            raise RuntimeError("rollback")
    assert await _audit(admin, aborted.id) == []
    async with repo() as r:
        committed = await r.create(sample, intent, CONTRACT, 1, PARAMS)
    assert await _audit(admin, committed.id) == [(1, None, "PENDING", None, "CREATED")]
    await asyncio.to_thread(command.downgrade, config, "20261203_16")
    assert await _audit(admin, committed.id) == [(1, None, "PENDING", None, "CREATED")]
    await asyncio.to_thread(command.upgrade, config, "20261203_17")
    async with repo() as r:
        assert await r.get(committed.id) == committed
    print("Audit failure and caller rollback atomic; ACL and 17/16 history preservation verified")

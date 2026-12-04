"""在隔离 PostgreSQL 验证 Migration 15 的 DDL、历史保护与真实角色。"""

import asyncio
import os
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from test_task_kernel_postgres import kernel  # noqa: F401
from test_worker_entry_postgres import published_events  # noqa: F401
from test_worker_idempotency_postgres import (
    CONTRACT,
    PARAMS,
    registry_db,  # noqa: F401
    service,
)

from app.infrastructure.database.tenant_context import AuthenticatedTenant

pytestmark = pytest.mark.anyio

_TABLES = (
    "worker_side_effect_events",
    "worker_side_effect_attempts",
    "worker_gateway_leases",
    "worker_gateway_principals",
    "worker_side_effects",
    "worker_operation_intents",
)
_RECEIPT = text("""
    INSERT INTO worker_receipts (
        tenant_id,id,event_id,task_id,status,worker_id,received_at,updated_at
    ) VALUES (:tenant,:receipt,:event,:task,'RECEIVED',gen_random_uuid(),now(),now())
""")

_INTENT = text("""
        INSERT INTO worker_operation_intents (
            tenant_id,operation_id,task_id,origin_event_id,action_slot,operation_type,
            operation_scope,key_version,parameter_contract_version,parameter_snapshot_ref,
            authorization_ref,request_fingerprint,fingerprint_version,fingerprint_key_version,
            parameter_snapshot_version,intent_revision,registry_id
        ) VALUES (:tenant,:operation,:task,:event,:slot,'BOOK','TEST',1,'v1','snapshot:fixture',
                  'auth:fixture',decode(repeat('00',32),'hex'),1,1,1,1,:registry)
""")
_LEDGER = text("""
        INSERT INTO worker_side_effects (
            tenant_id,id,task_id,event_id,receipt_id,idempotency_key_id,operation_id,
            effect_type,provider,provider_account_ref,connector_version,provider_contract_version
        ) VALUES (:tenant,:ledger,:task,:event,:receipt,:registry,:operation,
                  'BOOK','MOCK','account:fixture','v1','v1')
""")


@pytest.fixture
async def deployment(registry_db):  # noqa: F811
    """防止测试迁移连接到非验收库，兼容旧阶段对 14 的基线要求。"""
    admin, *_ = registry_db
    url = os.getenv("TASK_KERNEL_TEST_MIGRATION_URL")
    if not url or not os.getenv("TASK_KERNEL_TEST_LEDGER_ADMIN_URL"):
        pytest.skip("isolated B.1 validation environment required")
    dsn = make_url(url)
    assert url == os.getenv("DATABASE_MIGRATION_URL")
    assert dsn.username == "app_migrator"
    assert dsn.database and dsn.database.startswith("relay_test_")
    assert (dsn.host, dsn.port, dsn.database) == (
        admin.url.host,
        admin.url.port,
        admin.url.database,
    )
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    await asyncio.to_thread(command.downgrade, config, "20261203_14")
    yield config, registry_db


async def _revision(admin):
    async with admin.connect() as conn:
        return await conn.scalar(text("SELECT version_num FROM alembic_version"))


async def test_migration_preflight_rejects_hidden_historical_mismatches(deployment):
    config, (admin, writer, _, (operation, _)) = deployment
    tenant = AuthenticatedTenant(operation.tenant_id)
    registry = (await service(writer).register_key(tenant, operation, CONTRACT, PARAMS)).entry
    params = {
        "tenant": tenant.tenant_id,
        "receipt": uuid4(),
        "event": operation.owner_event_id,
        "task": uuid4(),
        "owner": operation.owner_task_id,
        "registry": registry.id,
    }
    async with admin.begin() as conn:
        await conn.execute(
            text("""
                INSERT INTO agent_tasks (
                    tenant_id,id,session_id,agent_id,actor_id,thread_id,status,version,
                    deadline,input_ref,version_snapshot
                )
                SELECT tenant_id,:task,session_id,agent_id,actor_id,gen_random_uuid()::text,
                    status,version,deadline,input_ref,version_snapshot
                FROM agent_tasks WHERE tenant_id=:tenant AND id=:owner
            """),
            params,
        )
        await conn.execute(_RECEIPT, params)
        await conn.execute(
            text("UPDATE worker_idempotency_keys SET owner_task_id=:task WHERE id=:registry"),
            params,
        )
    try:
        with pytest.raises(DBAPIError) as error:
            await asyncio.to_thread(command.upgrade, config, "20261203_15")
        assert error.value.orig.sqlstate == "55000"
        assert "receipts=1, registry=1" in str(error.value.orig)
        assert await _revision(admin) == "20261203_14"
        async with admin.connect() as conn:
            assert (
                await conn.scalar(
                    text("""
                SELECT task_id FROM worker_receipts WHERE id=:receipt
            """),
                    params,
                )
                == params["task"]
            )
            assert (
                await conn.scalar(
                    text("""
                SELECT owner_task_id FROM worker_idempotency_keys WHERE id=:registry
            """),
                    params,
                )
                == params["task"]
            )
            assert (
                await conn.scalar(
                    text("""
                SELECT count(*) FROM pg_policies WHERE policyname='ledger_m15_preflight'
            """)
                )
                == 0
            )
            assert (
                await conn.scalar(
                    text("""
                SELECT to_regclass('public.worker_operation_intents')
            """)
                )
                is None
            )
        print(
            "Historical Receipt and Registry mismatches detected with FORCE RLS; rollback held 14"
        )
    finally:
        async with admin.begin() as conn:
            await conn.execute(text("DELETE FROM worker_receipts WHERE id=:receipt"), params)
            await conn.execute(
                text("UPDATE worker_idempotency_keys SET owner_task_id=:owner WHERE id=:registry"),
                params,
            )
            await conn.execute(text("DELETE FROM agent_tasks WHERE id=:task"), params)


async def test_migration_constraints_roles_and_roundtrip(deployment):
    config, (admin, writer, _, (operation, other)) = deployment
    tenant = AuthenticatedTenant(operation.tenant_id)
    registry = (await service(writer).register_key(tenant, operation, CONTRACT, PARAMS)).entry
    p = {
        "tenant": tenant.tenant_id,
        "task": operation.owner_task_id,
        "event": operation.owner_event_id,
        "receipt": uuid4(),
        "registry": registry.id,
        "operation": operation.operation_id,
        "ledger": uuid4(),
        "other_receipt": uuid4(),
        "gateway": uuid4(),
        "permit": uuid4(),
    }
    async with admin.begin() as conn:
        await conn.execute(_RECEIPT, p)
        await conn.execute(
            _RECEIPT,
            {
                "tenant": other.tenant_id,
                "task": other.owner_task_id,
                "event": other.owner_event_id,
                "receipt": p["other_receipt"],
            },
        )
    await asyncio.to_thread(command.upgrade, config, "20261203_15")
    assert await _revision(admin) == "20261203_15"
    config_login = create_async_engine(
        os.environ["TASK_KERNEL_TEST_LEDGER_ADMIN_URL"], hide_parameters=True
    )
    gateway = create_async_engine(
        os.environ["TASK_KERNEL_TEST_LEDGER_GATEWAY_URL"], hide_parameters=True
    )
    intent = _INTENT
    ledger = _LEDGER
    try:
        async with admin.begin() as conn:
            rows = await conn.execute(
                text("""
                SELECT relname,relrowsecurity,relforcerowsecurity FROM pg_class
                WHERE relname=ANY(CAST(:tables AS text[]))
            """),
                {"tables": list(_TABLES)},
            )
            assert len(rows.all()) == 6
            for table in _TABLES:
                assert await conn.scalar(
                    text("""
                    SELECT relrowsecurity AND relforcerowsecurity FROM pg_class
                    WHERE oid=to_regclass(:table)
                """),
                    {"table": table},
                )
            assert (
                await conn.scalar(
                    text("""
                SELECT task_id FROM worker_receipts WHERE id=:receipt
            """),
                    p,
                )
                == operation.owner_task_id
            )
            await conn.execute(intent, {**p, "slot": "flight"})
        for code, constraint, sql, params in (
            (
                "23505",
                "ux_operation_intents_registry_bound",
                intent,
                {**p, "operation": uuid4(), "slot": "duplicate"},
            ),
            ("23503", "fk_side_effects_receipt_task", ledger, {**p, "receipt": p["other_receipt"]}),
        ):
            with pytest.raises(DBAPIError) as error:
                async with admin.begin() as conn:
                    await conn.execute(sql, params)
            assert error.value.orig.sqlstate == code
            assert error.value.orig.__cause__.constraint_name == constraint
        async with config_login.begin() as conn:
            await conn.execute(
                text("""
                INSERT INTO worker_gateway_principals
                    (login_name,tenant_id,gateway_id,status,credential_version,expires_at)
                VALUES ('ledger_gateway_test',:tenant,:gateway,'ACTIVE',1,now()+interval '1 hour')
            """),
                p,
            )
        async with admin.begin() as conn:
            await conn.execute(ledger, p)
            await conn.execute(
                text("""
                INSERT INTO worker_gateway_leases
                    (tenant_id,ledger_id,gateway_id,gateway_fence,acquired_at,renewed_at,lease_until)
                VALUES (:tenant,:ledger,:gateway,1,now(),now(),now()+interval '10 minutes')
            """),
                p,
            )
            await conn.execute(
                text("""
                INSERT INTO worker_side_effect_attempts (
                    tenant_id,ledger_id,generation,permit_id,gateway_id,task_fence,gateway_fence,
                    permit_state,reserved_at,lease_until,provider_request_id
                ) VALUES (:tenant,:ledger,1,:permit,:gateway,0,1,'RESERVED',now(),
                          now()+interval '5 minutes','fixture')
            """),
                p,
            )
            await conn.execute(
                text("""
                INSERT INTO worker_side_effect_events
                    (tenant_id,ledger_id,sequence,generation,new_status,event_type,
                     actor_role,observed_at)
                VALUES (:tenant,:ledger,1,1,'PENDING','RESERVED','TEST',now())
            """),
                p,
            )
        for table in _TABLES:
            with pytest.raises(DBAPIError) as error:
                async with gateway.begin() as conn:
                    await conn.execute(text(f"SELECT * FROM public.{table}"))
            assert error.value.orig.sqlstate == "42501"
        with pytest.raises(DBAPIError) as error:
            async with config_login.begin() as conn:
                await conn.execute(
                    text("""
                    UPDATE worker_gateway_principals SET gateway_id=gen_random_uuid()
                """)
                )
        assert error.value.orig.sqlstate == "42501"
        async with config_login.begin() as conn:
            await conn.execute(
                text("""
                UPDATE worker_gateway_principals SET status='REVOKED', revoked_at=now()
                WHERE login_name='ledger_gateway_test'
            """)
            )
        with pytest.raises(DBAPIError) as error:
            await asyncio.to_thread(command.downgrade, config, "20261203_14")
        assert error.value.orig.sqlstate == "55000"
        assert await _revision(admin) == "20261203_15"
        print("15: composite FK/unique, six FORCE RLS tables, role ACL and nonempty guard verified")
    finally:
        async with admin.begin() as conn:
            for table in _TABLES:
                await conn.execute(text(f"DELETE FROM public.{table} WHERE tenant_id=:tenant"), p)
            await conn.execute(
                text("""
                DELETE FROM worker_receipts WHERE id IN (:receipt,:other_receipt)
            """),
                p,
            )
        await config_login.dispose()
        await gateway.dispose()
        await asyncio.to_thread(command.downgrade, config, "20261203_14")
    assert await _revision(admin) == "20261203_14"
    await asyncio.to_thread(command.upgrade, config, "20261203_15")
    assert await _revision(admin) == "20261203_15"
    await asyncio.to_thread(command.downgrade, config, "20261203_14")
    print("15 -> 14 -> 15 empty-schema round trip verified")


async def test_source_event_identity_is_enforced_by_postgresql(deployment):
    """两层外键必须独立拒绝同 Task 跨 Event 串绑，不能依靠应用检查。"""
    config, (admin, writer, _, (original, other_tenant)) = deployment
    tenant = AuthenticatedTenant(original.tenant_id)
    registry = service(writer)
    bound = (await registry.register_key(tenant, original, CONTRACT, PARAMS)).entry
    historical = (
        await registry.register_key(
            tenant, replace(original, operation_id=uuid4(), owner_event_id=None), CONTRACT, PARAMS
        )
    ).entry
    p = {
        "tenant": original.tenant_id,
        "task": original.owner_task_id,
        "event": original.owner_event_id,
        "receipt": uuid4(),
        "registry": bound.id,
        "operation": original.operation_id,
        "ledger": uuid4(),
        "slot": "source",
    }
    second_event = uuid4()
    second_receipt = uuid4()
    unbound_id = uuid4()
    async with admin.begin() as conn:
        await conn.execute(
            text("""
            INSERT INTO outbox_events (
                tenant_id,id,task_id,aggregate_id,aggregate_type,kind,event_key,schema_version,payload
            ) VALUES (
                :tenant,:event,:task,:task,'TASK','task.source.fixture','source:second',1,
                jsonb_build_object('event_id', CAST(:event AS uuid),
                    'event_type','task.source.fixture','aggregate_type','TASK',
                    'aggregate_id',CAST(:task AS uuid),'schema_version',1)
            )
        """),
            {**p, "event": second_event},
        )
        await conn.execute(_RECEIPT, p)
        await conn.execute(_RECEIPT, {**p, "event": second_event, "receipt": second_receipt})
    try:
        await asyncio.to_thread(command.upgrade, config, "20261203_15")
        async with admin.connect() as conn:
            assert (
                await conn.scalar(
                    text("""
                SELECT count(*) FROM worker_idempotency_keys WHERE id=:id AND owner_event_id IS NULL
            """),
                    {"id": historical.id},
                )
                == 1
            )
        for sql, params, expected in (
            (_INTENT, {**p, "event": second_event}, "fk_operation_intents_registry_event"),
            (_INTENT, {**p, "registry": historical.id}, "fk_operation_intents_registry_event"),
            (
                _INTENT,
                {
                    **p,
                    "task": other_tenant.owner_task_id,
                    "tenant": other_tenant.tenant_id,
                    "event": other_tenant.owner_event_id,
                },
                None,
            ),
        ):
            with pytest.raises(DBAPIError) as error:
                async with admin.begin() as conn:
                    await conn.execute(sql, params)
            assert error.value.orig.sqlstate == "23503"
            if expected is not None:
                assert error.value.orig.__cause__.constraint_name == expected

        async with admin.begin() as conn:
            await conn.execute(
                _INTENT, {**p, "operation": unbound_id, "slot": "unbound", "registry": None}
            )
            await conn.execute(_INTENT, p)
        for params in (
            {**p, "event": second_event, "receipt": second_receipt},
            {**p, "operation": unbound_id},
        ):
            with pytest.raises(DBAPIError) as error:
                async with admin.begin() as conn:
                    await conn.execute(_LEDGER, params)
            assert error.value.orig.sqlstate == "23503"
            assert error.value.orig.__cause__.constraint_name == "fk_side_effects_intent"
        async with admin.begin() as conn:
            await conn.execute(_LEDGER, p)
            assert await conn.scalar(
                text("""
                SELECT registry_id IS NULL FROM worker_operation_intents WHERE operation_id=:id
            """),
                {"id": unbound_id},
            )
            assert (
                await conn.scalar(
                    text("""
                SELECT event_id FROM worker_side_effects WHERE id=:ledger
            """),
                    p,
                )
                == original.owner_event_id
            )
        print("Source-event FK: invalid sources rejected; null binding and valid chain verified")
    finally:
        if await _revision(admin) == "20261203_15":
            async with admin.begin() as conn:
                await conn.execute(
                    text("DELETE FROM worker_side_effects WHERE tenant_id=:tenant"), p
                )
                await conn.execute(
                    text("DELETE FROM worker_operation_intents WHERE tenant_id=:tenant"), p
                )
            await asyncio.to_thread(command.downgrade, config, "20261203_14")
        async with admin.begin() as conn:
            await conn.execute(
                text("DELETE FROM worker_receipts WHERE id IN (:receipt,:second)"),
                {**p, "second": second_receipt},
            )
            await conn.execute(text("DELETE FROM outbox_events WHERE id=:id"), {"id": second_event})

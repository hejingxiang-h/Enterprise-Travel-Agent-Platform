"""真实 PostgreSQL：唯一键竞争、数据库授权与租户隔离。"""

import asyncio
import os
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from pydantic import SecretBytes
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_task_kernel_postgres import kernel  # noqa: F401
from test_worker_entry_postgres import published_events  # noqa: F401

from app.infrastructure.database.tenant_context import AuthenticatedTenant, tenant_transaction
from app.workers.idempotency_contracts import (
    IdempotencyConflict,
    IdempotencyKeyExpired,
    IdempotencyKeyRetired,
    IdempotencyPermissionDenied,
    IdempotencyRegistryUnavailable,
    OperationContract,
    OperationIdentity,
    RequestFingerprinter,
)
from app.workers.idempotency_registry import IdempotencyRegistry, IdempotencyRegistryRepository

pytestmark = pytest.mark.anyio
CONTRACT = OperationContract(
    "REGISTRY_TEST", "FIXTURE", frozenset({"amount"}), contract_version="v1"
)
PARAMS = {"amount": 5}
KEYS = {1: SecretBytes(b"a" * 32), 2: SecretBytes(b"b" * 32)}


@pytest.fixture
async def registry_db(published_events):  # noqa: F811
    names = ("ADMIN", "IDEM_A", "IDEM_B")
    urls = [os.getenv(f"TASK_KERNEL_TEST_{name}_URL") for name in names]
    if not all(urls):
        pytest.skip("isolated PostgreSQL Registry credentials required")
    admin, a, b = [
        create_async_engine(url, hide_parameters=True, pool_size=8, max_overflow=4) for url in urls
    ]
    operation_id = uuid4()
    operations = [
        OperationIdentity(tenant, operation_id, UUID(event.aggregate_id), UUID(event.event_id))
        for tenant, event in published_events
    ]
    try:
        async with admin.begin() as conn:
            for identity, writer in zip(operations, (a, b), strict=True):
                await conn.execute(
                    text("""
                    INSERT INTO worker_idempotency_tenants(login_name,tenant_id)
                    VALUES (:name,:tenant)
                """),
                    {"name": writer.url.username, "tenant": identity.tenant_id},
                )
        yield admin, a, b, operations
    finally:
        async with admin.begin() as conn:
            for identity in operations:
                params = {"tenant": identity.tenant_id}
                await conn.execute(
                    text("DELETE FROM worker_idempotency_keys WHERE tenant_id=:tenant"), params
                )
                await conn.execute(
                    text("DELETE FROM worker_idempotency_tenants WHERE tenant_id=:tenant"), params
                )
        for engine in (admin, a, b):
            await engine.dispose()


def service(engine, active=1):
    return IdempotencyRegistry(async_sessionmaker(engine), RequestFingerprinter(active, KEYS))


@pytest.mark.parametrize("count", [2, 10, 100])
async def test_concurrent_registration(registry_db, count):
    _, engine, _, (operation, _) = registry_db
    registry = service(engine)
    tenant = AuthenticatedTenant(operation.tenant_id)
    barrier = asyncio.Barrier(count)

    async def register():
        await barrier.wait()
        return await registry.register_key(tenant, operation, CONTRACT, PARAMS)

    results = await asyncio.gather(*(register() for _ in range(count)))
    assert sum(result.created for result in results) == 1
    assert len({result.entry.id for result in results}) == 1
    assert f"idempotency_registry_duplicate_total {count - 1}" in registry.render_metrics()
    print(f"{count} concurrent registrations: one database row and {count - 1} duplicates")


async def test_fingerprint_conflict_restart_and_lifecycle(registry_db):
    admin, engine, _, (operation, _) = registry_db
    registry = service(engine)
    tenant = AuthenticatedTenant(operation.tenant_id)
    a = await registry.register_key(tenant, operation, CONTRACT, PARAMS)
    assert a.created
    # 新进程、轮换后的密钥版本以及重新投递的 event_id 均不会重新分配 Key。
    replay = await service(engine, 2).register_key(
        tenant, replace(operation, owner_event_id=None), CONTRACT, PARAMS
    )
    assert not replay.created and replay.entry == a.entry
    with pytest.raises(IdempotencyConflict):
        await registry.register_key(tenant, operation, CONTRACT, {"amount": 8})
    different = replace(operation, operation_id=uuid4())
    assert (await registry.register_key(tenant, different, CONTRACT, PARAMS)).created

    async with admin.begin() as conn:
        await conn.execute(
            text("""
            UPDATE worker_idempotency_keys
            SET created_at=now()-interval '2 days', expires_at=now()-interval '1 day'
            WHERE id=:id
        """),
            {"id": a.entry.id},
        )
    with pytest.raises(IdempotencyKeyExpired):
        await registry.register_key(tenant, operation, CONTRACT, PARAMS)

    async with async_sessionmaker(engine)() as session, tenant_transaction(session, tenant):
        repo = IdempotencyRegistryRepository(session)
        retired = await repo.get_key_by_operation(different, CONTRACT, retire=True)
        assert retired is not None and retired.retired_at is not None
        assert await repo.get_key_by_operation(different, CONTRACT, retire=True) == retired
    with pytest.raises(IdempotencyKeyRetired):
        await registry.register_key(tenant, different, CONTRACT, PARAMS)


async def test_database_scope_rls_and_unique_constraint(registry_db):
    admin, a, b, (first, second) = registry_db
    t1, t2 = AuthenticatedTenant(first.tenant_id), AuthenticatedTenant(second.tenant_id)
    r1, r2 = await asyncio.gather(
        service(a).register_key(t1, first, CONTRACT, PARAMS),
        service(b).register_key(t2, second, CONTRACT, PARAMS),
    )
    assert r1.created and r2.created and r1.entry.id != r2.entry.id
    with pytest.raises(IdempotencyPermissionDenied):
        await service(a).register_key(t2, second, CONTRACT, PARAMS)
    async with async_sessionmaker(a)() as session:
        with pytest.raises(DBAPIError) as error:
            async with tenant_transaction(session, t2):
                await IdempotencyRegistryRepository(session).get_key_by_operation(second, CONTRACT)
        assert error.value.orig.sqlstate == "42501"
    for url in (
        a.url,
        os.environ["TASK_KERNEL_TEST_DATABASE_URL"],
        os.environ["TASK_KERNEL_TEST_RECEIPT_A_URL"],
        os.environ["TASK_KERNEL_TEST_RELAY_URL"],
        os.environ["TASK_KERNEL_TEST_DISPATCH_URL"],
    ):
        engine = create_async_engine(url, hide_parameters=True)
        try:
            async with engine.connect() as conn:
                with pytest.raises(DBAPIError) as error:
                    await conn.execute(text("DELETE FROM worker_idempotency_keys WHERE false"))
                assert error.value.orig.sqlstate == "42501"
        finally:
            await engine.dispose()
    async with admin.begin() as conn:
        config = await conn.execute(
            text("""
            SELECT relrowsecurity,relforcerowsecurity
            FROM pg_class WHERE oid='worker_idempotency_keys'::regclass
        """)
        )
        assert config.one() == (True, True)
        assert not await conn.scalar(
            text("""
            SELECT has_function_privilege(
                'app_runtime','idempotency_api.lookup_key(uuid,text,text,bytea,uuid,boolean)','EXECUTE')
        """)
        )
    async with admin.begin() as conn:
        # 同一摘要跨租户允许共存，数据库唯一约束只限制同一命名空间和租户。
        await conn.execute(
            text("UPDATE worker_idempotency_keys SET key_digest=:d WHERE id=:id"),
            {"d": r1.entry.key_digest, "id": r2.entry.id},
        )
    with pytest.raises(DBAPIError) as error:
        async with admin.begin() as conn:
            await conn.execute(
                text("""
                INSERT INTO worker_idempotency_keys
                SELECT tenant_id,gen_random_uuid(),operation_type,operation_scope,key_digest,
                    request_fingerprint,key_version,fingerprint_version,fingerprint_key_version,
                    owner_task_id,owner_event_id,created_at,expires_at,retired_at
                FROM worker_idempotency_keys WHERE id=:id
            """),
                {"id": r1.entry.id},
            )
    assert error.value.orig.sqlstate == "23505"
    async with admin.connect() as connection:
        transaction = await connection.begin()
        try:
            await connection.execute(text("GRANT idempotency_function_owner TO idem_test_a"))
            await connection.execute(text("SET LOCAL SESSION AUTHORIZATION idem_test_a"))
            await connection.execute(text("SET LOCAL ROLE idempotency_function_owner"))
            select = text("SELECT tenant_id FROM worker_idempotency_keys")
            assert list(await connection.scalars(select)) == []
            for tenant, expected in ((first.tenant_id, [first.tenant_id]), (second.tenant_id, [])):
                await connection.execute(
                    text("SELECT set_config('app.tenant_id',:tenant,true)"),
                    {"tenant": str(tenant)},
                )
                assert list(await connection.scalars(select)) == expected
        finally:
            await transaction.rollback()
    print("FORCE RLS and cross-tenant function denial, scoped unique SQLSTATE 23505")


async def test_connection_interruption_rolls_back_and_reuses_key(registry_db):
    admin, engine, _, (operation, _) = registry_db
    tenant = AuthenticatedTenant(operation.tenant_id)
    with pytest.raises(DBAPIError):
        async with async_sessionmaker(engine)() as session, tenant_transaction(session, tenant):
            repo = IdempotencyRegistryRepository(session)
            result = await repo.register_key(operation, CONTRACT, bytes(32), 1, 1)
            assert result.created
            backend_pid = await session.scalar(text("SELECT pg_backend_pid()"))
            async with admin.begin() as conn:
                assert await conn.scalar(
                    text("SELECT pg_terminate_backend(:pid, 5000)"), {"pid": backend_pid}
                )
            await session.execute(text("SELECT 1"))
    dead = create_async_engine(engine.url.set(port=1), hide_parameters=True)
    try:
        with pytest.raises(IdempotencyRegistryUnavailable):
            await service(dead).register_key(tenant, operation, CONTRACT, PARAMS)
    finally:
        await dead.dispose()
    fresh = await service(engine).register_key(tenant, operation, CONTRACT, PARAMS)
    assert fresh.created
    assert not (await service(engine).register_key(tenant, operation, CONTRACT, PARAMS)).created
    print("Terminated PostgreSQL transaction rolled back; same key recovered on fresh connection")


async def test_migration_roundtrip_preserves_populated_c2(published_events):  # noqa: F811
    """旧版本已有 Receipt 时，新增登记表的迁移不改动原行。"""
    from alembic import command
    from alembic.config import Config

    admin_url = os.getenv("TASK_KERNEL_TEST_ADMIN_URL")
    migration_url = os.getenv("TASK_KERNEL_TEST_MIGRATION_URL")
    if not admin_url or not migration_url:
        pytest.skip("isolated PostgreSQL migration credentials required")
    admin_dsn = make_url(admin_url)
    migration_dsn = make_url(migration_url)
    assert os.getenv("DATABASE_MIGRATION_URL") == migration_url
    assert migration_dsn.username == "app_migrator"
    assert migration_dsn.database and migration_dsn.database.startswith("relay_test_")
    assert (admin_dsn.host, admin_dsn.port, admin_dsn.database) == (
        migration_dsn.host,
        migration_dsn.port,
        migration_dsn.database,
    )
    tenant, event = published_events[0]
    params = {"tenant": tenant, "event": UUID(event.event_id), "task": UUID(event.aggregate_id)}
    admin = create_async_engine(admin_url, hide_parameters=True)
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    readback = text("""
        SELECT r.id, r.status, r.received_at
        FROM worker_receipts r
        JOIN outbox_events e ON (e.tenant_id,e.id)=(r.tenant_id,r.event_id)
        WHERE r.tenant_id=:tenant AND r.event_id=:event AND e.task_id=:task
    """)
    try:
        await asyncio.to_thread(command.downgrade, config, "20261203_13")
        async with admin.begin() as connection:
            await connection.execute(
                text("""
                    INSERT INTO worker_receipts
                        (tenant_id,id,event_id,task_id,status,worker_id,received_at,updated_at)
                    VALUES (:tenant,gen_random_uuid(),:event,:task,'RECEIVED',gen_random_uuid(),
                            now(),now())
                """),
                params,
            )
            legacy = (await connection.execute(readback, params)).one()
        await asyncio.to_thread(command.upgrade, config, "20261203_14")
        async with admin.connect() as connection:
            assert (await connection.execute(readback, params)).one() == legacy
            assert (
                await connection.scalar(text("SELECT count(*) FROM worker_idempotency_keys")) == 0
            )
        print("Migration 13 -> 14 retained a populated C.2 Receipt and original Outbox binding")
    finally:
        async with admin.begin() as connection:
            await connection.execute(
                text("DELETE FROM worker_receipts WHERE tenant_id=:tenant AND event_id=:event"),
                params,
            )
        await asyncio.to_thread(command.upgrade, config, "20261203_14")
        await admin.dispose()


async def test_lookup_and_retire_are_bound_to_the_owner_task(registry_db):
    """持有同一租户数据库登录的另一个 Task 仍不能操作别人的 Key。"""
    admin, engine, _, (owner, _) = registry_db
    tenant = AuthenticatedTenant(owner.tenant_id)
    task_b = uuid4()
    params = {"tenant": owner.tenant_id, "task_a": owner.owner_task_id, "task_b": task_b}
    async with admin.begin() as connection:
        await connection.execute(
            text("""
                INSERT INTO agent_tasks (
                    tenant_id,id,session_id,agent_id,actor_id,thread_id,status,version,
                    deadline,input_ref,version_snapshot
                )
                SELECT tenant_id,:task_b,session_id,agent_id,actor_id,gen_random_uuid()::text,
                    status,version,deadline,input_ref,version_snapshot
                FROM agent_tasks WHERE tenant_id=:tenant AND id=:task_a
            """),
            params,
        )
    try:
        registry = service(engine)
        original = await registry.register_key(tenant, owner, CONTRACT, PARAMS)
        other = replace(owner, owner_task_id=task_b, owner_event_id=None)
        async with async_sessionmaker(engine)() as session, tenant_transaction(session, tenant):
            repo = IdempotencyRegistryRepository(session)
            assert await repo.get_key_by_operation(owner, CONTRACT) == original.entry
            assert await repo.get_key_by_operation(other, CONTRACT) is None
            assert await repo.get_key_by_operation(other, CONTRACT, retire=True) is None
            assert await repo.get_key_by_operation(owner, CONTRACT) == original.entry
            retired = await repo.get_key_by_operation(owner, CONTRACT, retire=True)
            assert retired is not None and retired.retired_at is not None
            assert retired.id == original.entry.id
            assert await repo.get_key_by_operation(other, CONTRACT) is None
            assert await repo.get_key_by_operation(owner, CONTRACT) == retired
        with pytest.raises(IdempotencyPermissionDenied):
            await registry.register_key(tenant, other, CONTRACT, PARAMS)
        print("Lookup and retire: same-tenant Task B denied; Task A record preserved")
    finally:
        async with admin.begin() as connection:
            await connection.execute(
                text("DELETE FROM agent_tasks WHERE tenant_id=:tenant AND id=:task_b"), params
            )


async def test_downgrade_refuses_nonempty_registry_without_partial_ddl(registry_db):
    """迁移角色在 FORCE RLS 下仍可检查真实行，并原子拒绝降级。"""
    from alembic import command
    from alembic.config import Config

    admin, engine, _, (owner, _) = registry_db
    migration_url = os.getenv("TASK_KERNEL_TEST_MIGRATION_URL")
    assert migration_url and os.getenv("DATABASE_MIGRATION_URL") == migration_url
    migration_dsn = make_url(migration_url)
    assert migration_dsn.username == "app_migrator"
    assert migration_dsn.database and migration_dsn.database.startswith("relay_test_")
    assert (admin.url.host, admin.url.port, admin.url.database) == (
        migration_dsn.host,
        migration_dsn.port,
        migration_dsn.database,
    )
    tenant = AuthenticatedTenant(owner.tenant_id)
    registration = await service(engine).register_key(tenant, owner, CONTRACT, PARAMS)
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    snapshot = text("""
        SELECT (SELECT version_num FROM alembic_version),
            r.relrowsecurity,r.relforcerowsecurity,r.relacl::text,
            (SELECT pg_get_constraintdef(oid) FROM pg_constraint
             WHERE conrelid=r.oid AND conname='uq_worker_idempotency_keys_scope'),
            (SELECT array_agg(policyname::text ORDER BY policyname) FROM pg_policies
             WHERE schemaname='public' AND tablename=r.relname),
            (SELECT array_agg(p.oid::regprocedure::text || '=' || coalesce(p.proacl::text,'')
                              ORDER BY p.oid::regprocedure::text)
             FROM pg_proc p WHERE p.pronamespace='idempotency_api'::regnamespace)
        FROM pg_class r WHERE r.oid=to_regclass('public.worker_idempotency_keys')
    """)
    async with admin.connect() as connection:
        original = (await connection.execute(snapshot)).one()
    assert original[:3] == ("20261203_14", True, True)
    assert original[4].startswith("UNIQUE")
    assert original[5] == ["idempotency_tenant"]
    assert len(original[6]) == 3
    with pytest.raises(DBAPIError) as error:
        await asyncio.to_thread(command.downgrade, config, "20261203_13")
    assert error.value.orig.sqlstate == "55000"
    assert "idempotency registry is not empty" in str(error.value.orig)
    async with admin.connect() as connection:
        assert (await connection.execute(snapshot)).one() == original
    async with async_sessionmaker(engine)() as session, tenant_transaction(session, tenant):
        assert (
            await IdempotencyRegistryRepository(session).get_key_by_operation(owner, CONTRACT)
            == registration.entry
        )
    print(
        "Nonempty Migration 14 downgrade rejected (55000); row, RLS, constraints and ACL unchanged"
    )

    # 只清理本用例创建的隔离夹具，随后验证空表往返及权限恢复。
    async with admin.begin() as connection:
        await connection.execute(
            text("DELETE FROM worker_idempotency_keys WHERE tenant_id=:tenant AND id=:id"),
            {"tenant": owner.tenant_id, "id": registration.entry.id},
        )
    await engine.dispose()
    await asyncio.to_thread(command.downgrade, config, "20261203_13")
    async with admin.connect() as connection:
        assert (
            await connection.scalar(text("SELECT version_num FROM alembic_version"))
            == "20261203_13"
        )
        assert (
            await connection.scalar(text("SELECT to_regclass('public.worker_idempotency_keys')"))
            is None
        )
    await asyncio.to_thread(command.upgrade, config, "20261203_14")
    async with admin.connect() as connection:
        assert (await connection.execute(snapshot)).one() == original
    # 13 不包含租户映射表。14 重建结构和 ACL 后，由部署管理员重新配置绑定。
    with pytest.raises(IdempotencyPermissionDenied):
        await service(engine).register_key(tenant, owner, CONTRACT, PARAMS)
    async with admin.begin() as connection:
        await connection.execute(
            text("""
                INSERT INTO worker_idempotency_tenants(login_name,tenant_id)
                VALUES (:name,:tenant)
            """),
            {"name": engine.url.username, "tenant": owner.tenant_id},
        )
    assert (await service(engine).register_key(tenant, owner, CONTRACT, PARAMS)).created
    print("Empty Migration 14 downgraded to 13 and upgraded with RLS, constraints and ACL restored")

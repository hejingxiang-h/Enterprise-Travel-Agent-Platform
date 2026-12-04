"""在隔离 PostgreSQL 验证只读接口、角色与可逆迁移。"""

import asyncio
import os
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_worker_side_effect_repository_postgres import (
    CONTRACT,
    PARAMS,
    deployment,  # noqa: F401
    intents,  # noqa: F401
    kernel,  # noqa: F401
    ledger_setup,  # noqa: F401
    published_events,  # noqa: F401
    registry_db,  # noqa: F401
)

from app.infrastructure.database.tenant_context import AuthenticatedTenant, tenant_transaction
from app.workers.side_effect_attempt_repository import SideEffectAttemptRepository

pytestmark = pytest.mark.anyio


async def test_attempt_reads_authorization_and_reversible_migration(ledger_setup):  # noqa: F811
    admin, engine, config, owner, other, repo, make_intent, sample = ledger_setup
    intent = await make_intent("attempt-reader")
    async with repo() as r:
        ledger = await r.create(sample, intent, CONTRACT, 1, PARAMS)
    scope = AuthenticatedTenant(owner.tenant_id)
    values = {
        "tenant": owner.tenant_id,
        "ledger": ledger.id,
        "task": owner.owner_task_id,
        "gateway": uuid4(),
        "closed": uuid4(),
        "current": uuid4(),
    }
    login = f"attempt_fixture_{values['gateway'].hex}"
    # 管理员只在隔离库准备历史行；运行路径没有 Attempt 写入入口。
    async with admin.begin() as conn:
        await conn.execute(
            text("""
            INSERT INTO public.worker_gateway_principals
                (login_name,tenant_id,gateway_id,status,credential_version,expires_at)
            VALUES (:login,:tenant,:gateway,'ACTIVE',1,now()+interval '1 hour')
        """),
            {**values, "login": login},
        )
        await conn.execute(
            text("""
            INSERT INTO public.worker_gateway_leases
                (tenant_id,ledger_id,gateway_id,gateway_fence,acquired_at,renewed_at,lease_until)
            VALUES (:tenant,:ledger,:gateway,3,now(),now(),now()+interval '1 hour')
        """),
            values,
        )
        await conn.execute(
            text("""
            UPDATE public.worker_side_effects SET current_generation=2
            WHERE tenant_id=:tenant AND id=:ledger
        """),
            values,
        )
        await conn.execute(
            text("""
            INSERT INTO public.worker_side_effect_attempts
                (tenant_id,ledger_id,generation,permit_id,gateway_id,task_fence,gateway_fence,
                 permit_state,reserved_at,lease_until,closed_at,close_reason,provider_request_id)
            VALUES
                (:tenant,:ledger,1,:closed,:gateway,4,2,'CLOSED',now()-interval '2 hours',
                 now()-interval '1 hour',now()-interval '1 hour','EXPIRED','fixture-history'),
                (:tenant,:ledger,2,:current,:gateway,5,3,'RESERVED',now(),
                 now()+interval '10 minutes',NULL,NULL,'fixture-current')
        """),
            values,
        )

    async def verify_reads():
        async with async_sessionmaker(engine)() as session, tenant_transaction(session, scope):
            r = SideEffectAttemptRepository(session, scope, owner.owner_task_id)
            history = await r.list(ledger.id)
            assert [a.generation for a in history] == [2, 1]
            assert await r.read(ledger.id, permit_id=values["current"]) == history[0]
            assert await r.read(ledger.id, generation=1) == history[1]
            assert await r.list(ledger.id, state="CLOSED") == history[1:]
            assert await r.list(ledger.id, before_generation=2) == history[1:]
            assert await r.read_current(ledger.id) == history[0]
            assert await r.read(ledger.id, generation=10) is None
            assert await r.read(uuid4(), permit_id=values["current"]) is None
            assert (history[0].task_fence, history[0].gateway_fence) == (5, 3)
            assert "provider_request_id" not in history[0].model_dump()

    async def denied(db, context, query, params=values):
        with pytest.raises(DBAPIError) as err:
            async with async_sessionmaker(db)() as session, tenant_transaction(session, context):
                await session.execute(text(query), params)
        assert err.value.orig.sqlstate == "42501"

    query = "SELECT * FROM attempt_api.read_current_attempt(:tenant,:task,:ledger)"
    unauthorized = create_async_engine(os.environ["TASK_KERNEL_TEST_IDEM_B_URL"])
    try:
        await asyncio.to_thread(command.upgrade, config, "20261203_18")
        await verify_reads()
        await denied(engine, AuthenticatedTenant(other.tenant_id), query)
        await denied(
            engine,
            AuthenticatedTenant(other.tenant_id),
            query,
            {**values, "tenant": other.tenant_id},
        )
        await denied(engine, scope, query, {**values, "task": uuid4()})
        await denied(unauthorized, scope, query)
        with pytest.raises(DBAPIError) as no_context:
            async with engine.connect() as conn:
                await conn.execute(text(query), values)
        assert no_context.value.orig.sqlstate == "42501"
        async with admin.begin() as conn:
            await conn.execute(text("SET LOCAL ROLE attempt_function_owner"))
            count = text("SELECT count(ledger_id) FROM public.worker_side_effect_attempts")
            assert await conn.scalar(count) == 0
            bind = text("SELECT pg_catalog.set_config('app.tenant_id', :tenant, true)")
            await conn.execute(bind, {"tenant": str(owner.tenant_id)})
            assert await conn.scalar(count) == 2
            await conn.execute(bind, {"tenant": str(other.tenant_id)})
            assert await conn.scalar(count) == 0
        for statement in (
            "SELECT * FROM public.worker_side_effect_attempts",
            "INSERT INTO public.worker_side_effect_attempts DEFAULT VALUES",
            "UPDATE public.worker_side_effect_attempts SET permit_state='CLOSED'",
            "DELETE FROM public.worker_side_effect_attempts",
        ):
            await denied(engine, scope, statement)
        async with admin.connect() as conn:
            assert await conn.scalar(
                text("""
                SELECT relrowsecurity AND relforcerowsecurity
                FROM pg_catalog.pg_class WHERE oid='public.worker_side_effect_attempts'::regclass
            """)
            )
            assert await conn.scalar(
                text("""
                SELECT count(*)=3 AND bool_and(p.prosecdef AND NOT r.rolcanlogin
                    AND NOT r.rolsuper AND NOT r.rolbypassrls
                    AND p.proconfig @> ARRAY['search_path=pg_catalog, pg_temp']
                    AND pg_catalog.has_function_privilege('worker_attempt_reader',p.oid,'EXECUTE')
                    AND NOT EXISTS (
                        SELECT 1 FROM pg_catalog.aclexplode(p.proacl) acl
                        WHERE acl.grantee=0 AND acl.privilege_type='EXECUTE'
                    ))
                FROM pg_catalog.pg_proc p
                JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
                JOIN pg_catalog.pg_roles r ON r.oid=p.proowner WHERE n.nspname='attempt_api'
            """)
            )
        await asyncio.to_thread(command.downgrade, config, "20261203_17")
        async with admin.connect() as conn:
            assert await conn.scalar(
                text("""
                SELECT pg_catalog.to_regprocedure(
                    'attempt_api.read_current_attempt(uuid,uuid,uuid)') IS NULL
            """)
            )
            assert await conn.scalar(
                text("""
                SELECT count(*)=2 FROM public.worker_side_effect_attempts
                WHERE tenant_id=:tenant AND ledger_id=:ledger
            """),
                values,
            )
        await asyncio.to_thread(command.upgrade, config, "20261203_18")
        await verify_reads()
    finally:
        await unauthorized.dispose()
        async with admin.begin() as conn:
            for table in ("worker_side_effect_attempts", "worker_gateway_leases"):
                await conn.execute(
                    text(
                        f"DELETE FROM public.{table} WHERE tenant_id=:tenant AND ledger_id=:ledger"
                    ),
                    values,
                )
            await conn.execute(
                text("""
                DELETE FROM public.worker_gateway_principals
                WHERE tenant_id=:tenant AND gateway_id=:gateway
            """),
                values,
            )

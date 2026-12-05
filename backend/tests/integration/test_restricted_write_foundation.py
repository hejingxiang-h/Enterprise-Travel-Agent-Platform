"""受限授权验收使用独立 PostgreSQL 登录及真实事务。"""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import asyncpg
import pytest
from test_postgresql_engineering_baseline import baseline_tasks as foundation_tasks  # noqa: F401
from test_postgresql_engineering_baseline import connect_as

from app.workers import restricted_write_models as models

pytestmark = pytest.mark.anyio
_MANAGE = "SELECT recovery_api.manage_grant($1,$2,$3,$4,$5,$6,$7,$8)"
_READ = "SELECT recovery_api.read_grant($1,$2,'ANALYZE')"
_CONTEXT = "SELECT pg_catalog.set_config('app.tenant_id',$1,true)"


@pytest.fixture
async def recovery_setup(foundation_tasks):  # noqa: F811
    """仅由隔离数据库管理员种入真实登录映射与受审 Task 范围。"""
    tenant, task = foundation_tasks[0]
    other_tenant, other_task = foundation_tasks[1]
    recovery = uuid4()
    async with connect_as("postgres") as conn, conn.transaction():
        await conn.execute(
            "DELETE FROM public.worker_recovery_authorization_scopes "
            "WHERE login_name='baseline_grant_admin'"
        )
        await conn.execute(
            "DELETE FROM public.worker_recovery_task_grants WHERE recovery_id IN "
            "(SELECT recovery_id FROM public.worker_recovery_principals "
            "WHERE login_name='baseline_recovery')"
        )
        await conn.execute(
            "DELETE FROM public.worker_recovery_principals WHERE login_name='baseline_recovery'"
        )
        await conn.execute(
            """INSERT INTO public.worker_recovery_principals
            (login_name,tenant_id,recovery_id,credential_version,status,expires_at)
            VALUES ('baseline_recovery',$1,$2,1,'ACTIVE',clock_timestamp()+interval '1 hour')""",
            tenant,
            recovery,
        )
        await conn.execute(
            """INSERT INTO public.worker_recovery_authorization_scopes
            VALUES ('baseline_grant_admin',$1,$2,$3,true,true,
                    clock_timestamp()+interval '1 hour')""",
            tenant,
            task,
            uuid4(),
        )
        same_tenant_task = uuid4()
        await conn.execute(
            """INSERT INTO public.agent_tasks
            (tenant_id,id,session_id,agent_id,actor_id,thread_id,status,version,
             deadline,input_ref,version_snapshot)
            SELECT tenant_id,$3,session_id,agent_id,actor_id,$3::uuid::text,status,version,
              deadline,input_ref,version_snapshot FROM public.agent_tasks
              WHERE tenant_id=$1 AND id=$2""",
            tenant,
            task,
            same_tenant_task,
        )
    return tenant, task, recovery, other_tenant, other_task, same_tenant_task


async def _grant(conn, tenant, task, recovery, version=0, revoke=False):
    return await conn.fetchval(
        _MANAGE,
        tenant,
        recovery,
        task,
        version,
        revoke,
        uuid4(),
        ["ANALYZE"],
        datetime.now(UTC) + timedelta(minutes=5),
    )


async def test_real_login_scope_lifecycle_and_rollback(recovery_setup):
    tenant, task, recovery, other_tenant, other_task, same_tenant_task = recovery_setup
    async with connect_as("baseline_grant_admin") as manager:
        tx = manager.transaction()
        await tx.start()
        await manager.execute(_CONTEXT, str(tenant))
        assert await _grant(manager, tenant, task, recovery) == 1
        await tx.rollback()
        async with manager.transaction():
            await manager.execute(_CONTEXT, str(tenant))
            assert await _grant(manager, tenant, task, recovery) == 1

        async with manager.transaction():
            await manager.execute(_CONTEXT, str(other_tenant))
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await _grant(manager, other_tenant, other_task, recovery)
        async with manager.transaction():
            await manager.execute(_CONTEXT, str(tenant))
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await _grant(manager, tenant, same_tenant_task, recovery)

    async with connect_as("baseline_recovery") as runtime:
        assert await runtime.fetchval(_READ, tenant, task) is None
        async with runtime.transaction():
            await runtime.execute(_CONTEXT, str(tenant))
            assert await runtime.fetchval(_READ, tenant, task) == 1
            assert await runtime.fetchval(_READ, tenant, same_tenant_task) is None
        async with runtime.transaction():
            await runtime.execute(_CONTEXT, str(other_tenant))
            assert await runtime.fetchval(_READ, other_tenant, other_task) is None
        for query in (
            "SELECT * FROM public.worker_recovery_task_grants",
            "SET ROLE recovery_auth_function_owner",
            "SET ROLE app_runtime",
        ):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await runtime.execute(query)

    async with connect_as("postgres") as root:
        await root.execute(
            "UPDATE public.worker_recovery_principals SET status='REVOKED', "
            "revoked_at=clock_timestamp() WHERE recovery_id=$1",
            recovery,
        )
    async with connect_as("baseline_recovery") as runtime, runtime.transaction():
        await runtime.execute(_CONTEXT, str(tenant))
        assert await runtime.fetchval(_READ, tenant, task) is None


async def test_recovery_expiry_and_renewal(recovery_setup):
    tenant, task, recovery, *_ = recovery_setup
    async with connect_as("baseline_grant_admin") as manager, manager.transaction():
        await manager.execute(_CONTEXT, str(tenant))
        assert await _grant(manager, tenant, task, recovery) == 1
    async with connect_as("postgres") as root:
        # 准备过期窗口；被测接口依旧使用 PostgreSQL 实际时钟。
        await root.execute(
            """UPDATE public.worker_recovery_task_grants SET
            issued_at=now()-interval '2 minutes',not_before=now()-interval '2 minutes',
            expires_at=now()-interval '1 minute' WHERE recovery_id=$1""",
            recovery,
        )
    async with connect_as("baseline_recovery") as runtime, runtime.transaction():
        await runtime.execute(_CONTEXT, str(tenant))
        assert await runtime.fetchval(_READ, tenant, task) is None
    async with connect_as("baseline_grant_admin") as manager, manager.transaction():
        await manager.execute(_CONTEXT, str(tenant))
        assert await _grant(manager, tenant, task, recovery, 1) == 2

    async with connect_as("postgres") as root:
        rows = await root.fetch(
            "SELECT grant_version,status FROM public.worker_recovery_task_grants "
            "WHERE recovery_id=$1 ORDER BY grant_version",
            recovery,
        )
        assert [tuple(row) for row in rows] == [(1, "SUPERSEDED"), (2, "ACTIVE")]


async def test_force_rls_schema_and_acl():
    async with connect_as("app_migrator") as conn:
        for model in (
            models.WorkerRecoveryPrincipal,
            models.WorkerRecoveryAuthorizationScope,
            models.WorkerRecoveryTaskGrant,
            models.WorkerEvidenceVerifierPrincipal,
            models.WorkerEvidenceVerifierTaskGrant,
            models.ProviderTrustAccount,
            models.ProviderTrustKey,
        ):
            table = model.__table__
            relation = f"public.{table.name}"
            catalog = await conn.fetchrow(
                "SELECT relrowsecurity,relforcerowsecurity FROM pg_class WHERE oid=$1::regclass",
                relation,
            )
            assert tuple(catalog) == (True, True)
            columns = await conn.fetch(
                "SELECT attname FROM pg_attribute WHERE attrelid=$1::regclass "
                "AND attnum>0 AND NOT attisdropped",
                relation,
            )
            assert {row[0] for row in columns} == set(table.columns.keys())
        acl = await conn.fetch("""
            SELECT p.proname,p.prosecdef,r.rolcanlogin,r.rolsuper,r.rolbypassrls,p.proconfig,
                   EXISTS (SELECT 1 FROM pg_catalog.aclexplode(p.proacl) a WHERE a.grantee=0)
            FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner
            WHERE p.pronamespace='recovery_api'::regnamespace ORDER BY p.proname
        """)
        assert [row[0] for row in acl] == ["manage_grant", "read_grant"]
        for row in acl:
            assert tuple(row[1:5]) == (True, False, False, False)
            assert "search_path=pg_catalog, pg_temp" in row[5]
            assert not row[6]
        print("Recovery API ACL", [tuple(row) for row in acl])
    async with connect_as("baseline_worker") as conn:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.fetchval(_READ, uuid4(), uuid4())


async def test_revoke_precedes_renewal_under_real_lock(recovery_setup):
    tenant, task, recovery, *_ = recovery_setup
    async with connect_as("baseline_grant_admin") as a, connect_as("baseline_grant_admin") as b:
        async with a.transaction():
            await a.execute(_CONTEXT, str(tenant))
            assert await _grant(a, tenant, task, recovery) == 1
        async with connect_as("postgres") as observer:
            await observer.execute(
                """UPDATE public.worker_recovery_task_grants SET
                issued_at=now()-interval '2 minutes',not_before=now()-interval '2 minutes',
                expires_at=now()-interval '1 minute' WHERE recovery_id=$1""",
                recovery,
            )
            async with b.transaction():
                await b.execute(_CONTEXT, str(tenant))
                async with a.transaction():
                    await a.execute(_CONTEXT, str(tenant))
                    assert await _grant(a, tenant, task, recovery, 1, True) == 1
                    renewal = asyncio.create_task(_grant(b, tenant, task, recovery, 1))
                    try:
                        async with asyncio.timeout(1.5):
                            while a.get_server_pid() not in await observer.fetchval(
                                "SELECT pg_catalog.pg_blocking_pids($1)",
                                b.get_server_pid(),
                            ):
                                await asyncio.sleep(0.01)
                        print("Recovery renewal waiting on revocation during Principal lock")
                    except BaseException:
                        renewal.cancel()
                        await asyncio.gather(renewal, return_exceptions=True)
                        raise
                with pytest.raises(asyncpg.ObjectNotInPrerequisiteStateError) as denied:
                    await renewal
                assert denied.value.sqlstate == "55000"
            assert (
                await observer.fetchval(
                    "SELECT status FROM public.worker_recovery_task_grants WHERE recovery_id=$1",
                    recovery,
                )
                == "REVOKED"
            )


async def test_duplicate_active_and_foreign_task_constraints(recovery_setup):
    tenant, task, recovery, _, other_task, _ = recovery_setup
    async with connect_as("baseline_grant_admin") as manager, manager.transaction():
        await manager.execute(_CONTEXT, str(tenant))
        assert await _grant(manager, tenant, task, recovery) == 1
    sql = """
        INSERT INTO public.worker_recovery_task_grants
        (tenant_id,recovery_id,task_id,grant_version,authorization_id,purposes,status,
         issued_by,issued_at,not_before,expires_at)
        SELECT tenant_id,recovery_id,$2,2,$3,purposes,status,
               issued_by,issued_at,not_before,expires_at
        FROM public.worker_recovery_task_grants WHERE recovery_id=$1
    """
    async with connect_as("postgres") as conn:
        with pytest.raises(asyncpg.UniqueViolationError) as duplicate:
            await conn.execute(sql, recovery, task, uuid4())
        assert duplicate.value.constraint_name == "ux_recovery_grant_active"
        with pytest.raises(asyncpg.ForeignKeyViolationError) as foreign:
            await conn.execute(sql, recovery, other_task, uuid4())
        assert foreign.value.constraint_name == "fk_recovery_grant_task"
        print("ACTIVE uniqueness SQLSTATE 23505; cross-tenant Task FK SQLSTATE 23503")

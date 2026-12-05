"""真实 LOGIN 的授权闭环验证，仅在隔离数据库运行。"""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import asyncpg
import pytest
from test_postgresql_engineering_baseline import (  # noqa: F401
    baseline_tasks,
    connect_as,
    seed_attempt,
)
from test_restricted_write_foundation import foundation_tasks, recovery_setup  # noqa: F401

pytestmark = pytest.mark.anyio
_CONTEXT = "SELECT pg_catalog.set_config('app.tenant_id',$1,true)"
_PRINCIPAL = "SELECT authorization_api.manage_{}_principal($1,$2,$3,$4,$5,$6)"
_ACCOUNT = "SELECT authorization_api.register_provider_account($1,$2,$3)"
_KEY = "SELECT authorization_api.manage_signing_key($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)"
_GRANT = (
    "SELECT authorization_api.manage_verifier_grant($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)"
)
_READ = "SELECT authorization_api.read_verifier_grant($1,$2,$3,$4,$5)"
_PURPOSE = "VERIFY_SIGNED_PROVIDER_FACT"


def _future(minutes):
    return datetime.now(UTC) + timedelta(minutes=minutes)


async def _unique_login(admin, group):
    """每个用例创建独立临时登录，专项与回归可使用同一隔离数据库。"""
    login = f"phase20_{uuid4().hex}"
    await admin.execute(f"CREATE ROLE {login} LOGIN NOSUPERUSER NOBYPASSRLS")
    password_sql = await admin.fetchval(
        "SELECT format('ALTER ROLE %I PASSWORD %L',$1::text,$2::text)",
        login,
        os.environ["PG_BASELINE_PASSWORD"],
    )
    await admin.execute(password_sql)
    await admin.execute(f"GRANT {group} TO {login}")
    return login


async def _scope(admin, tenant, task, capability):
    await admin.execute(
        "INSERT INTO public.worker_authorization_management_scopes "
        "VALUES ($1,'closure_manager',$2,$3,$4)",
        tenant,
        capability,
        uuid4(),
        _future(50),
    )
    if capability == "VERIFIER_GRANT":
        await admin.execute(
            "INSERT INTO public.worker_verifier_management_tasks VALUES ($1,'closure_manager',$2)",
            tenant,
            task,
        )


async def _rejected(conn, error, sql, *args):
    """实际 SQL 失败回滚至 savepoint，保留同一连接继续检查其他拒绝。"""
    with pytest.raises(error):
        async with conn.transaction():
            await conn.execute(sql, *args)


async def test_verifier_and_trust_lifecycle(baseline_tasks):  # noqa: F811
    (tenant, task), (foreign, foreign_task) = baseline_tasks
    verifier = uuid4()
    async with connect_as("postgres") as admin:
        verifier_login = await _unique_login(admin, "worker_evidence_verifier")
        ledger, _ = await seed_attempt(admin, tenant, task)
        external_ledger, _ = await seed_attempt(admin, foreign, foreign_task)
        provider, account = await admin.fetchrow(
            "SELECT provider,provider_account_ref FROM public.worker_side_effects WHERE id=$1",
            ledger,
        )
        for capability in ("PRINCIPAL", "TRUST", "VERIFIER_GRANT"):
            await _scope(admin, tenant, task, capability)
        sibling = uuid4()
        await admin.execute(
            """INSERT INTO public.agent_tasks
            (tenant_id,id,session_id,agent_id,actor_id,thread_id,status,version,
             deadline,input_ref,version_snapshot)
            SELECT tenant_id,$3,session_id,agent_id,actor_id,$3::uuid::text,status,version,
              deadline,input_ref,version_snapshot FROM public.agent_tasks
              WHERE tenant_id=$1 AND id=$2""",
            tenant,
            task,
            sibling,
        )

    async with connect_as("closure_manager") as manager, manager.transaction():
        await manager.execute(_CONTEXT, str(tenant))
        await manager.execute(
            _PRINCIPAL.format("verifier"),
            tenant,
            verifier,
            verifier_login,
            1,
            _future(40),
            False,
        )
        await _rejected(
            manager,
            asyncpg.UniqueViolationError,
            _PRINCIPAL.format("verifier"),
            tenant,
            uuid4(),
            verifier_login,
            2,
            _future(40),
            False,
        )
        await manager.execute(_ACCOUNT, tenant, provider, account)
        key, newer = str(uuid4()), str(uuid4())
        base_key = (tenant, verifier, provider, account)
        valid_key = bytes.fromhex(
            "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
        )
        for public, signature, starts, ends in (
            (b"bad", 1, _future(1), _future(20)),
            (valid_key, 2, _future(1), _future(20)),
            (valid_key, 1, _future(20), _future(1)),
        ):
            await _rejected(
                manager,
                asyncpg.CheckViolationError,
                _KEY,
                *base_key,
                key,
                public,
                signature,
                starts,
                ends,
                False,
                None,
            )
        await manager.execute(
            _KEY, *base_key, key, valid_key, 1, _future(1), _future(20), False, None
        )
        await _rejected(
            manager,
            asyncpg.CheckViolationError,
            _KEY,
            *base_key,
            key,
            None,
            None,
            None,
            None,
            True,
            _future(5),
        )
        await manager.execute(_KEY, *base_key, key, None, None, None, None, True, _future(-1))
        await manager.execute(
            _KEY, *base_key, newer, valid_key, 1, _future(1), _future(20), False, None
        )
        identity = (tenant, verifier, task, ledger, 1, provider, account, _PURPOSE)
        for wrong in (
            (tenant, verifier, sibling, ledger, 1, provider, account, _PURPOSE),
            (tenant, verifier, task, external_ledger, 1, provider, account, _PURPOSE),
            (tenant, verifier, task, ledger, 999, provider, account, _PURPOSE),
            (tenant, verifier, task, ledger, 1, provider, "unknown", _PURPOSE),
        ):
            await _rejected(
                manager,
                asyncpg.InsufficientPrivilegeError,
                _GRANT,
                *wrong,
                0,
                False,
                None,
                _future(25),
                uuid4(),
            )
        assert await manager.fetchval(_GRANT, *identity, 0, False, None, _future(25), uuid4()) == 1
        await _rejected(
            manager,
            asyncpg.SerializationError,
            _GRANT,
            *identity,
            0,
            False,
            None,
            _future(25),
            uuid4(),
        )
        await manager.execute(_CONTEXT, str(foreign))
        await _rejected(
            manager, asyncpg.InsufficientPrivilegeError, _ACCOUNT, foreign, provider, account
        )

    async with connect_as(verifier_login) as runtime, runtime.transaction():
        await runtime.execute(_CONTEXT, str(tenant))
        assert await runtime.fetchval(_READ, tenant, task, ledger, 1, _PURPOSE) == 1
        assert await runtime.fetchval(_READ, tenant, sibling, ledger, 1, _PURPOSE) is None
        await _rejected(
            runtime, asyncpg.InsufficientPrivilegeError, _ACCOUNT, tenant, provider, account
        )
        await runtime.execute(_CONTEXT, str(foreign))
        assert (
            await runtime.fetchval(_READ, foreign, foreign_task, external_ledger, 1, _PURPOSE)
            is None
        )

    async with connect_as("postgres") as root:
        await root.execute(
            """UPDATE public.worker_evidence_verifier_task_grants SET
            issued_at=now()-interval '2 minutes',not_before=now()-interval '2 minutes',
            expires_at=now()-interval '1 minute' WHERE verifier_id=$1""",
            verifier,
        )
    async with connect_as(verifier_login) as runtime, runtime.transaction():
        await runtime.execute(_CONTEXT, str(tenant))
        assert await runtime.fetchval(_READ, tenant, task, ledger, 1, _PURPOSE) is None
    await _verifier_revoke_race(tenant, identity)
    async with connect_as("closure_manager") as manager, manager.transaction():
        await manager.execute(_CONTEXT, str(tenant))
        independent = _GRANT.removesuffix(")") + ",true)"
        assert (
            await manager.fetchval(independent, *identity, 1, False, None, _future(20), uuid4())
            == 2
        )
    async with connect_as(verifier_login) as runtime, runtime.transaction():
        await runtime.execute(_CONTEXT, str(tenant))
        assert await runtime.fetchval(_READ, tenant, task, ledger, 1, _PURPOSE) == 2
    async with connect_as("closure_manager") as manager, manager.transaction():
        await manager.execute(_CONTEXT, str(tenant))
        await manager.execute(
            _PRINCIPAL.format("verifier"), tenant, verifier, verifier_login, 1, None, True
        )
    async with connect_as(verifier_login) as runtime, runtime.transaction():
        await runtime.execute(_CONTEXT, str(tenant))
        assert await runtime.fetchval(_READ, tenant, task, ledger, 1, _PURPOSE) is None
    async with connect_as("postgres") as admin:
        keys = await admin.fetch(
            "SELECT signing_key_id,revoked_at IS NOT NULL FROM public.worker_provider_trust_keys "
            "WHERE tenant_id=$1",
            tenant,
        )
        assert {tuple(row) for row in keys} == {(key, True), (newer, False)}
        print(
            "Verifier real LOGIN, wrong scope, GUC, key rotation and historical revocation verified"
        )


async def test_recovery_principal_revoke_waits_and_invalidates_existing_session(baseline_tasks):  # noqa: F811
    tenant, task = baseline_tasks[0]
    principal = uuid4()
    async with connect_as("postgres") as root:
        recovery_login = await _unique_login(root, "worker_recovery")
        await _scope(root, tenant, task, "PRINCIPAL")
        await root.execute(
            "INSERT INTO public.worker_recovery_authorization_scopes VALUES "
            "('closure_manager',$1,$2,$3,true,true,$4)",
            tenant,
            task,
            uuid4(),
            _future(50),
        )
        await root.execute("GRANT recovery_grant_admin TO closure_manager")
    async with connect_as("closure_manager") as manager, manager.transaction():
        await manager.execute(_CONTEXT, str(tenant))
        await manager.execute(
            _PRINCIPAL.format("recovery"),
            tenant,
            principal,
            recovery_login,
            1,
            _future(40),
            False,
        )
        assert (
            await manager.fetchval(
                "SELECT recovery_api.manage_grant($1,$2,$3,0,false,$4,ARRAY['ANALYZE'],$5)",
                tenant,
                principal,
                task,
                uuid4(),
                _future(20),
            )
            == 1
        )
    async with (
        connect_as("closure_manager") as manager,
        connect_as(recovery_login) as reader,
        connect_as("postgres") as monitor,
    ):
        tx = manager.transaction()
        await tx.start()
        try:
            await manager.execute(_CONTEXT, str(tenant))
            await manager.execute(
                _PRINCIPAL.format("recovery"), tenant, principal, recovery_login, 1, None, True
            )
            async with reader.transaction():
                await reader.execute(_CONTEXT, str(tenant))
                wait = asyncio.create_task(
                    reader.fetchval("SELECT recovery_api.read_grant($1,$2,'ANALYZE')", tenant, task)
                )
                try:
                    async with asyncio.timeout(1.5):
                        while manager.get_server_pid() not in await monitor.fetchval(
                            "SELECT pg_blocking_pids($1)", reader.get_server_pid()
                        ):
                            await asyncio.sleep(0.01)
                    print("Recovery read blocked by revocation Principal row")
                    # 释放管理事务，读取方必须在同一已建立连接中重新校验。
                    await tx.commit()
                    assert await wait is None
                finally:
                    if not wait.done():
                        wait.cancel()
                        await asyncio.gather(wait, return_exceptions=True)

        finally:
            if manager.is_in_transaction():
                await tx.rollback()


@pytest.mark.parametrize(
    ("race", "expected_code"),
    [
        ("initial-issue", "40001"),
        ("renew-renew", "40001"),
        ("renew-revoke", "40001"),
        ("principal-revoke-issue", "42501"),
    ],
)
async def test_recovery_manager_lock_matrix(race, expected_code, recovery_setup):  # noqa: F811
    tenant, task, principal, *_ = recovery_setup
    manage = "SELECT recovery_api.manage_grant($1,$2,$3,$4,$5,$6,ARRAY['ANALYZE'],$7)"

    async def change(conn, version, revoke):
        return await conn.fetchval(
            manage, tenant, principal, task, version, revoke, uuid4(), _future(20)
        )

    async with connect_as("postgres") as root:
        if race == "principal-revoke-issue":
            await _scope(root, tenant, task, "PRINCIPAL")
        if race.startswith("renew"):
            async with connect_as("baseline_grant_admin") as admin, admin.transaction():
                await admin.execute(_CONTEXT, str(tenant))
                assert await change(admin, 0, False) == 1
            await root.execute(
                """UPDATE public.worker_recovery_task_grants SET
                issued_at=now()-interval '2 minutes',not_before=now()-interval '2 minutes',
                expires_at=now()-interval '1 minute' WHERE recovery_id=$1""",
                principal,
            )

    first_role = "closure_manager" if race == "principal-revoke-issue" else "baseline_grant_admin"
    version = int(race.startswith("renew"))
    async with (
        connect_as(first_role) as a,
        connect_as("baseline_grant_admin") as b,
        connect_as("postgres") as observer,
        b.transaction(),
    ):
        await b.execute(_CONTEXT, str(tenant))
        contender = None
        try:
            async with a.transaction():
                await a.execute(_CONTEXT, str(tenant))
                if race == "principal-revoke-issue":
                    await a.execute(
                        _PRINCIPAL.format("recovery"),
                        tenant,
                        principal,
                        "baseline_recovery",
                        1,
                        None,
                        True,
                    )
                else:
                    assert await change(a, version, False) == version + 1
                contender = asyncio.create_task(change(b, version, race == "renew-revoke"))
                await _assert_waiting(observer, a, b)
            with pytest.raises(asyncpg.PostgresError) as denied:
                await contender
            assert denied.value.sqlstate == expected_code
            rows = await observer.fetch(
                "SELECT grant_version,status FROM public.worker_recovery_task_grants "
                "WHERE recovery_id=$1 ORDER BY grant_version",
                principal,
            )
            expected = (
                []
                if race == "principal-revoke-issue"
                else [(1, "SUPERSEDED"), (2, "ACTIVE")]
                if version
                else [(1, "ACTIVE")]
            )
            assert [tuple(row) for row in rows] == expected
            print(f"Recovery race={race} waited=true SQLSTATE={expected_code} rows={expected}")
        finally:
            if contender and not contender.done():
                contender.cancel()
                await asyncio.gather(contender, return_exceptions=True)


async def _assert_waiting(observer, holder, waiter):
    async with asyncio.timeout(1.5):
        while holder.get_server_pid() not in await observer.fetchval(
            "SELECT pg_blocking_pids($1)", waiter.get_server_pid()
        ):
            await asyncio.sleep(0.01)


async def _verifier_revoke_race(tenant, identity):
    """撤销与续发竞争由真实 Principal 行锁确定顺序。"""
    async with (
        connect_as("closure_manager") as a,
        connect_as("closure_manager") as b,
        connect_as("postgres") as observer,
        b.transaction(),
    ):
        await b.execute(_CONTEXT, str(tenant))
        contender = None
        try:
            async with a.transaction():
                await a.execute(_CONTEXT, str(tenant))
                assert await a.fetchval(_GRANT, *identity, 1, True, None, None, None) == 1
                contender = asyncio.create_task(
                    b.fetchval(_GRANT, *identity, 1, False, None, _future(20), uuid4())
                )
                await _assert_waiting(observer, a, b)
            with pytest.raises(asyncpg.ObjectNotInPrerequisiteStateError) as denied:
                await contender
            assert denied.value.sqlstate == "55000"
            assert (
                await observer.fetchval(
                    "SELECT status FROM public.worker_evidence_verifier_task_grants "
                    "WHERE tenant_id=$1 AND verifier_id=$2",
                    tenant,
                    identity[1],
                )
                == "REVOKED"
            )
            print("Verifier revocation serialized before renewal SQLSTATE=55000")
        finally:
            if contender and not contender.done():
                contender.cancel()
                await asyncio.gather(contender, return_exceptions=True)


async def test_closure_role_matrix_and_table_isolation():
    from app.workers.restricted_write_models import (
        AuthorizationManagementScope,
        VerifierManagementTask,
        WorkerEvidenceVerifierTaskGrant,
    )

    async with connect_as("app_migrator") as db:
        rows = await db.fetch("""
            SELECT p.proname, p.prosecdef, r.rolcanlogin, r.rolsuper, r.rolbypassrls,
                   p.proconfig, EXISTS (
                     SELECT 1 FROM aclexplode(p.proacl) a WHERE a.grantee=0
                   ) AS public_execute
            FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner
            WHERE p.pronamespace='authorization_api'::regnamespace ORDER BY p.proname
        """)
        assert len(rows) == 6
        for row in rows:
            assert tuple(row[1:5]) == (True, False, False, False)
            assert "search_path=pg_catalog, pg_temp" in row[5]
            assert not row[6]
            print("AUTHORIZATION_API", dict(row))
        for model in (
            AuthorizationManagementScope,
            VerifierManagementTask,
            WorkerEvidenceVerifierTaskGrant,
        ):
            table = model.__table__
            flags = await db.fetchrow(
                "SELECT relrowsecurity,relforcerowsecurity FROM pg_class WHERE oid=$1::regclass",
                table.name,
            )
            assert tuple(flags) == (True, True)
            columns = await db.fetch(
                "SELECT attname FROM pg_attribute WHERE attrelid=$1::regclass "
                "AND attnum>0 AND NOT attisdropped",
                table.name,
            )
            assert {r[0] for r in columns} == set(table.columns.keys())
    async with connect_as("baseline_worker") as worker:
        for sql in (
            _READ,
            "SELECT * FROM public.worker_evidence_verifier_task_grants",
            "SET ROLE authorization_function_owner",
        ):
            args = (uuid4(), uuid4(), uuid4(), 1, _PURPOSE) if sql == _READ else ()
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await worker.execute(sql, *args)

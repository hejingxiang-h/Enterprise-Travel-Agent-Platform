"""真实隔离 PostgreSQL 和试验对象适配器验证快照与离线编译。"""

import asyncio
import hashlib
import json
import os
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

import asyncpg
import pytest
from pydantic import SecretBytes
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from test_authorization_closure import _unique_login
from test_postgresql_engineering_baseline import (  # noqa: F401
    baseline_tasks,
    connect_as,
    seed_attempt,
)

from app.workers.idempotency_contracts import (
    IdempotencyFingerprintMismatch,
    OperationContract,
    RequestFingerprinter,
)
from app.workers.trusted_request import (
    ConnectorBinding,
    RequestIntegrityError,
    business_parameters,
    compile_mock_travel,
    mock_travel_build_digest,
)
from app.workers.trusted_request_repository import SnapshotTarget, TrustedRequestRepository

pytestmark = pytest.mark.anyio
_MOCK_ROOT = Path(__file__).resolve().parents[3] / "mock_data"
_VECTOR = json.loads(
    (_MOCK_ROOT / "travel/trusted_request_fixture.json").read_text(encoding="utf-8")
)
_RAW = _VECTOR["business_json"].encode()
_CONTRACT = OperationContract(
    "BASELINE", "FIXTURE", frozenset({"amount", "currency", "operation_key"})
)
_BUILD = mock_travel_build_digest()
_BINDING = ConnectorBinding(
    "mock-travel", "1.0.0", _BUILD, "mock-travel", "test-account", "BASELINE"
)
_GUC = text("SELECT set_config('app.tenant_id',:t,true)")


class TestObjectStore:
    """仅测试，按租户和摘要定位，生产加密及身份保留待验。"""

    __test__ = False

    def __init__(self) -> None:
        self.data: dict[tuple[UUID, str], bytes] = {}

    def write_version(self, tenant_id: UUID, data: bytes) -> str:
        ref = f"sha256:{hashlib.sha256(data).hexdigest()}"
        previous = self.data.setdefault((tenant_id, ref), data)
        assert previous == data
        return ref

    def read_version(self, tenant_id: UUID, ref: str) -> bytes:
        return self.data[(tenant_id, ref)]


@pytest.fixture
async def trusted_case(baseline_tasks):  # noqa: F811
    tenant, task = baseline_tasks[0]
    fingerprinter = RequestFingerprinter(1, {1: SecretBytes(os.urandom(32))})
    mac = fingerprinter.fingerprint(_CONTRACT, business_parameters(_RAW))
    store = TestObjectStore()
    ref = store.write_version(tenant, _RAW)
    async with connect_as("postgres") as db, db.transaction():
        producer = await _unique_login(db, "trusted_snapshot_producer")
        compiler = await _unique_login(db, "trusted_request_compiler")
        ledger, _ = await seed_attempt(db, tenant, task)
        await db.execute(
            "UPDATE public.worker_operation_intents SET parameter_snapshot_ref=$2,"
            "request_fingerprint=$3 WHERE tenant_id=$1",
            tenant,
            ref,
            mac,
        )
        await db.execute(
            "UPDATE public.worker_idempotency_keys SET request_fingerprint=$2 WHERE tenant_id=$1",
            tenant,
            mac,
        )
        await db.execute(
            "UPDATE public.worker_side_effects SET provider='mock-travel',"
            "provider_account_ref='test-account',connector_version='1.0.0' WHERE id=$1",
            ledger,
        )
        await db.execute(
            "INSERT INTO public.worker_provider_trust_accounts "
            "VALUES($1,'mock-travel','test-account')",
            tenant,
        )
        await db.execute(
            """INSERT INTO public.worker_connector_bindings
               VALUES($1,'mock-travel','1.0.0','mock-travel','test-account','BASELINE',$2,NULL)""",
            tenant,
            _BUILD,
        )
        for role, capability in ((producer, "SNAPSHOT"), (compiler, "COMPILE")):
            await db.execute(
                """INSERT INTO public.worker_request_producer_scopes
                   VALUES($1,$2,$3,$4,gen_random_uuid(),now()+interval '1h',NULL)""",
                tenant,
                role,
                task,
                capability,
            )
    return (
        SnapshotTarget(tenant, task, ledger, uuid4(), 1, ref),
        store,
        fingerprinter,
        mac,
        producer,
        compiler,
    )


@pytest.mark.parametrize(
    "tamper",
    [
        b'{"amount":"11.00","currency":"CNY","operation_key":"isolation-example"}',
        b'{"amount":"-0.00","currency":"CNY","operation_key":"x"}',
    ],
)
async def test_canonical_integrity(tamper):
    tenant, snapshot = UUID(int=1), UUID(int=2)
    first = compile_mock_travel(_RAW, tenant, snapshot, _BINDING)
    assert first.request_digest.hex() == _VECTOR["request_digest"]
    assert compile_mock_travel(_RAW, tenant, snapshot, _BINDING) == first
    with pytest.raises(RequestIntegrityError, match="Unsupported connector binding"):
        compile_mock_travel(_RAW, tenant, snapshot, replace(_BINDING, build_digest=bytes(32)))
    if b"-0" in tamper:
        with pytest.raises(RequestIntegrityError):
            compile_mock_travel(tamper, tenant, snapshot, _BINDING)
    else:
        assert (
            compile_mock_travel(tamper, tenant, snapshot, _BINDING).request_digest
            != first.request_digest
        )


async def test_real_trusted_roles_and_immutable_registration(trusted_case):
    target, store, fingerprinter, mac, producer, compiler = trusted_case
    url = make_url(os.environ["TASK_KERNEL_TEST_MIGRATION_URL"])
    engines = [create_async_engine(url.set(username=role)) for role in (producer, compiler)]
    history = (mac, 1, 1)
    try:
        async with AsyncSession(engines[0]) as db, db.begin():
            await db.execute(_GUC, {"t": str(target.tenant)})
            repo = TrustedRequestRepository(db, store)
            with pytest.raises(RequestIntegrityError, match="missing"):
                await repo.register_snapshot(
                    replace(target, object_ref="sha256:" + "0" * 64),
                    _CONTRACT,
                    fingerprinter,
                    history,
                    history,
                )
            with pytest.raises(IdempotencyFingerprintMismatch):
                await repo.register_snapshot(target, _CONTRACT, fingerprinter, (mac, 1, 2), history)
            wrong = store.write_version(target.tenant, _RAW.replace(b'"10.00"', b'"11.00"'))
            with pytest.raises(RequestIntegrityError, match="fingerprint mismatch"):
                await repo.register_snapshot(
                    replace(target, object_ref=wrong), _CONTRACT, fingerprinter, history, history
                )
            for scope in (replace(target, task=uuid4()), replace(target, ledger=uuid4())):
                with pytest.raises(DBAPIError) as denied:
                    async with db.begin_nested():
                        await repo.register_snapshot(
                            scope, _CONTRACT, fingerprinter, history, history
                        )
                assert denied.value.orig.sqlstate == "42501"
            assert (
                await repo.register_snapshot(target, _CONTRACT, fingerprinter, history, history)
                == target.snapshot
            )
            assert (
                await repo.register_snapshot(target, _CONTRACT, fingerprinter, history, history)
                == target.snapshot
            )
        artifact = uuid4()
        async with AsyncSession(engines[1]) as db, db.begin():
            await db.execute(_GUC, {"t": str(target.tenant)})
            repo = TrustedRequestRepository(db, store)
            assert await repo.register_artifact(target, artifact, _BINDING) == artifact
            assert await repo.register_artifact(target, artifact, _BINDING) == artifact
            for altered in (replace(_BINDING, account_ref="other"),):
                with pytest.raises(DBAPIError) as denied:
                    async with db.begin_nested():
                        await repo.register_artifact(target, uuid4(), altered)
                assert denied.value.orig.sqlstate == "42501"
        async with connect_as(compiler) as db:
            for sql in (
                "SET ROLE trusted_request_owner",
                "UPDATE public.compiled_provider_requests SET canonical_version=2",
            ):
                with pytest.raises(asyncpg.InsufficientPrivilegeError) as denied:
                    await db.execute(sql)
                assert denied.value.sqlstate == "42501"
        async with connect_as("postgres") as db:
            assert (
                await db.fetchval(
                    "SELECT count(*) FROM public.compiled_provider_requests WHERE artifact_id=$1",
                    artifact,
                )
                == 1
            )
        print(
            "Trusted LOGIN snapshot/compile, original HMAC, idempotency and denied writes verified"
        )
    finally:
        for engine in engines:
            await engine.dispose()


@pytest.mark.parametrize(
    "different_content", [False, True], ids=["same-content", "different-content"]
)
async def test_two_compiler_logins_compete_for_same_artifact(trusted_case, different_content):
    """两个真实编译者竞争时保留首个登记身份和请求字节摘要。"""
    target, _, _, mac, producer, compiler = trusted_case
    context = "SELECT set_config('app.tenant_id',$1,true)"
    async with connect_as(producer) as db, db.transaction():
        await db.execute(context, str(target.tenant))
        await db.fetchval(
            "SELECT trusted_request_api.register_snapshot($1,$2,$3,$4,1,$5,$6,$7,$7,'v1',"
            "1::smallint,1::smallint,1::smallint,1::smallint)",
            target.tenant,
            target.task,
            target.ledger,
            target.snapshot,
            target.object_ref,
            bytes.fromhex(target.object_ref[7:]),
            mac,
        )
    async with connect_as("postgres") as db, db.transaction():
        competitor = await _unique_login(db, "trusted_request_compiler")
        # 同内容时，两条 LOGIN 模拟同一可信编译服务的独立连接身份。
        await db.execute(
            """INSERT INTO public.worker_request_producer_scopes
               SELECT tenant_id,$2,task_id,capability,producer_id,expires_at,revoked_at
               FROM public.worker_request_producer_scopes WHERE login_name=$1""",
            compiler,
            competitor,
        )

    artifact = uuid4()
    compiled = compile_mock_travel(_RAW, target.tenant, target.snapshot, _BINDING)
    source = bytes.fromhex(target.object_ref[7:])
    competing_digest = hashlib.sha256(compiled.wire + b" ").digest()
    # 构造可通过信封格式校验的不同请求，确保拒绝来自持久幂等约束。
    envelope = json.dumps(
        [
            "travel-artifact-envelope-v1",
            str(target.tenant),
            str(target.snapshot),
            source.hex(),
            _BINDING.connector_id,
            _BINDING.version,
            _BUILD.hex(),
            _BINDING.provider,
            _BINDING.account_ref,
            _BINDING.operation_type,
            competing_digest.hex(),
        ],
        separators=(",", ":"),
    ).encode()
    statement = (
        "SELECT trusted_request_api.register_artifact($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,"
        "$11,$12,$13,$14)"
    )
    args = (
        target.tenant,
        target.task,
        target.ledger,
        target.snapshot,
        artifact,
        _BINDING.connector_id,
        _BINDING.version,
        _BINDING.provider,
        _BINDING.account_ref,
        _BINDING.operation_type,
        _BUILD,
    )
    original = (compiled.request_digest, compiled.envelope_digest, source)
    competing = (competing_digest, hashlib.sha256(envelope).digest(), source)
    async with (
        connect_as(compiler) as first,
        connect_as(competitor) as second,
        connect_as("postgres") as observer,
    ):
        pending = None
        async with second.transaction():
            await second.execute(context, str(target.tenant))
            try:
                async with first.transaction():
                    await first.execute(context, str(target.tenant))
                    assert await first.fetchval(statement, *args, *original) == artifact

                    # 保存点允许在冲突后继续检查同一个连接的事务状态。
                    async def register_competitor():
                        async with second.transaction():
                            return await second.fetchval(
                                statement, *args, *(competing if different_content else original)
                            )

                    pending = asyncio.create_task(register_competitor())
                    async with asyncio.timeout(1.5):
                        while first.get_server_pid() not in await observer.fetchval(
                            "SELECT pg_blocking_pids($1)", second.get_server_pid()
                        ):
                            await asyncio.sleep(0.01)
                    print("Verified PostgreSQL blocking between independent compiler LOGINs")
                if different_content:
                    with pytest.raises(asyncpg.UniqueViolationError) as conflict:
                        await pending
                    assert conflict.value.sqlstate == "23505"
                else:
                    assert await pending == artifact
            finally:
                if pending is not None and not pending.done():
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)
        rows = await observer.fetch(
            "SELECT request_digest,envelope_digest FROM public.compiled_provider_requests "
            "WHERE tenant_id=$1 AND snapshot_id=$2",
            target.tenant,
            target.snapshot,
        )
        assert [tuple(row) for row in rows] == [original[:2]]


async def test_same_snapshot_real_connection_competition(trusted_case):
    target, _, _, mac, producer, _ = trusted_case
    statement = (
        "SELECT trusted_request_api.register_snapshot($1,$2,$3,$4,1,$5,$6,$7,$7,'v1',"
        "1::smallint,1::smallint,1::smallint,1::smallint)"
    )
    args = (
        target.tenant,
        target.task,
        target.ledger,
        target.snapshot,
        target.object_ref,
        bytes.fromhex(target.object_ref[7:]),
        mac,
    )
    context = "SELECT set_config('app.tenant_id',$1,true)"
    async with (
        connect_as(producer) as first,
        connect_as(producer) as second,
        connect_as("postgres") as observer,
        second.transaction(),
    ):
        await second.execute(context, str(target.tenant))
        pending = None
        try:
            async with first.transaction():
                await first.execute(context, str(target.tenant))
                assert await first.fetchval(statement, *args) == target.snapshot
                pending = asyncio.create_task(second.fetchval(statement, *args))
                async with asyncio.timeout(1.5):
                    while first.get_server_pid() not in await observer.fetchval(
                        "SELECT pg_blocking_pids($1)", second.get_server_pid()
                    ):
                        await asyncio.sleep(0.01)
            assert await pending == target.snapshot
            assert (
                await observer.fetchval(
                    "SELECT count(*) FROM public.business_execution_snapshots WHERE snapshot_id=$1",
                    target.snapshot,
                )
                == 1
            )
            with pytest.raises(asyncpg.UniqueViolationError):
                async with second.transaction():
                    await second.fetchval(statement, *args[:3], uuid4(), *args[4:])
            print("Real PostgreSQL snapshot contention, observed blocker and one version")
        finally:
            if pending and not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
    async with connect_as("baseline_worker") as worker, worker.transaction():
        await worker.execute(context, str(target.tenant))
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await worker.fetchval(statement, *args)


async def test_catalog_roles_without_direct_permissions():
    async with connect_as("app_migrator") as admin:
        results = await admin.fetch("""
            SELECT p.proname,p.prosecdef,r.rolcanlogin,r.rolsuper,r.rolbypassrls,
                   EXISTS (SELECT 1 FROM aclexplode(p.proacl) a WHERE a.grantee=0)
            FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner
            WHERE p.pronamespace='trusted_request_api'::regnamespace ORDER BY p.proname
        """)
        assert [row[0] for row in results] == ["register_artifact", "register_snapshot"]
        assert all(tuple(row)[1:] == (True, False, False, False, False) for row in results)
        assert (
            await admin.fetchval("""
            SELECT count(*) FROM pg_class WHERE oid IN
              ('public.business_execution_snapshots'::regclass,
               'public.compiled_provider_requests'::regclass,
               'public.worker_connector_bindings'::regclass,
               'public.worker_request_producer_scopes'::regclass)
              AND relrowsecurity AND relforcerowsecurity
        """)
            == 4
        )
        print("Trusted Request ACL", [tuple(row) for row in results])


async def test_artifact_rollback_directory_revoke_and_object_loss(trusted_case):
    target, store, fingerprinter, mac, producer, compiler = trusted_case
    url = make_url(os.environ["TASK_KERNEL_TEST_MIGRATION_URL"])
    a, b = (create_async_engine(url.set(username=login)) for login in (producer, compiler))
    history = (mac, 1, 1)
    artifact = uuid4()
    try:
        async with AsyncSession(a) as db, db.begin():
            await db.execute(_GUC, {"t": str(target.tenant)})
            await TrustedRequestRepository(db, store).register_snapshot(
                target,
                _CONTRACT,
                fingerprinter,
                history,
                history,
            )
        async with AsyncSession(b) as db:
            tx = await db.begin()
            await db.execute(_GUC, {"t": str(target.tenant)})
            await TrustedRequestRepository(db, store).register_artifact(target, artifact, _BINDING)
            await tx.rollback()
        async with connect_as("postgres") as root:
            assert not await root.fetchval(
                "SELECT 1 FROM public.compiled_provider_requests WHERE artifact_id=$1",
                artifact,
            )
        assert len(store.data) == 2  # 只有对象写入成功；回收由独立的标记与清扫任务负责。
        source_key = (target.tenant, target.object_ref)
        original = store.data.pop(source_key)
        async with AsyncSession(b) as db, db.begin():
            await db.execute(_GUC, {"t": str(target.tenant)})
            with pytest.raises(RequestIntegrityError, match="missing"):
                await TrustedRequestRepository(db, store).register_artifact(
                    target, artifact, _BINDING
                )
            store.data[source_key] = original + b" "
            with pytest.raises(RequestIntegrityError, match="replaced"):
                await TrustedRequestRepository(db, store).register_artifact(
                    target, artifact, _BINDING
                )
        store.data[source_key] = original
        async with (
            connect_as("postgres") as revoker,
            connect_as("postgres") as observer,
            connect_as(compiler) as worker,
            worker.transaction(),
        ):
            await worker.execute("SELECT set_config('app.tenant_id',$1,true)", str(target.tenant))
            compiled = compile_mock_travel(original, target.tenant, target.snapshot, _BINDING)
            pending = None
            try:
                async with revoker.transaction():
                    await revoker.execute(
                        "UPDATE public.worker_connector_bindings SET revoked_at=clock_timestamp() "
                        "WHERE tenant_id=$1",
                        target.tenant,
                    )
                    pending = asyncio.create_task(
                        worker.fetchval(
                            "SELECT trusted_request_api.register_artifact($1,$2,$3,$4,$5,"
                            "'mock-travel','1.0.0','mock-travel','test-account','BASELINE',$6,$7,$8,$9)",
                            target.tenant,
                            target.task,
                            target.ledger,
                            target.snapshot,
                            artifact,
                            _BUILD,
                            compiled.request_digest,
                            compiled.envelope_digest,
                            bytes.fromhex(target.object_ref[7:]),
                        )
                    )
                    async with asyncio.timeout(1.5):
                        while revoker.get_server_pid() not in await observer.fetchval(
                            "SELECT pg_blocking_pids($1)", worker.get_server_pid()
                        ):
                            await asyncio.sleep(0.01)
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await pending
                print("Artifact rollback, object failure and directory revocation race verified")
            finally:
                if pending and not pending.done():
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)
    finally:
        await a.dispose()
        await b.dispose()


async def test_guc_cannot_grant_writer_scope(trusted_case):
    target, _, _, mac, producer, _ = trusted_case
    other_tenant = uuid4()
    sql = (
        "SELECT trusted_request_api.register_snapshot($1,$2,$3,$4,1,$5,$6,$7,$7,'v1',"
        "1::smallint,1::smallint,1::smallint,1::smallint)"
    )
    args = (
        target.task,
        target.ledger,
        target.snapshot,
        target.object_ref,
        bytes.fromhex(target.object_ref[7:]),
        mac,
    )
    set_tenant = "SELECT set_config('app.tenant_id',$1,true)"
    async with connect_as(producer) as db, db.transaction():
        await db.execute(set_tenant, str(other_tenant))
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await db.fetchval(sql, other_tenant, *args)
    async with connect_as("postgres") as scope_admin:
        gateway = await _unique_login(scope_admin, "gateway_reservation_runtime")
        await scope_admin.execute(
            "UPDATE public.worker_request_producer_scopes SET expires_at=clock_timestamp() "
            "WHERE tenant_id=$1",
            target.tenant,
        )
    for login in (producer, gateway):
        async with connect_as(login) as db, db.transaction():
            await db.execute(set_tenant, str(target.tenant))
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await db.fetchval(sql, target.tenant, *args)

"""真实 PostgreSQL 验证权威事实的读取、锁后校验和最小权限。"""

import asyncio
import json
from uuid import uuid4

import asyncpg
import pytest
from fixture_loader import load_fixture
from test_authorization_closure import _unique_login
from test_postgresql_engineering_baseline import baseline_tasks, connect_as  # noqa: F401

pytestmark = pytest.mark.anyio
_CONTEXT = "SELECT set_config('app.tenant_id',$1,true)"
_READ = "SELECT * FROM execution_authority_api.read_fact($1,$2,'BUDGET',$3,$4)"
_PUBLISH = (
    "SELECT authority_publication_api.publish_fact($1,$2,'BUDGET',$3,$4,"
    "clock_timestamp()-interval '1 second',clock_timestamp()+interval '10 minutes',$5::jsonb)"
)
_REVOKE = "SELECT authority_publication_api.revoke_fact($1,$2,'BUDGET',$3,$4)"


@pytest.fixture
async def authority_case(baseline_tasks):  # noqa: F811
    tenant, task = baseline_tasks[0]
    subject = uuid4()
    fixture = load_fixture(
        "travel/execution_authority_fixture.json",
        schema="execution_authority_fixture.schema.json",
        expected_version=1,
    )
    async with connect_as("postgres") as db, db.transaction():
        login = await _unique_login(db, "execution_authority_reader")
        await db.execute(
            "INSERT INTO public.execution_authority_scopes VALUES "
            "($1,$2,$3,gen_random_uuid(),clock_timestamp()+interval '1 hour',NULL)",
            tenant,
            task,
            login,
        )
        await db.execute(
            "INSERT INTO public.execution_authority_facts SELECT "
            "$1,$2,'BUDGET',$3,1,gen_random_uuid(),clock_timestamp()-interval '1 minute',"
            "clock_timestamp()+interval '1 hour',$4::jsonb,"
            "sha256(convert_to(($4::jsonb)::text,'UTF8'))",
            tenant,
            task,
            subject,
            json.dumps(fixture["budget"]),
        )
        await db.execute(
            "INSERT INTO public.execution_authority_current VALUES ($1,$2,'BUDGET',$3,1,NULL)",
            tenant,
            task,
            subject,
        )
    return tenant, task, subject, login, fixture["budget"]


async def test_scoped_current_fact_and_denied_direct_access(authority_case, baseline_tasks):  # noqa: F811
    tenant, task, subject, login, expected = authority_case
    other_tenant, other_task = baseline_tasks[1]
    async with connect_as(login) as db:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await db.fetchrow(_READ, tenant, task, subject, 1)
        async with db.transaction():
            await db.execute(_CONTEXT, str(tenant))
            row = await db.fetchrow(_READ, tenant, task, subject, 1)
            assert json.loads(row["body"]) == expected
            assert len(row["content_digest"]) == 32
            for target_task, version in ((uuid4(), 1), (task, 2)):
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    async with db.transaction():
                        await db.fetchrow(_READ, tenant, target_task, subject, version)
        for sql in (
            "SET ROLE execution_authority_owner",
            "SELECT * FROM execution_authority_facts",
        ):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await db.execute(sql)
        async with db.transaction():
            await db.execute(_CONTEXT, str(other_tenant))
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await db.fetchrow(_READ, other_tenant, other_task, subject, 1)
    async with connect_as("baseline_worker") as worker, worker.transaction():
        await worker.execute(_CONTEXT, str(tenant))
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await worker.fetchrow(_READ, tenant, task, subject, 1)
    async with connect_as("postgres") as observer:
        security = await observer.fetch(
            "SELECT relrowsecurity,relforcerowsecurity FROM pg_catalog.pg_class "
            "WHERE oid IN ('public.execution_authority_scopes'::regclass,"
            "'public.execution_authority_current'::regclass,'public.execution_authority_facts'::regclass)"
        )
        assert [tuple(row) for row in security] == [(True, True)] * 3


async def test_fact_revocation_wins_after_observed_row_lock(authority_case):
    tenant, task, subject, login, _ = authority_case
    async with (
        connect_as(login) as reader,
        connect_as("postgres") as admin,
        connect_as("postgres") as observer,
        reader.transaction(),
    ):
        await reader.execute(_CONTEXT, str(tenant))
        pending = None
        try:
            async with admin.transaction():
                await admin.execute(
                    "UPDATE public.execution_authority_current SET revoked_at=clock_timestamp() "
                    "WHERE tenant_id=$1 AND task_id=$2 AND fact_kind='BUDGET' AND subject_id=$3",
                    tenant,
                    task,
                    subject,
                )
                pending = asyncio.create_task(reader.fetchrow(_READ, tenant, task, subject, 1))
                async with asyncio.timeout(1.5):
                    while admin.get_server_pid() not in await observer.fetchval(
                        "SELECT pg_blocking_pids($1)", reader.get_server_pid()
                    ):
                        await asyncio.sleep(0.01)
            with pytest.raises(asyncpg.InsufficientPrivilegeError) as denied:
                await pending
            assert denied.value.sqlstate == "42501"
            print("Authority current-version revocation won after a real PostgreSQL lock wait")
        finally:
            if pending is not None and not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)


async def test_scoped_publication_version_cas_and_immutable_revocation(authority_case):
    """发布者无直接 DML，版本和撤销在真实数据库中保持历史。"""
    tenant, task, _, reader_login, expected = authority_case
    subject, source = uuid4(), uuid4()
    async with connect_as("postgres") as admin, admin.transaction():
        publisher_login = await _unique_login(admin, "execution_authority_publisher")
        await admin.execute(
            "INSERT INTO public.execution_authority_publish_scopes VALUES "
            "($1,$2,'BUDGET',$3,$4,$5,clock_timestamp()+interval '1 hour',NULL)",
            tenant,
            task,
            subject,
            publisher_login,
            source,
        )

    async with connect_as(publisher_login) as publisher, connect_as(reader_login) as reader:
        params = tenant, task, subject
        body = json.dumps(expected)
        async with publisher.transaction():
            await publisher.execute(_CONTEXT, str(tenant))
            for query, args in (
                (_PUBLISH, (tenant, task, uuid4(), 0, body)),
                ("DELETE FROM public.execution_authority_facts", ()),
                ("SET ROLE execution_authority_publication_owner", ()),
            ):
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    async with publisher.transaction():
                        await publisher.execute(query, *args)
            assert await publisher.fetchval(_PUBLISH, *params, 0, body) == 1
            with pytest.raises(asyncpg.SerializationError):
                async with publisher.transaction():
                    await publisher.fetchval(_PUBLISH, *params, 0, body)
        async with reader.transaction():
            await reader.execute(_CONTEXT, str(tenant))
            row = await reader.fetchrow(_READ, *params, 1)
            assert row["source_id"] == source
            assert json.loads(row["body"]) == expected
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                async with reader.transaction():
                    await reader.fetchval(_PUBLISH, *params, 1, body)
            pending = None

            async def revoke():
                async with publisher.transaction():
                    await publisher.execute(_CONTEXT, str(tenant))
                    await publisher.execute(_REVOKE, *params, 1)

            try:
                pending = asyncio.create_task(revoke())
                async with connect_as("postgres") as observer, asyncio.timeout(1.5):
                    while reader.get_server_pid() not in await observer.fetchval(
                        "SELECT pg_blocking_pids($1)", publisher.get_server_pid()
                    ):
                        await asyncio.sleep(0.01)
                assert not pending.done()
            except BaseException:
                if pending is not None:
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)
                raise
        await pending
        async with reader.transaction():
            await reader.execute(_CONTEXT, str(tenant))
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await reader.fetchrow(_READ, *params, 1)
        async with publisher.transaction():
            await publisher.execute(_CONTEXT, str(tenant))
            await publisher.execute(_REVOKE, *params, 1)
            assert await publisher.fetchval(_PUBLISH, *params, 1, body) == 2

    async with connect_as("postgres") as observer:
        versions = await observer.fetch(
            "SELECT fact_version FROM public.execution_authority_facts WHERE tenant_id=$1 "
            "AND task_id=$2 AND subject_id=$3 ORDER BY fact_version",
            *params,
        )
        assert [row["fact_version"] for row in versions] == [1, 2]
        assert (
            await observer.fetchval(
                "SELECT revoked_by FROM public.execution_authority_revocations WHERE tenant_id=$1 "
                "AND task_id=$2 AND subject_id=$3 AND fact_version=1",
                *params,
            )
            == source
        )

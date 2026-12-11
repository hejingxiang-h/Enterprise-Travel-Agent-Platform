"""真实 PostgreSQL 会话验证内部公钥目录权限及撤销竞争。"""

import asyncio
from uuid import uuid4

import asyncpg
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_authorization_closure import _unique_login
from test_postgresql_engineering_baseline import baseline_tasks, connect_as  # noqa: F401

pytestmark = pytest.mark.anyio
_CONTEXT = "SELECT set_config('app.tenant_id',$1,true)"
_READ = "SELECT * FROM execution_proof_key_api.read_key($1,$2,$3,1)"
_REVOKE = "SELECT execution_proof_key_api.revoke_key($1,$2,$3,1,transaction_timestamp())"


async def test_key_roles_and_revocation_wins_waiting_verifier(baseline_tasks):  # noqa: F811
    tenant, task = baseline_tasks[0]
    issuer_id, verifier_id, admin_id = uuid4(), uuid4(), uuid4()
    key_id = f"fixture-{uuid4().hex}"
    public_key = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    async with connect_as("postgres") as admin, admin.transaction():
        issuer = await _unique_login(admin, "execution_proof_issuer")
        verifier = await _unique_login(admin, "execution_proof_verifier")
        key_admin = await _unique_login(admin, "execution_proof_key_admin")
        for role, identity, purpose in (
            (issuer, issuer_id, "ISSUER"),
            (verifier, verifier_id, "VERIFIER"),
            (key_admin, admin_id, "KEY_ADMIN"),
        ):
            await admin.execute(
                "INSERT INTO public.execution_proof_principals VALUES "
                "($1,$2,$3,$4,1,$5,clock_timestamp()+interval '1 hour',NULL)",
                tenant,
                task,
                role,
                identity,
                purpose,
            )
        await admin.execute(
            "INSERT INTO public.execution_proof_keys VALUES "
            "($1,$2,$3,1,$4,1,'ISSUER',$5,clock_timestamp()-interval '1 second',"
            "clock_timestamp()+interval '10 minutes')",
            tenant,
            task,
            key_id,
            issuer_id,
            public_key,
        )
    params = tenant, task, key_id
    for unauthorized in (issuer, key_admin, "baseline_worker"):
        async with connect_as(unauthorized) as db, db.transaction():
            await db.execute(_CONTEXT, str(tenant))
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await db.fetchrow(_READ, *params)
    async with (
        connect_as(verifier) as reader,
        connect_as(key_admin) as revoker,
        connect_as("postgres") as observer,
    ):
        async with reader.transaction():
            await reader.execute(_CONTEXT, str(tenant))
            assert tuple(await reader.fetchrow(_READ, *params)) == (public_key, issuer_id, 1)
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                async with reader.transaction():
                    await reader.execute(_REVOKE, *params)
        async with reader.transaction():
            await reader.execute(_CONTEXT, str(tenant))
            pending = None
            try:
                async with revoker.transaction():
                    await revoker.execute(_CONTEXT, str(tenant))
                    await revoker.execute(_REVOKE, *params)
                    pending = asyncio.create_task(reader.fetchrow(_READ, *params))
                    async with asyncio.timeout(1.5):
                        while revoker.get_server_pid() not in await observer.fetchval(
                            "SELECT pg_blocking_pids($1)", reader.get_server_pid()
                        ):
                            await asyncio.sleep(0.01)
                with pytest.raises(asyncpg.InsufficientPrivilegeError) as denied:
                    await pending
                assert denied.value.sqlstate == "42501"
                print("Verifier read blocked on key revocation, then denied")
            finally:
                if pending is not None and not pending.done():
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)
        assert (
            await observer.fetchval(
                "SELECT revoked_by FROM public.execution_proof_key_revocations "
                "WHERE (tenant_id,task_id,key_id)=($1,$2,$3)",
                *params,
            )
            == admin_id
        )

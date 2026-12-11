"""验证 M32 的实际 PostgreSQL 父键、RLS 和新表访问边界。"""

import asyncpg
import pytest
from test_authorization_closure import _unique_login
from test_postgresql_engineering_baseline import connect_as

pytestmark = pytest.mark.anyio
_TABLES = (
    "worker_attempt_evidence_facts",
    "worker_evidence_processing_todos",
    "worker_evidence_processing_receipts",
)


async def test_recovery_storage_has_complete_foreign_keys():
    async with connect_as("postgres") as db:
        rows = await db.fetch(
            """
            SELECT c.conname, c.convalidated, c.confdeltype::text, i.indisunique,
                   i.indpred IS NULL AS unfiltered
            FROM pg_catalog.pg_constraint c
            JOIN pg_catalog.pg_index i ON i.indexrelid = c.conindid
            WHERE c.contype = 'f'
              AND c.conrelid = ANY(
                  ARRAY(SELECT to_regclass('public.' || name) FROM unnest($1::text[]) AS t(name))
              )
            """,
            list(_TABLES),
        )
    assert {row["conname"] for row in rows} == {
        "fk_attempt_evidence_ledger",
        "fk_attempt_evidence_attempt",
        "fk_attempt_evidence_verifier",
        "fk_attempt_evidence_key",
        "fk_evidence_todo_fact",
        "fk_evidence_receipt_todo",
        "fk_evidence_receipt_event",
    }
    assert all(
        row["convalidated"]
        and row["confdeltype"] == "r"
        and row["indisunique"]
        and row["unfiltered"]
        for row in rows
    )


@pytest.mark.parametrize("role", ["app_runtime", "worker_evidence_verifier", "worker_recovery"])
async def test_real_login_cannot_access_unexposed_recovery_storage(role: str):
    async with connect_as("postgres") as admin, admin.transaction():
        login = role if role == "app_runtime" else await _unique_login(admin, role)
    async with connect_as(login) as db:
        for table in _TABLES:
            flags = await db.fetchrow(
                """
                SELECT relrowsecurity, relforcerowsecurity
                FROM pg_catalog.pg_class WHERE oid = to_regclass('public.' || $1)
                """,
                table,
            )
            assert tuple(flags) == (True, True)
            assert not await db.fetchval(
                "SELECT has_table_privilege(session_user, 'public.' || $1, 'INSERT,UPDATE,DELETE')",
                table,
            )
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await db.fetchval(f"SELECT count(*) FROM public.{table}")

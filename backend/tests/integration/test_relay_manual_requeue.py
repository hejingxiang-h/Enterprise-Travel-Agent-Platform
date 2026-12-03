"""真实数据库验证人工重排，不安装 Worker Runtime。"""

import os
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from test_task_kernel_postgres import creation, kernel  # noqa: F401

from app.harness.relay_repository import RelayRepository
from app.harness.task_manager import TaskManager
from app.infrastructure.database.tenant_context import AuthenticatedTenant, tenant_transaction

pytestmark = pytest.mark.anyio


async def test_manual_requeue_auth_audit_and_budget(kernel):  # noqa: F811
    urls = [os.getenv(f"TASK_KERNEL_TEST_{role}_URL") for role in ("ADMIN", "OPERATOR", "RELAY")]
    if not all(urls):
        pytest.skip("requires isolated PostgreSQL administrator, operator and Relay logins")
    admin, operator, relay = [create_async_engine(url, hide_parameters=True) for url in urls]
    repo = RelayRepository(relay)
    _, database, _, (fixture, foreign_fixture) = kernel
    principal = fixture[0]
    arguments = {"actor": principal.actor_id, "tenant": principal.tenant_id}

    async def trusted(sql, params=None):
        async with admin.begin() as conn:
            return await conn.execute(text(sql), params)

    async def receipt(state):
        assert state in {
            "ABSENT",
            "UNAVAILABLE",
            "RECEIVED",
            "PROCESSING",
            "COMPLETED",
            "TERMINAL_REJECTED",
        }
        await trusted(
            "WITH locked AS (SELECT tenant_id,id FROM outbox_events "
            "WHERE tenant_id=:tenant AND id=:event FOR UPDATE) "
            "INSERT INTO relay_requeue_receipt_checks "
            "(tenant_id,event_id,receipt_status,valid_until) "
            "SELECT tenant_id,id,:state,clock_timestamp()+interval '2 minutes' FROM locked "
            "ON CONFLICT (tenant_id,event_id) DO UPDATE SET receipt_status=excluded.receipt_status,"
            " checked_at=excluded.checked_at,valid_until=excluded.valid_until",
            {**arguments, "state": state},
        )

    async def request(params):
        async with operator.begin() as conn:
            return await conn.scalar(
                text("SELECT dispatch_api.requeue_failed(:event,:actor,:reason,:approval,:req)"),
                params,
            )

    async def approve(params):
        await trusted(
            "INSERT INTO relay_requeue_approvals "
            "(tenant_id,id,event_id,actor_id,request_id,expires_at)"
            " VALUES (:tenant,:approval,:event,:actor,:req,clock_timestamp()+interval '1 hour')",
            params,
        )

    try:
        async with database.session() as session:
            task = (await TaskManager(session, principal).create(creation(fixture))).task
            async with tenant_transaction(session, AuthenticatedTenant(principal.tenant_id)):
                arguments["event"] = await session.scalar(
                    text("SELECT id FROM outbox_events WHERE task_id=:task"), {"task": task.id}
                )
            other_principal = foreign_fixture[0]
            other = (
                await TaskManager(session, other_principal).create(creation(foreign_fixture))
            ).task
            async with tenant_transaction(session, AuthenticatedTenant(other_principal.tenant_id)):
                foreign_event = await session.scalar(
                    text("SELECT id FROM outbox_events WHERE task_id=:task"), {"task": other.id}
                )
        claim = next(
            c for c in await repo.claim("manual-fixture", 16) if c.event_id == arguments["event"]
        )
        previous = await repo.reserve(claim, "manual-fixture")
        assert previous is not None
        assert await repo.finalize(
            claim, "manual-fixture", previous, "NOT_ATTEMPTED", "PAYLOAD_INVALID"
        )
        arguments.update(reason="RECONCILED", approval=uuid4(), req=uuid4())
        assert await request(arguments) == "DENIED"
        await trusted(
            "INSERT INTO relay_operator_bindings (tenant_id,actor_id,login_role)"
            " VALUES (:tenant,:actor,'relay_test_operator')",
            arguments,
        )
        assert await request({**arguments, "actor": foreign_fixture[0].actor_id}) == "DENIED"
        assert await request({**arguments, "event": foreign_event}) == "DENIED"
        assert await request(arguments) == "APPROVAL_REQUIRED"
        await approve(arguments)
        assert await request(arguments) == "RECEIPT_OR_TASK_BLOCKED"
        for state in ("UNAVAILABLE", "RECEIVED", "PROCESSING", "COMPLETED", "TERMINAL_REJECTED"):
            await receipt(state)
            assert await request(arguments) == "RECEIPT_OR_TASK_BLOCKED", state
        await receipt("ABSENT")
        await trusted("UPDATE agent_tasks SET status='COMPLETED' WHERE id=:task", {"task": task.id})
        assert await request(arguments) == "RECEIPT_OR_TASK_BLOCKED"
        await trusted("UPDATE agent_tasks SET status='PENDING' WHERE id=:task", {"task": task.id})
        for cycle in (1, 2):
            assert await request(arguments) == "REQUEUED"
            assert await request(arguments) == "REPLAYED"
            assert (
                await request({**arguments, "reason": "OPERATOR_REVIEW"}) == "IDEMPOTENCY_CONFLICT"
            )
            claimed = next(
                c for c in await repo.claim("manual-next", 16) if c.event_id == claim.event_id
            )
            attempt = await repo.reserve(claimed, "manual-next")
            assert attempt is not None
            await receipt("PROCESSING")
            assert not await repo.start(claimed, "manual-next", attempt)
            await receipt("ABSENT")
            assert await repo.finalize(
                claimed, "manual-next", attempt, "NOT_ATTEMPTED", "PAYLOAD_INVALID"
            )
            arguments.update(approval=uuid4(), req=uuid4())
            await approve(arguments)
            stored = await trusted(
                "SELECT a.budget_cycle,r.prior_error_code,r.actor_id,r.reason_code"
                " FROM outbox_publish_attempts a JOIN relay_requeue_audit r USING"
                " (tenant_id,event_id,budget_cycle) WHERE attempt_id=:attempt",
                {"attempt": attempt},
            )
            assert stored.one() == (cycle, "PAYLOAD_INVALID", principal.actor_id, "RECONCILED")
        assert await request(arguments) == "BUDGET_EXHAUSTED"
        assert await repo.manual_requeue_total() == 2
        archived = await trusted(
            "SELECT status,error_code,budget_cycle FROM outbox_publish_attempts "
            "WHERE attempt_id=:id",
            {"id": previous},
        )
        assert archived.one() == ("FINALIZED", "PAYLOAD_INVALID", 0)
        async with database.session() as session:
            assert (await TaskManager(session, principal).get(task.id)).status == "PENDING"
        async with operator.begin() as conn:
            with pytest.raises(DBAPIError) as failure:
                await conn.execute(text("UPDATE outbox_events SET status='PENDING'"))
            assert failure.value.orig.sqlstate == "42501"
    finally:
        if "event" in arguments:
            await receipt("UNAVAILABLE")
        for engine in (admin, operator, relay):
            await engine.dispose()

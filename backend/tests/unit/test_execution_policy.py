"""策略计算测试不作为数据库授权通过的证据。"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fixture_loader import load_fixture

from app.workers.execution_authority import AuthorityFact
from app.workers.execution_policy import (
    BookingFacts,
    BookingScope,
    DecisionDenied,
    evaluate_booking_facts,
)

_NOW = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def scoped_policy():
    data = load_fixture(
        "travel/execution_authority_fixture.json",
        schema="execution_authority_fixture.schema.json",
        expected_version=1,
    )
    requester, executor, approver, tenant, task, ledger = (UUID(int=i) for i in range(1, 7))
    scope = BookingScope(
        **data["quote"],
        tenant_id=tenant,
        task_id=task,
        ledger_id=ledger,
        requester_id=requester,
        executor_id=executor,
    )

    def fact(kind, body, *, subject=ledger):
        return AuthorityFact(
            tenant_id=tenant,
            task_id=task,
            fact_kind=kind,
            subject_id=subject,
            fact_version=1,
            source_id=UUID(int=7),
            not_before=_NOW - timedelta(seconds=1),
            expires_at=_NOW + timedelta(seconds=1),
            body=body,
            content_digest=bytes(32),
        )

    facts = BookingFacts(
        identity=fact("IDENTITY", dict(requester_id=requester, executor_id=executor)),
        role=fact("ROLE", data["requester_role"], subject=requester),
        budget=fact("BUDGET", data["budget"]),
        quote=fact("QUOTE", data["quote"]),
        policy=fact("POLICY", data["policy"]),
        approval=fact(
            "APPROVAL",
            dict(
                requester_id=requester,
                executor_id=executor,
                approver_id=approver,
                request_digest=scope.request_digest,
                policy_version=1,
            ),
        ),
    )
    return scope, facts


def test_manual_and_explicit_exemption(scoped_policy):
    scope, facts = scoped_policy
    assert evaluate_booking_facts(scope, facts, db_time=_NOW) == "MANUAL"
    absent = facts.model_copy(update={"approval": None})
    with pytest.raises(DecisionDenied, match="Manual approval"):
        evaluate_booking_facts(scope, absent, db_time=_NOW)
    permissive = facts.policy.model_copy(
        update={"body": facts.policy.body | {"allow_exemption": True}}
    )
    assert (
        evaluate_booking_facts(
            scope,
            absent.model_copy(update={"policy": permissive}),
            db_time=_NOW,
        )
        == "POLICY_EXEMPTION"
    )


@pytest.mark.parametrize(
    "change", ["scope", "expiry", "budget", "digest", "policy", "self-approval"]
)
def test_policy_default_deny(scoped_policy, change):
    scope, facts = scoped_policy
    match change:
        case "scope":
            updates = {"role": facts.role.model_copy(update={"task_id": UUID(int=50)})}
        case "expiry":
            updates = {"quote": facts.quote.model_copy(update={"expires_at": _NOW})}
        case "budget":
            body = facts.budget.body | {"available_minor": scope.amount_minor - 1}
            updates = {"budget": facts.budget.model_copy(update={"body": body})}
        case "digest":
            body = facts.quote.body | {"request_digest": "0" * 64}
            updates = {"quote": facts.quote.model_copy(update={"body": body})}
        case "policy":
            updates = {"policy": facts.policy.model_copy(update={"fact_version": 2})}
        case "self-approval":
            body = facts.approval.body | {"approver_id": scope.requester_id}
            updates = {"approval": facts.approval.model_copy(update={"body": body})}
    with pytest.raises(DecisionDenied):
        evaluate_booking_facts(scope, facts.model_copy(update=updates), db_time=_NOW)

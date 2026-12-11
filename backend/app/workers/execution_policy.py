"""隔离预订的策略判定。数据库入口仍须原子复核并登记决定。"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.workers.execution_authority import AuthorityFact

_Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
_Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_Minor = Annotated[int, Field(ge=0, le=10**12, strict=True)]


class DecisionDenied(ValueError):
    """事实超出当前策略或无法证明适用。"""


class _StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _Identity(_StrictBody):
    requester_id: UUID
    executor_id: UUID


class _Role(_StrictBody):
    role: Literal["TRAVEL_REQUESTER"]


class _Budget(_StrictBody):
    available_minor: _Minor
    currency: _Currency


class _Quote(_StrictBody):
    provider_account: str
    connector_id: str
    connector_version: str
    request_digest: _Digest
    amount_minor: _Minor
    quote_version: int = Field(ge=1, strict=True)
    currency: _Currency


class _Policy(_StrictBody):
    operation: Literal["BOOK_FLIGHT"]
    provider_account: str
    connector_id: str
    connector_version: str
    max_minor: _Minor
    currency: _Currency
    allow_exemption: bool = Field(default=False, strict=True)


class _Approval(_StrictBody):
    requester_id: UUID
    executor_id: UUID
    approver_id: UUID
    request_digest: _Digest
    policy_version: int = Field(ge=1, strict=True)


class BookingScope(_StrictBody):
    """在可信对象复算后得到的精确预订范围。"""

    tenant_id: UUID
    task_id: UUID
    ledger_id: UUID
    requester_id: UUID
    executor_id: UUID
    provider_account: str
    connector_id: str
    connector_version: str
    request_digest: _Digest
    amount_minor: _Minor
    quote_version: int = Field(ge=1, strict=True)
    currency: _Currency


class BookingFacts(_StrictBody):
    """已按相同租户、Task 和操作作用域从权威入口取得的版本。"""

    identity: AuthorityFact
    role: AuthorityFact
    budget: AuthorityFact
    quote: AuthorityFact
    policy: AuthorityFact
    approval: AuthorityFact | None = None


def evaluate_booking_facts(
    scope: BookingScope, facts: BookingFacts, *, db_time: datetime
) -> Literal["MANUAL", "POLICY_EXEMPTION"]:
    """默认拒绝。成功判定只供后续持久化入口使用，不授予执行资格。"""
    try:
        bindings = [
            (facts.identity, "IDENTITY", scope.ledger_id),
            (facts.role, "ROLE", scope.requester_id),
            (facts.budget, "BUDGET", scope.ledger_id),
            (facts.quote, "QUOTE", scope.ledger_id),
            (facts.policy, "POLICY", scope.ledger_id),
        ]
        if facts.approval is not None:
            bindings.append((facts.approval, "APPROVAL", scope.ledger_id))
        for fact, kind, subject in bindings:
            if (fact.tenant_id, fact.task_id, fact.fact_kind, fact.subject_id) != (
                scope.tenant_id,
                scope.task_id,
                kind,
                subject,
            ) or not fact.not_before <= db_time < fact.expires_at:
                raise DecisionDenied("Authority fact is outside its scope or effective window")
        identity = _Identity.model_validate(facts.identity.body)
        _Role.model_validate(facts.role.body)
        budget = _Budget.model_validate(facts.budget.body)
        quote = _Quote.model_validate(facts.quote.body)
        policy = _Policy.model_validate(facts.policy.body)
        approval = _Approval.model_validate(facts.approval.body) if facts.approval else None
    except (ValidationError, TypeError) as exc:
        raise DecisionDenied("Invalid authority fact") from exc

    if (
        scope.requester_id == scope.executor_id
        or (identity.requester_id, identity.executor_id) != (scope.requester_id, scope.executor_id)
        or scope.currency != budget.currency
        or scope.amount_minor <= 0
        or scope.amount_minor > min(budget.available_minor, policy.max_minor)
        or quote.model_dump() != scope.model_dump(include=set(_Quote.model_fields))
        or policy.model_dump(
            include={"provider_account", "connector_id", "connector_version", "currency"}
        )
        != scope.model_dump(
            include={"provider_account", "connector_id", "connector_version", "currency"}
        )
    ):
        raise DecisionDenied("Booking does not match authority scope")
    if approval is None:
        if policy.allow_exemption:
            return "POLICY_EXEMPTION"
        raise DecisionDenied("Manual approval required")
    if (
        (approval.requester_id, approval.executor_id) != (scope.requester_id, scope.executor_id)
        or approval.approver_id in (scope.requester_id, scope.executor_id)
        or approval.request_digest != scope.request_digest
        or approval.policy_version != facts.policy.fact_version
    ):
        raise DecisionDenied("Approval does not match current policy and booking")
    return "MANUAL"

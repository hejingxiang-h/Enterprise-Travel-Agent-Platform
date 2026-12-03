"""结构校验与本地上下文隔离。"""

import asyncio
from uuid import uuid4

import pytest

from app.workers.entry_context import current_tenant, worker_tenant
from app.workers.entry_errors import (
    EventIdentityMismatch,
    InvalidEventEnvelope,
    TenantResolutionFailed,
    UnsupportedEventType,
    UnsupportedSchemaVersion,
)
from app.workers.entry_identity import LocatedEvent
from app.workers.event_envelope import validate_envelope


def envelope() -> dict[str, str | int]:
    """构造符合 Relay 合同的 JSON 字段。"""
    return {
        "event_id": str(uuid4()),
        "aggregate_id": str(uuid4()),
        "event_type": "task.created",
        "aggregate_type": "TASK",
        "schema_version": 1,
    }


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("event_id", "invalid", InvalidEventEnvelope),
        ("aggregate_id", 42, InvalidEventEnvelope),
        ("event_type", "task.updated", UnsupportedEventType),
        ("schema_version", True, UnsupportedSchemaVersion),
        ("schema_version", 2, UnsupportedSchemaVersion),
        ("tenant_id", "untrusted", InvalidEventEnvelope),
        ("permissions", ["execute"], InvalidEventEnvelope),
    ],
)
def test_envelope_rejections(field, value, error):
    payload = envelope()
    with pytest.raises(error):
        validate_envelope({**payload, field: value}, payload["event_id"])


def test_contract_and_task_id_binding():
    payload = envelope()
    parsed = validate_envelope(payload, payload["event_id"])
    assert parsed.model_dump() == payload
    with pytest.raises(EventIdentityMismatch):
        validate_envelope(payload, str(uuid4()))
    with pytest.raises(InvalidEventEnvelope):
        validate_envelope(parsed, payload["event_id"])
    payload.pop("aggregate_id")
    with pytest.raises(InvalidEventEnvelope):
        validate_envelope(payload, payload["event_id"])


@pytest.mark.anyio
async def test_context_isolated_and_reset_on_exception():
    locations = [LocatedEvent(uuid4(), uuid4(), uuid4()) for _ in range(2)]
    barrier = asyncio.Barrier(2)

    async def check(located):
        assert current_tenant() is None
        with pytest.raises(RuntimeError), worker_tenant(located) as context:
            await barrier.wait()
            assert current_tenant() == context
            with pytest.raises(TenantResolutionFailed), worker_tenant(located):
                pytest.fail("Nested scope accepted")
            raise RuntimeError
        assert current_tenant() is None

    await asyncio.gather(*(check(location) for location in locations))
    with pytest.raises(TenantResolutionFailed), worker_tenant(object()):
        pytest.fail("Arbitrary object accepted")
    assert current_tenant() is None

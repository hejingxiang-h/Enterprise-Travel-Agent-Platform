"""验证键稳定性及无损、版本化的指纹规范。"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal, localcontext
from uuid import uuid4

import pytest
from pydantic import SecretBytes

from app.workers.idempotency_contracts import (
    IdempotencyFingerprintMismatch,
    IdempotencyKeyInvalid,
    IdempotencyKeyProvider,
    OperationContract,
    OperationIdentity,
    RequestFingerprinter,
)

CONTRACT = OperationContract("TRAVEL_FIXTURE", "TEST", frozenset({"amount"}), frozenset({"extra"}))


def test_key_is_stable_and_separate_from_task_and_event() -> None:
    identity = OperationIdentity(uuid4(), uuid4(), uuid4(), uuid4())
    key = IdempotencyKeyProvider.digest(identity, CONTRACT)
    assert IdempotencyKeyProvider.digest(replace(identity, owner_event_id=uuid4()), CONTRACT) == key
    for changed in (
        replace(identity, operation_id=uuid4()),
        replace(identity, tenant_id=uuid4()),
    ):
        assert IdempotencyKeyProvider.digest(changed, CONTRACT) != key
    assert (
        IdempotencyKeyProvider.digest(identity, replace(CONTRACT, operation_scope="OTHER")) != key
    )
    with pytest.raises(IdempotencyKeyInvalid):
        replace(identity, key_version=2)


def test_fingerprint_normalizes_time_numbers_and_object_order() -> None:
    fp = RequestFingerprinter(1, {1: SecretBytes(b"a" * 32)})
    at = datetime(2026, 1, 1, tzinfo=UTC)
    with localcontext() as context:
        context.prec = 3
        assert fp.fingerprint(
            CONTRACT, {"amount": Decimal("123456789.0100"), "extra": {"a": at, "b": [1, 2]}}
        ) == fp.fingerprint(
            CONTRACT,
            {
                "extra": {
                    "b": [Decimal("1.0"), 2],
                    "a": at.astimezone(timezone(timedelta(hours=8))),
                },
                "amount": Decimal("123456789.01"),
                "trace_id": "ignored",
            },
        )
        assert fp.fingerprint(CONTRACT, {"amount": Decimal("123456789.01")}) != fp.fingerprint(
            CONTRACT, {"amount": Decimal("123456789.02")}
        )


def test_fingerprint_distinguishes_missing_null_empty_and_sensitive_values() -> None:
    fp = RequestFingerprinter(1, {1: SecretBytes(b"a" * 32)})
    variants = ({"amount": 1}, *({"amount": 1, "extra": x} for x in (None, "", "private")))
    digests = {fp.fingerprint(CONTRACT, value) for value in variants}
    assert len(digests) == 4 and all(len(value) == 32 for value in digests)


@pytest.mark.parametrize("value", [1.5, Decimal("NaN"), datetime(2026, 1, 1), object()])
def test_fingerprint_rejects_ambiguous_values(value: object) -> None:
    fp = RequestFingerprinter(1, {1: SecretBytes(b"a" * 32)})
    with pytest.raises(IdempotencyKeyInvalid):
        fp.fingerprint(CONTRACT, {"amount": value})


def test_fingerprint_rejects_unknown_or_missing_fields() -> None:
    fp = RequestFingerprinter(1, {1: SecretBytes(b"a" * 32)})
    for request in ({"extra": 0}, {"amount": 1, "currency": "CNY"}):
        with pytest.raises(IdempotencyKeyInvalid):
            fp.fingerprint(CONTRACT, request)


def test_fingerprint_supports_old_secret_versions() -> None:
    old = RequestFingerprinter(1, {1: SecretBytes(b"a" * 32)})
    new = RequestFingerprinter(2, {1: SecretBytes(b"a" * 32), 2: SecretBytes(b"b" * 32)})
    request = {"amount": 1}
    assert new.fingerprint(CONTRACT, request, key_version=1) == old.fingerprint(CONTRACT, request)
    assert new.fingerprint(CONTRACT, request) != old.fingerprint(CONTRACT, request)
    with pytest.raises(IdempotencyFingerprintMismatch):
        new.fingerprint(CONTRACT, request, key_version=3)


def test_parameter_contract_version_format_and_legacy_default() -> None:
    """默认 v1 保持兼容，版本标识禁止空值、空格和自由文本。"""
    assert CONTRACT.contract_version == "v1"
    assert replace(CONTRACT, contract_version="v2.1").contract_version == "v2.1"
    for invalid in ("", " ", "v1/v2", "a" * 121):
        with pytest.raises(IdempotencyKeyInvalid):
            replace(CONTRACT, contract_version=invalid)

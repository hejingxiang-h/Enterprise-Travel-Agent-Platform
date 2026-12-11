"""固定向量与真实 Ed25519 签名覆盖，不作为数据库授权证据。"""

import hashlib
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from fixture_loader import load_fixture
from pydantic import SecretBytes, ValidationError

from app.workers.execution_proof_crypto import (
    AuthorityVersionBinding,
    ExecutionProofPayload,
    ExecutionProofPayloadV2,
    decision_facts_digest,
    sign_proof,
    verify_proof,
)
from app.workers.execution_proof_preflight import verify_proof_objects
from app.workers.idempotency_contracts import RequestFingerprinter
from app.workers.isolated_booking_request import (
    FLIGHT_BOOKING_CONTRACT,
    booking_parameters,
    compile_flight_booking,
    flight_booking_build_digest,
)
from app.workers.trusted_request import ConnectorBinding, RequestIntegrityError, canonical_json

_HEX_FIELDS = {
    "business_fingerprint",
    "provider_request_digest",
    "artifact_envelope_digest",
    "connector_build_digest",
}


@pytest.fixture
def golden_proof():
    vector = load_fixture(
        "travel/execution_proof_v1.json",
        schema="execution_proof_v1.schema.json",
        expected_version=1,
    )
    values = dict(vector["payload"])
    for field, info in ExecutionProofPayload.model_fields.items():
        if field in _HEX_FIELDS:
            values[field] = bytes.fromhex(values[field])
        elif info.annotation is UUID:
            values[field] = UUID(values[field])
        elif info.annotation is datetime:
            values[field] = datetime.fromisoformat(values[field])
    return ExecutionProofPayload.model_validate(values), vector


def test_fixed_public_key_and_signature(golden_proof):
    payload, vector = golden_proof
    key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(vector["public_key"]))
    signature = bytes.fromhex(vector["signature"])
    assert payload.payload_digest().hex() == vector["payload_digest"]
    assert verify_proof(payload, signature, key)
    assert not verify_proof(payload, signature[:-1], key)
    assert not verify_proof(payload, signature, Ed25519PrivateKey.generate().public_key())


@pytest.mark.parametrize("field", list(ExecutionProofPayload.model_fields))
def test_each_bound_field_has_signature_coverage(golden_proof, field):
    payload, _ = golden_proof
    signer = Ed25519PrivateKey.generate()
    signature = sign_proof(payload, signer)
    assert verify_proof(payload, signature, signer.public_key())
    value = getattr(payload, field)
    if isinstance(value, UUID):
        replacement = uuid4()
    elif isinstance(value, bytes):
        replacement = bytes(32)
    elif isinstance(value, str):
        replacement = value + "-other"
    elif isinstance(value, int):
        replacement = value + 1
    elif field == "issued_at":
        replacement = value - timedelta(microseconds=1)
    else:
        replacement = value + timedelta(microseconds=1)
    altered = ExecutionProofPayload.model_validate(payload.model_dump() | {field: replacement})
    assert altered.payload_digest() != payload.payload_digest()
    assert not verify_proof(altered, signature, signer.public_key())


def test_time_zone_normalization_and_window_validation(golden_proof):
    payload, _ = golden_proof
    same_instant = payload.issued_at.astimezone(timezone(timedelta(hours=8)))
    changed = ExecutionProofPayload.model_validate(
        payload.model_dump() | {"issued_at": same_instant}
    )
    assert changed.signing_bytes() == payload.signing_bytes()
    assert payload.issued_at.utcoffset() == UTC.utcoffset(payload.issued_at)
    with pytest.raises(ValidationError, match="time window"):
        ExecutionProofPayload.model_validate(
            payload.model_dump() | {"expires_at": payload.not_before}
        )


class _ProofTestStore:
    def __init__(self):
        self.contents = {}

    def write_version(self, tenant_id, data):
        ref = f"sha256:{hashlib.sha256(data).hexdigest()}"
        self.contents[tenant_id, ref] = data
        return ref

    def read_version(self, tenant_id, ref):
        return self.contents[tenant_id, ref]


def test_v2_domains_facts_and_independent_object_verification(golden_proof):
    previous, _ = golden_proof
    fixture = load_fixture(
        "travel/execution_authority_fixture.json",
        schema="execution_authority_fixture.schema.json",
        expected_version=1,
    )
    store = _ProofTestStore()
    raw = canonical_json(fixture["booking"])
    fingerprinter = RequestFingerprinter(1, {1: SecretBytes(bytes([5]) * 32)})
    fingerprint = fingerprinter.fingerprint(FLIGHT_BOOKING_CONTRACT, booking_parameters(raw))
    connector = ConnectorBinding(
        "mock-flight-booking",
        "1.0.0",
        flight_booking_build_digest(),
        "mock-flight",
        fixture["quote"]["provider_account"],
        "BOOK_FLIGHT",
    )
    compiled = compile_flight_booking(raw, previous.tenant_id, previous.snapshot_id, connector)
    facts = tuple(
        AuthorityVersionBinding(
            kind=kind,
            subject_id=previous.ledger_id if kind != "ROLE" else uuid4(),
            version=1,
            source_id=UUID(int=9000),
            content_digest=hashlib.sha256(kind.encode()).digest(),
        )
        for kind in ("IDENTITY", "BUDGET", "POLICY", "QUOTE", "ROLE", "ROLE")
    )
    bound_digest = decision_facts_digest(facts)
    assert bound_digest == decision_facts_digest(tuple(reversed(facts)))
    payload = ExecutionProofPayloadV2.model_validate(
        previous.model_dump()
        | dict(
            operation_type="BOOK_FLIGHT",
            operation_scope="ISOLATED_TRAVEL",
            approval_id=uuid4(),
            decision_kind="MANUAL",
            task_fence=0,
            business_fingerprint=fingerprint,
            provider_request_digest=compiled.request_digest,
            artifact_envelope_digest=compiled.envelope_digest,
            connector_id=connector.connector_id,
            connector_version=connector.version,
            connector_build_digest=connector.build_digest,
            provider_id=connector.provider,
            provider_account_id=connector.account_ref,
            canonical_version=1,
            fingerprint_version=1,
            fingerprint_key_version=1,
            policy_version=1,
            quote_fact_version=1,
            authority_facts_digest=bound_digest,
            authorized_currency=fixture["booking"]["currency"],
            authorized_amount_minor=fixture["booking"]["amount_minor"],
            authorized_quote_version=fixture["booking"]["quote_version"],
        )
    )
    key = Ed25519PrivateKey.generate()
    signature = sign_proof(payload, key)
    assert verify_proof(payload, signature, key.public_key())
    assert not verify_proof(previous, signature, key.public_key())
    other = payload.model_copy(update={"authority_facts_digest": bytes(32)})
    assert not verify_proof(other, signature, key.public_key())
    inputs = dict(
        snapshot_ref=store.write_version(payload.tenant_id, raw),
        artifact_ref=store.write_version(payload.tenant_id, compiled.wire),
        registry_fingerprint=(fingerprint, 1, 1),
    )
    verify_proof_objects(payload, facts, store, fingerprinter, **inputs)
    with pytest.raises(RequestIntegrityError, match="authority binding"):
        verify_proof_objects(other, facts, store, fingerprinter, **inputs)
    changed = payload.model_copy(update={"authorized_amount_minor": 1})
    with pytest.raises(RequestIntegrityError, match="amount binding"):
        verify_proof_objects(changed, facts, store, fingerprinter, **inputs)

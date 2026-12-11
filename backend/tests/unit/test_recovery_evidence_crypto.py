"""验证实际签名及绑定边界。数据库授权由后续真库测试验证。"""

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fixture_loader import load_fixture
from pydantic import ValidationError

from app.workers.recovery_evidence_crypto import RecoveryEvidenceEnvelope, RecoveryEvidenceFact
from app.workers.recovery_evidence_registration import (
    _SOURCE_DOMAIN,
    TrustedEvidenceSource,
    evidence_observation_id,
)
from app.workers.trusted_request import RequestIntegrityError


@pytest.fixture
def envelope() -> RecoveryEvidenceEnvelope:
    proof = load_fixture(
        "travel/execution_proof_v1.json",
        schema="execution_proof_v1.schema.json",
        expected_version=1,
    )["payload"]
    now = datetime.fromisoformat(proof["issued_at"])
    return RecoveryEvidenceEnvelope(
        fact=RecoveryEvidenceFact(
            tenant_id=UUID(proof["tenant_id"]),
            task_id=UUID(proof["task_id"]),
            ledger_id=UUID(proof["ledger_id"]),
            permit_id=UUID(proof["permit_id"]),
            generation=proof["generation"],
            observation_id=uuid4(),
            provider=proof["provider_id"],
            provider_account_ref=proof["provider_account_id"],
            provider_request_id=proof["permit_id"],
            request_digest=bytes.fromhex(proof["provider_request_digest"]),
            source_ref=proof["artifact_id"],
            source_kind="AUTHENTICATED_PROVIDER_QUERY",
            contract_version=proof["connector_version"],
            observed_at=now,
            outcome="INCONCLUSIVE",
        ),
        verifier_id=UUID(proof["issuer_id"]),
        signing_key_id=proof["signing_key_id"],
        signed_at=now,
    )


@pytest.mark.parametrize(
    "field",
    [
        "tenant_id",
        "task_id",
        "ledger_id",
        "permit_id",
        "observation_id",
        "generation",
        "provider_account_ref",
        "provider_request_id",
        "request_digest",
    ],
)
def test_signature_rejects_changed_binding(envelope: RecoveryEvidenceEnvelope, field: str) -> None:
    key = Ed25519PrivateKey.generate()
    original = getattr(envelope.fact, field)
    if isinstance(original, UUID):
        changed = uuid4()
    elif isinstance(original, int):
        changed = original + 1
    elif isinstance(original, bytes):
        changed = bytes([original[0] ^ 1]) + original[1:]
    else:
        changed = original + "-different"
    fact = envelope.fact.model_copy(update={field: changed})
    signature = envelope.sign(key)
    assert envelope.verify(signature, key.public_key())
    assert not envelope.model_copy(update={"fact": fact}).verify(signature, key.public_key())


def test_canonical_time_is_instant_based(envelope: RecoveryEvidenceEnvelope) -> None:
    zone = timezone(timedelta(hours=8))
    fact = envelope.fact.model_copy(
        update={"observed_at": envelope.fact.observed_at.astimezone(zone)}
    )
    shifted = envelope.model_copy(
        update={"fact": fact, "signed_at": envelope.signed_at.astimezone(zone)}
    )
    assert shifted.signing_bytes() == envelope.signing_bytes()


def test_other_verifier_key_and_invalid_result_are_rejected(
    envelope: RecoveryEvidenceEnvelope,
) -> None:
    key = Ed25519PrivateKey.generate()
    signature = envelope.sign(key)
    assert not envelope.verify(signature, Ed25519PrivateKey.generate().public_key())
    assert not envelope.model_copy(update={"verifier_id": uuid4()}).verify(
        signature, key.public_key()
    )
    with pytest.raises(ValidationError, match="Inconsistent recovery evidence result"):
        RecoveryEvidenceFact.model_validate({**envelope.fact.model_dump(), "outcome": "SUCCEEDED"})
    with pytest.raises(ValidationError, match="Evidence signing precedes observation"):
        RecoveryEvidenceEnvelope.model_validate(
            {
                **envelope.model_dump(),
                "signed_at": envelope.fact.observed_at - timedelta(microseconds=1),
            }
        )


def test_source_verifies_object_content_signature_and_account(
    envelope: RecoveryEvidenceEnvelope, tmp_path
) -> None:
    import hashlib

    fact = envelope.fact
    fact = fact.model_copy(
        update={
            "observation_id": evidence_observation_id(
                fact.tenant_id, fact.provider, fact.provider_account_ref, fact.source_ref
            )
        }
    )
    raw = fact.model_dump_json().encode()
    digest = hashlib.sha256(raw).hexdigest()
    path = tmp_path / digest
    path.write_bytes(raw)

    class TestArchive:
        def read_version(self, tenant_id: UUID, ref: str) -> bytes:
            assert tenant_id == fact.tenant_id
            return (tmp_path / ref.removeprefix("sha256:")).read_bytes()

    source_key = Ed25519PrivateKey.generate()
    source = TrustedEvidenceSource(
        fact.provider, fact.provider_account_ref, source_key.public_key()
    )
    ref = f"sha256:{digest}"
    signature = source_key.sign(_SOURCE_DOMAIN + raw)
    archive = TestArchive()
    assert source.verify(archive, fact.tenant_id, ref, signature) == fact
    with pytest.raises(RequestIntegrityError, match="source signature"):
        source.verify(archive, fact.tenant_id, ref, bytes(64))
    other = TrustedEvidenceSource(fact.provider, "other-account", source_key.public_key())
    with pytest.raises(RequestIntegrityError, match="source identity"):
        other.verify(archive, fact.tenant_id, ref, signature)
    path.write_bytes(raw + b" ")
    with pytest.raises(RequestIntegrityError, match="Object version was replaced"):
        source.verify(archive, fact.tenant_id, ref, signature)

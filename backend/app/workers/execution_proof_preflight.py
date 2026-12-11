"""签发前在数据库行锁外复核授权对象，不开放发送。"""

import hmac

from app.workers.execution_proof_crypto import (
    AuthorityVersionBinding,
    ExecutionProofPayloadV2,
    decision_facts_digest,
)
from app.workers.idempotency_contracts import RequestFingerprinter
from app.workers.isolated_booking_request import (
    FLIGHT_BOOKING_CONTRACT,
    booking_parameters,
    compile_flight_booking,
    verify_booking_original,
)
from app.workers.trusted_request import (
    ConnectorBinding,
    ImmutableObjectStore,
    RequestIntegrityError,
    read_verified,
)


def verify_proof_objects(
    payload: ExecutionProofPayloadV2,
    facts: tuple[AuthorityVersionBinding, ...],
    store: ImmutableObjectStore,
    fingerprinter: RequestFingerprinter,
    *,
    snapshot_ref: str,
    artifact_ref: str,
    registry_fingerprint: tuple[bytes, int, int],
) -> None:
    """独立重读对象和复算 HMAC、请求信封及授权范围。"""
    facts_by_kind = {fact.kind: fact for fact in facts if fact.kind != "ROLE"}
    if (
        not hmac.compare_digest(payload.authority_facts_digest, decision_facts_digest(facts))
        or facts_by_kind["QUOTE"].version != payload.quote_fact_version
        or facts_by_kind["POLICY"].version != payload.policy_version
        or any(fact.subject_id != payload.ledger_id for fact in facts_by_kind.values())
        or sum(fact.kind == "ROLE" for fact in facts) != (2 if payload.approval_id else 1)
        or payload.operation_type != FLIGHT_BOOKING_CONTRACT.operation_type
        or payload.operation_scope != FLIGHT_BOOKING_CONTRACT.operation_scope
        or payload.canonical_version != 1
    ):
        raise RequestIntegrityError("Proof authority binding mismatch")
    raw = read_verified(store, payload.tenant_id, snapshot_ref)
    wire = read_verified(store, payload.tenant_id, artifact_ref)
    verify_booking_original(
        raw,
        FLIGHT_BOOKING_CONTRACT,
        fingerprinter,
        (
            payload.business_fingerprint,
            payload.fingerprint_version,
            payload.fingerprint_key_version,
        ),
        registry_fingerprint,
    )
    params = booking_parameters(raw)
    compiled = compile_flight_booking(
        raw,
        payload.tenant_id,
        payload.snapshot_id,
        ConnectorBinding(
            payload.connector_id,
            payload.connector_version,
            payload.connector_build_digest,
            payload.provider_id,
            payload.provider_account_id,
            payload.operation_type,
        ),
    )
    if (
        (params["amount_minor"], params["currency"], params["quote_version"])
        != (
            payload.authorized_amount_minor,
            payload.authorized_currency,
            payload.authorized_quote_version,
        )
        or not hmac.compare_digest(compiled.wire, wire)
        or not hmac.compare_digest(compiled.request_digest, payload.provider_request_digest)
        or not hmac.compare_digest(compiled.envelope_digest, payload.artifact_envelope_digest)
    ):
        raise RequestIntegrityError("Proof object or amount binding mismatch")

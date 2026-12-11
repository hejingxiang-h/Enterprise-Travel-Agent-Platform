"""真实 loopback 协议验证 Mock 供应商幂等与响应身份。"""

import secrets
from threading import Thread
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fixture_loader import load_fixture
from mock_flight_http_service import MockFlightServer

from app.workers.isolated_booking_http import send_mock_booking
from app.workers.isolated_booking_request import compile_flight_booking, flight_booking_build_digest
from app.workers.trusted_request import ConnectorBinding, canonical_json


def test_same_provider_operation_deduplicates_and_conflicting_bytes_freeze() -> None:
    fixture = load_fixture(
        "travel/execution_authority_fixture.json",
        schema="execution_authority_fixture.schema.json",
        expected_version=1,
    )
    account = fixture["quote"]["provider_account"]
    binding = ConnectorBinding(
        "mock-flight-booking",
        "1.0.0",
        flight_booking_build_digest(),
        "mock-flight",
        account,
        "BOOK_FLIGHT",
    )
    tenant, snapshot, operation = uuid4(), uuid4(), uuid4()
    raw = fixture["booking"]
    original = compile_flight_booking(canonical_json(raw), tenant, snapshot, binding)
    changed = compile_flight_booking(
        canonical_json(raw | {"amount_minor": raw["amount_minor"] + 1}),
        tenant,
        snapshot,
        binding,
    )
    secret = secrets.token_bytes(32)
    with MockFlightServer(secret, account) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            config = dict(
                port=server.server_port, secret=secret, account=account, operation=operation
            )
            key = server.signing_key.public_key()
            first = send_mock_booking(
                **config,
                receipt_key=key,
                wire=original.wire,
                expected_digest=original.request_digest,
            )
            same = send_mock_booking(
                **config,
                receipt_key=key,
                wire=original.wire,
                expected_digest=original.request_digest,
            )
            conflict = send_mock_booking(
                **config,
                receipt_key=key,
                wire=changed.wire,
                expected_digest=changed.request_digest,
            )
            wrong_key = send_mock_booking(
                **config,
                receipt_key=Ed25519PrivateKey.generate().public_key(),
                wire=original.wire,
                expected_digest=original.request_digest,
            )
            assert first.outcome == "SUCCEEDED"
            assert first.reference is not None and first == same
            assert conflict.outcome == wrong_key.outcome == "UNKNOWN"
            assert server.requests == 4 and len(server.orders) == 1
        finally:
            server.shutdown()
            thread.join(timeout=2)

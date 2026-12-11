"""隔离 Mock HTTP 调用，固定目的地且禁止转发和重试。"""

import hashlib
import hmac
import json
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
from typing import Literal
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.workers.trusted_request import RequestIntegrityError

Outcome = Literal["SUCCEEDED", "FAILED_CONFIRMED", "UNKNOWN"]


@dataclass(frozen=True, slots=True)
class BookingObservation:
    """已验证的 Mock 响应或未知送达结果。"""

    outcome: Outcome
    reference: str | None = None


def send_mock_booking(
    *,
    port: int,
    secret: bytes,
    receipt_key: Ed25519PublicKey,
    account: str,
    operation: UUID,
    wire: bytes,
    expected_digest: bytes,
    timeout: float = 2.0,
) -> BookingObservation:
    """一次性资格已提交后，向固定 loopback Mock Provider 发送已核验字节。"""
    if not hmac.compare_digest(hashlib.sha256(wire).digest(), expected_digest):
        raise RequestIntegrityError("Booking request digest mismatch")
    doc = json.loads(wire)
    if (
        not isinstance(doc, list)
        or len(doc) != 8
        or doc[:7]
        != [
            "travel-provider-request-v1",
            "mock-flight",
            account,
            "POST",
            "/isolated/flight/bookings",
            [],
            [["content-type", "application/json"]],
        ]
        or not isinstance(doc[7], str)
    ):
        raise RequestIntegrityError("Booking destination binding mismatch")
    connection = HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        connection.request(
            "POST",
            "/isolated/flight/bookings",
            doc[7].encode(),
            {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {secret.hex()}",
                "Idempotency-Key": str(operation),
                "X-Mock-Account": account,
            },
        )
        response = connection.getresponse()
        data = response.read(4097)
        tag = response.getheader("X-Mock-Receipt") or ""
        if len(data) > 4096:
            return BookingObservation("UNKNOWN")
        receipt_key.verify(bytes.fromhex(tag), str(operation).encode() + b"\n" + data)
        value = json.loads(data)
        if response.status == 201 and value.get("outcome") == "SUCCEEDED":
            return BookingObservation("SUCCEEDED", str(UUID(value["reference"])))
        if response.status == 422 and value == {"outcome": "FAILED_CONFIRMED"}:
            return BookingObservation("FAILED_CONFIRMED")
    except (
        OSError,
        HTTPException,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        InvalidSignature,
    ):
        return BookingObservation("UNKNOWN")
    finally:
        connection.close()
    return BookingObservation("UNKNOWN")

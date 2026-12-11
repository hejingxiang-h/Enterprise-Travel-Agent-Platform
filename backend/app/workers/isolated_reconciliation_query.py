"""隔离供方只读查单。无法验证的响应保持不明确。"""

import hmac
import json
from http.client import HTTPConnection, HTTPException
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.workers.isolated_booking_http import BookingObservation


def query_signing_bytes(account: str, operation: UUID, response: bytes) -> bytes:
    """签名覆盖查询类型、账号、稳定业务操作及响应正文。"""
    return (
        b"enterprise-travel/isolated-order-query/v1\0"
        + json.dumps([account, str(operation)], ensure_ascii=True, separators=(",", ":")).encode()
        + b"\0"
        + response
    )


def query_isolated_booking(
    *,
    port: int,
    query_secret: bytes,
    query_key: Ed25519PublicKey,
    account: str,
    operation: UUID,
    body_digest: bytes,
    timeout: float = 2.0,
) -> BookingObservation:
    """只向固定 loopback GET 路由查单，并校验落单正文摘要。"""
    connection = HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        connection.request(
            "GET",
            f"/isolated/flight/queries/{operation}",
            headers={
                "Authorization": f"Bearer {query_secret.hex()}",
                "X-Mock-Account": account,
            },
        )
        response = connection.getresponse()
        raw = response.read(4097)
        if response.status != 200 or len(raw) > 4096:
            return BookingObservation("UNKNOWN")
        signature = bytes.fromhex(response.getheader("X-Mock-Query-Signature") or "")
        query_key.verify(signature, query_signing_bytes(account, operation, raw))
        body = json.loads(raw)
        if (
            isinstance(body, dict)
            and set(body) == {"outcome", "body_digest", "reference"}
            and body["outcome"] == "SUCCEEDED"
            and hmac.compare_digest(bytes.fromhex(body["body_digest"]), body_digest)
        ):
            return BookingObservation("SUCCEEDED", str(UUID(body["reference"])))
        if (
            isinstance(body, dict)
            and set(body) == {"outcome", "body_digest"}
            and body["outcome"] == "SEALED_REJECTION"
            and hmac.compare_digest(bytes.fromhex(body["body_digest"]), body_digest)
        ):
            return BookingObservation("FAILED_CONFIRMED")
    except (OSError, HTTPException, InvalidSignature, ValueError, TypeError, AttributeError):
        pass
    finally:
        connection.close()
    # 空查单、超时、认证与签名失败均不证明请求未曾执行。
    return BookingObservation("UNKNOWN")

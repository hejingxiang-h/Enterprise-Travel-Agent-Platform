"""隔离机票预订的独立参数契约与确定性请求编译。"""

import hashlib
import hmac
import json
from pathlib import Path
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.workers.idempotency_contracts import OperationContract, RequestFingerprinter
from app.workers.trusted_request import (
    CompiledRequest,
    ConnectorBinding,
    RequestIntegrityError,
    canonical_json,
)

_Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")]


class FlightBookingInput(BaseModel):
    """固定业务参数，金额以整数最小单位表示。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    amount_minor: Annotated[int, Field(ge=1, le=10**12)]
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    offer_id: _Identifier
    quote_version: Annotated[int, Field(ge=1, le=2**63 - 1)]
    operation_key: _Identifier


FLIGHT_BOOKING_CONTRACT = OperationContract(
    "BOOK_FLIGHT",
    "ISOLATED_TRAVEL",
    frozenset(FlightBookingInput.model_fields),
    contract_version="flight-booking-v1",
)


def _no_duplicate_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise RequestIntegrityError("Duplicate booking field")
    return result


def booking_parameters(raw: bytes) -> dict[str, object]:
    """拒绝额外、重复、缺失或类型不符的业务参数。"""
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicate_fields)
        return FlightBookingInput.model_validate(value).model_dump()
    except (UnicodeError, ValidationError, json.JSONDecodeError) as exc:
        raise RequestIntegrityError("Invalid booking input") from exc


def flight_booking_build_digest() -> bytes:
    """由实际装载的预订连接器字节获得版本摘要。"""
    return hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).digest()


def verify_booking_original(
    raw: bytes,
    contract: OperationContract,
    fingerprinter: RequestFingerprinter,
    intent: tuple[bytes, int, int],
    registry: tuple[bytes, int, int],
) -> bytes:
    """使用指定的预订契约和两条持久历史记录复算指纹。"""
    if contract != FLIGHT_BOOKING_CONTRACT:
        raise RequestIntegrityError("Unsupported booking parameter contract")
    parameters = booking_parameters(raw)
    for expected, algorithm, key in (intent, registry):
        actual = fingerprinter.fingerprint(
            contract, parameters, algorithm_version=algorithm, key_version=key
        )
        if not hmac.compare_digest(expected, actual):
            raise RequestIntegrityError("Booking fingerprint mismatch")
    return intent[0]


def compile_flight_booking(
    raw: bytes, tenant: UUID, snapshot: UUID, binding: ConnectorBinding
) -> CompiledRequest:
    """构建隔离预订请求字节，目标地址和凭据在发送边界处理。"""
    expected = ("mock-flight-booking", "1.0.0", "mock-flight", "BOOK_FLIGHT")
    if (
        binding.connector_id,
        binding.version,
        binding.provider,
        binding.operation_type,
    ) != expected or not hmac.compare_digest(binding.build_digest, flight_booking_build_digest()):
        raise RequestIntegrityError("Unsupported booking connector binding")
    body = canonical_json(booking_parameters(raw)).decode("utf-8")
    wire = canonical_json(
        [
            "travel-provider-request-v1",
            binding.provider,
            binding.account_ref,
            "POST",
            "/isolated/flight/bookings",
            [],
            [["content-type", "application/json"]],
            body,
        ]
    )
    request_digest = hashlib.sha256(wire).digest()
    envelope = canonical_json(
        [
            "travel-artifact-envelope-v1",
            str(tenant),
            str(snapshot),
            hashlib.sha256(raw).hexdigest(),
            binding.connector_id,
            binding.version,
            binding.build_digest.hex(),
            binding.provider,
            binding.account_ref,
            binding.operation_type,
            request_digest.hex(),
        ]
    )
    return CompiledRequest(wire, request_digest, hashlib.sha256(envelope).digest())

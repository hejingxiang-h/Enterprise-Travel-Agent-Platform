"""固定版本的隔离供方请求与原始业务快照校验。"""

import hashlib
import hmac
import json
import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Protocol
from uuid import UUID

from app.workers.idempotency_contracts import OperationContract, RequestFingerprinter

_REF = re.compile(r"sha256:[0-9a-f]{64}")
_CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}")


class RequestIntegrityError(ValueError):
    """输入不能与已登记的可信版本绑定。"""


class ImmutableObjectStore(Protocol):
    """生产适配器须按租户鉴权、加密并拒绝覆盖；访问发生于事务外。"""

    def read_version(self, tenant_id: UUID, ref: str) -> bytes:
        """取指定对象版本；缺失必须失败。"""

    def write_version(self, tenant_id: UUID, data: bytes) -> str:
        """登记不可变版本并返回摘要定位符。"""


def canonical_json(value: object) -> bytes:
    """严格 UTF-8、排序对象键、无空白；业务值由各版本提前约束。"""
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def read_verified(store: ImmutableObjectStore, tenant_id: UUID, ref: str) -> bytes:
    """仅解析内容地址，拒绝任意 URL 和可变别名。"""
    if not _REF.fullmatch(ref):
        raise RequestIntegrityError("Unversioned object reference")
    try:
        content = store.read_version(tenant_id, ref)
    except (LookupError, FileNotFoundError) as exc:
        raise RequestIntegrityError("Original object missing") from exc
    if not hmac.compare_digest(hashlib.sha256(content).hexdigest(), ref[7:]):
        raise RequestIntegrityError("Object version was replaced")
    return content


def _strict_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj: dict[str, object] = {}
    for key, value in pairs:
        if key in obj:
            raise RequestIntegrityError("Duplicate object key")
        obj[key] = value
    return obj


def business_parameters(raw: bytes) -> dict[str, object]:
    """隔离样例只允许金额、币种及业务幂等键；原值用于现有指纹算法。"""
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_strict_object)
        if not isinstance(obj, dict) or set(obj) != {"amount", "currency", "operation_key"}:
            raise RequestIntegrityError("Unexpected business fields")
        amount, currency, key = (obj[field] for field in ("amount", "currency", "operation_key"))
        if (
            not isinstance(amount, str)
            or not re.fullmatch(r"(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,2})?", amount)
            or currency != "CNY"
            or not isinstance(key, str)
            or not _CODE.fullmatch(key)
            or unicodedata.normalize("NFC", key) != key
        ):
            raise RequestIntegrityError("Invalid mock-travel request")
        return {"amount": Decimal(amount), "currency": currency, "operation_key": key}
    except (UnicodeError, ValueError, InvalidOperation) as exc:
        raise RequestIntegrityError("Invalid business snapshot") from exc


def verify_original(
    raw: bytes,
    contract: OperationContract,
    fingerprinter: RequestFingerprinter,
    intent: tuple[bytes, int, int],
    registry: tuple[bytes, int, int],
) -> bytes:
    """由原始对象重算每一条持久指纹，历史版本不能被当前 Key 替换。"""
    params = business_parameters(raw)
    for expected, algorithm, key in (intent, registry):
        computed = fingerprinter.fingerprint(
            contract, params, algorithm_version=algorithm, key_version=key
        )
        if not hmac.compare_digest(computed, expected):
            raise RequestIntegrityError("Original fingerprint mismatch")
    return intent[0]


@dataclass(frozen=True, slots=True)
class ConnectorBinding:
    """由可信目录解析的固定版本配置。"""

    connector_id: str
    version: str
    build_digest: bytes
    provider: str
    account_ref: str
    operation_type: str


@dataclass(frozen=True, slots=True)
class CompiledRequest:
    """固定业务字节和互不混用的两类摘要。"""

    wire: bytes
    request_digest: bytes
    envelope_digest: bytes


def mock_travel_build_digest() -> bytes:
    """解析隔离连接器实际装载的模块字节，统一工作区换行。"""
    return hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).digest()


def compile_mock_travel(
    raw: bytes, tenant_id: UUID, snapshot_id: UUID, binding: ConnectorBinding
) -> CompiledRequest:
    """离线编译唯一已定义样例，不解析 URL、不读取时钟或凭据。"""
    if (
        binding.connector_id != "mock-travel"
        or binding.version != "1.0.0"
        or binding.provider != "mock-travel"
        or not _CODE.fullmatch(binding.account_ref)
        or not _CODE.fullmatch(binding.operation_type)
        or not hmac.compare_digest(binding.build_digest, mock_travel_build_digest())
    ):
        raise RequestIntegrityError("Unsupported connector binding")
    params = business_parameters(raw)
    amount = params["amount"]
    assert isinstance(amount, Decimal)
    body = canonical_json(
        {
            "amount": format(amount, ".2f"),
            "currency": params["currency"],
            "operation_key": params["operation_key"],
        }
    ).decode("utf-8")
    request = canonical_json(
        [
            "travel-provider-request-v1",
            binding.provider,
            binding.account_ref,
            "POST",
            "/mock/travel/quote",
            [],
            [["content-type", "application/json"]],
            body,
        ]
    )
    request_digest = hashlib.sha256(request).digest()
    envelope = canonical_json(
        [
            "travel-artifact-envelope-v1",
            str(tenant_id),
            str(snapshot_id),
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
    return CompiledRequest(request, request_digest, hashlib.sha256(envelope).digest())

"""幂等登记合约。先规范化请求，再使用受控的版本化 HMAC 密钥。"""

import hashlib
import hmac
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from pydantic import SecretBytes


class IdempotencyError(Exception):
    """固定错误码，不携带请求、Key 或底层连接信息。"""

    code = "IDEMPOTENCY_ERROR"


class IdempotencyKeyInvalid(IdempotencyError):
    """操作身份、参数或版本无效。"""

    code = "IDEMPOTENCY_KEY_INVALID"


class IdempotencyFingerprintMismatch(IdempotencyError):
    """缺少校验原指纹所需的算法或历史密钥。"""

    code = "IDEMPOTENCY_FINGERPRINT_UNVERIFIABLE"


class IdempotencyConflict(IdempotencyError):
    """同一 Key 被用于不同请求。"""

    code = "IDEMPOTENCY_CONFLICT"


class IdempotencyTenantMismatch(IdempotencyError):
    """操作归属与经认证的租户不同。"""

    code = "IDEMPOTENCY_TENANT_MISMATCH"


class IdempotencyKeyExpired(IdempotencyError):
    """已过期的历史键仍占用唯一范围。"""

    code = "IDEMPOTENCY_KEY_EXPIRED"


class IdempotencyKeyRetired(IdempotencyError):
    """已退休的历史键仍占用唯一范围。"""

    code = "IDEMPOTENCY_KEY_RETIRED"


class IdempotencyRegistryUnavailable(IdempotencyError):
    """注册中心暂不可用。"""

    code = "IDEMPOTENCY_REGISTRY_UNAVAILABLE"


class IdempotencyPermissionDenied(IdempotencyError):
    """数据库拒绝操作权限。"""

    code = "IDEMPOTENCY_PERMISSION_DENIED"


class IdempotencyTransactionConflict(IdempotencyError):
    """事务未提交，可按调用方策略重新尝试。"""

    code = "IDEMPOTENCY_TRANSACTION_CONFLICT"


class IdempotencyRegistryFailure(IdempotencyError):
    """未分类数据库或操作归属约束错误。"""

    code = "IDEMPOTENCY_REGISTRY_FAILURE"


_LABEL = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
_CONTRACT_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}")
_ALGORITHM = 1


def _uuid(value: UUID) -> bool:
    return isinstance(value, UUID) and value.int != 0


@dataclass(frozen=True, slots=True)
class OperationContract:
    """可信 Runtime 定义的字段白名单，业务字段须完整枚举。"""

    operation_type: str
    operation_scope: str
    required_fields: frozenset[str]
    optional_fields: frozenset[str] = frozenset()
    # v1 保留既有调用兼容性。可信 Runtime 应按历史授权显式解析版本。
    contract_version: str = field(default="v1", kw_only=True)

    def __post_init__(self) -> None:
        if (
            not _LABEL.fullmatch(self.operation_type)
            or not _LABEL.fullmatch(self.operation_scope)
            or not isinstance(self.contract_version, str)
            or not _CONTRACT_VERSION.fullmatch(self.contract_version)
            or self.required_fields & self.optional_fields
            or "trace_id" in self.required_fields | self.optional_fields
        ):
            raise IdempotencyKeyInvalid


@dataclass(frozen=True, slots=True)
class OperationIdentity:
    """任务、消息和操作 ID 承担不同职责，稳定 Key 只依赖操作身份。"""

    tenant_id: UUID
    operation_id: UUID
    owner_task_id: UUID
    owner_event_id: UUID | None = None
    key_version: int = 1

    def __post_init__(self) -> None:
        if (
            not all(map(_uuid, (self.tenant_id, self.operation_id, self.owner_task_id)))
            or (self.owner_event_id is not None and not _uuid(self.owner_event_id))
            or self.key_version != 1
        ):
            raise IdempotencyKeyInvalid


class IdempotencyKeyProvider:
    """按受信操作描述重建 Key，返回用于数据库查找的摘要。"""

    @staticmethod
    def digest(identity: OperationIdentity, contract: OperationContract) -> bytes:
        """固定版本及业务命名空间，重投不会受消息 ID 变化影响。"""
        parts = (
            "travel-operation",
            str(identity.key_version),
            str(identity.tenant_id),
            contract.operation_type,
            contract.operation_scope,
            str(identity.operation_id),
        )
        key = hashlib.sha256(":".join(parts).encode()).hexdigest()
        return hashlib.sha256(f"v{identity.key_version}:{key}".encode()).digest()


def _canonical(value: object, depth: int = 0) -> object:
    # 标签避免 ISO 字符串冒充时间、JSON 对象冒充数字等类型碰撞。
    if depth > 32:
        raise IdempotencyKeyInvalid
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, (int, Decimal)):
        number = Decimal(value)
        if not number.is_finite():
            raise IdempotencyKeyInvalid
        if number.is_zero():
            return ["number", 0, "0", 0]
        sign, digits, exponent = number.as_tuple()
        coefficient = "".join(map(str, digits))
        canonical = coefficient.rstrip("0")
        return ["number", sign, canonical, exponent + len(coefficient) - len(canonical)]
    if isinstance(value, datetime):
        if value.utcoffset() is None:
            raise IdempotencyKeyInvalid
        return ["time", value.astimezone(UTC).isoformat(timespec="microseconds")]
    if isinstance(value, Mapping) and all(isinstance(key, str) for key in value):
        return ["object", [[k, _canonical(v, depth + 1)] for k, v in sorted(value.items())]]
    if isinstance(value, (list, tuple)):
        return ["array", [_canonical(item, depth + 1) for item in value]]
    # 契约解析器须将金额转换为 Decimal，避免二进制浮点舍入歧义。
    raise IdempotencyKeyInvalid


class RequestFingerprinter:
    """密钥由可信配置装配，旧版本在允许重试的窗口中继续可用。"""

    algorithm_version = _ALGORITHM

    def __init__(self, active_key_version: int, keys: Mapping[int, SecretBytes]) -> None:
        if (
            active_key_version not in keys
            or any(not 0 < version < 32768 for version in keys)
            or any(len(secret.get_secret_value()) < 32 for secret in keys.values())
        ):
            raise IdempotencyKeyInvalid
        self.active_key_version = active_key_version
        self._keys = dict(keys)

    def fingerprint(
        self,
        contract: OperationContract,
        params: Mapping[str, object],
        *,
        algorithm_version: int = _ALGORITHM,
        key_version: int | None = None,
    ) -> bytes:
        """复算历史指纹时采用记录保存的算法和密钥版本。"""
        version = self.active_key_version if key_version is None else key_version
        if algorithm_version != _ALGORITHM or version not in self._keys:
            raise IdempotencyFingerprintMismatch
        business = {name: value for name, value in params.items() if name != "trace_id"}
        if not contract.required_fields <= business.keys() or (
            business.keys() - contract.required_fields - contract.optional_fields
        ):
            raise IdempotencyKeyInvalid
        try:
            message = json.dumps(
                [
                    "travel-fingerprint-v1",
                    contract.operation_type,
                    contract.operation_scope,
                    _canonical(business),
                ],
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode()
        except (UnicodeError, ValueError, OverflowError):
            raise IdempotencyKeyInvalid from None
        return hmac.digest(self._keys[version].get_secret_value(), message, "sha256")

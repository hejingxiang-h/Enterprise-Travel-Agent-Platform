"""核对隔离 Broker 的受信端点和 Redis 实例。"""

import re
from hmac import compare_digest
from ipaddress import IPv4Address, ip_address, ip_network
from urllib.parse import urlsplit

from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry

from app.workers.entry_errors import WorkerRuntimeNotReady

_PRIVATE_V4 = tuple(ip_network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def verify_isolated_broker(url: str, endpoints: tuple[str, ...], expected_run_id: str) -> bool:
    """先约束目标地址，再查询受信发布方配置的实例 ID。返回是否使用 TLS。"""
    if not endpoints or not re.fullmatch(r"[0-9a-f]{40}", expected_run_id):
        raise WorkerRuntimeNotReady
    try:
        if any(c.isspace() or ord(c) < 32 for c in url):
            raise ValueError
        target = urlsplit(url)
        if (
            target.scheme not in {"redis", "rediss"}
            or not target.hostname
            or "%" in target.hostname
            or not target.password
            or target.query
            or target.fragment
            or not re.fullmatch(r"(?:/[0-9]+)?", target.path)
        ):
            raise ValueError
        address = ip_address(target.hostname)
        port = target.port
        if not port or not (
            address.is_loopback
            or isinstance(address, IPv4Address)
            and any(address in network for network in _PRIVATE_V4)
        ):
            raise ValueError
        canonical_host = str(address) if address.version == 4 else f"[{address}]"
        if f"{canonical_host}:{port}" not in endpoints:
            raise ValueError
        tls = target.scheme == "rediss"
        tls_options = {"ssl_cert_reqs": "required", "ssl_check_hostname": True} if tls else {}
        with Redis.from_url(
            url,
            socket_connect_timeout=2,
            socket_timeout=2,
            retry=Retry(NoBackoff(), 0),
            **tls_options,
        ) as broker:
            actual = broker.info("server").get("run_id")
        if not isinstance(actual, str) or not compare_digest(actual, expected_run_id):
            raise ValueError
    except (OSError, RedisError, ValueError, TypeError):
        # 不回传 Redis 客户端错误，避免 DSN、凭据及实例标识泄漏。
        raise WorkerRuntimeNotReady from None
    return tls

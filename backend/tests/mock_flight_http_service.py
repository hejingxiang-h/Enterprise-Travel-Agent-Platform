"""一次性集成环境中的独立 loopback HTTP 服务。"""

import hashlib
import hmac
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import UUID, uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


class MockFlightServer(ThreadingHTTPServer):
    """以账号和稳定操作 ID 分离请求次数与模拟副作用次数。"""

    daemon_threads = True

    def __init__(self, secret: bytes, account: str, *, mode: str = "success") -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.secret = secret
        self.signing_key = Ed25519PrivateKey.generate()
        self.account = account
        self.mode = mode
        self.requests = 0
        self.orders: dict[tuple[str, UUID], tuple[bytes, str]] = {}
        self.guard = threading.Lock()


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def do_POST(self):  # noqa: N802
        server = self.server
        if (
            self.path != "/isolated/flight/bookings"
            or not hmac.compare_digest(
                self.headers.get("Authorization", ""), f"Bearer {server.secret.hex()}"
            )
            or self.headers.get("X-Mock-Account") != server.account
        ):
            self.send_error(403)
            return
        try:
            operation = UUID(self.headers["Idempotency-Key"])
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 4096:
                raise ValueError
            payload = self.rfile.read(size)
        except (ValueError, TypeError, KeyError):
            self.send_error(400)
            return
        digest = hashlib.sha256(payload).digest()
        with server.guard:
            server.requests += 1
            key = server.account, operation
            previous = server.orders.get(key)
            if previous is not None and previous[0] != digest:
                status, value = 409, {"outcome": "CONFLICT"}
            elif server.mode == "rejected":
                status, value = 422, {"outcome": "FAILED_CONFIRMED"}
            else:
                _, reference = server.orders.setdefault(key, (digest, str(uuid4())))
                status, value = 201, {"outcome": "SUCCEEDED", "reference": reference}
        if server.mode == "lost" and status == 201:
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        if server.mode == "timeout":
            time.sleep(0.3)
        data = json.dumps(value, separators=(",", ":")).encode()
        tag = server.signing_key.sign(str(operation).encode() + b"\n" + data).hex()
        try:
            self.send_response(status)
            self.send_header("X-Mock-Receipt", tag)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except OSError:
            pass

"""一次性集成环境中的独立 loopback HTTP 服务。"""

import hashlib
import hmac
import json
import os
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import UUID, uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.workers.isolated_reconciliation_query import query_signing_bytes


class MockFlightServer(ThreadingHTTPServer):
    """以账号和稳定操作 ID 分离请求次数与模拟副作用次数。"""

    daemon_threads = True

    def __init__(
        self, secret: bytes, account: str, *, mode: str = "success", journal: Path | None = None
    ) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.secret = secret
        self.signing_key = Ed25519PrivateKey.generate()
        self.query_secret = secrets.token_bytes(32)
        self.query_key = Ed25519PrivateKey.generate()
        self.account = account
        self.mode = mode
        self.requests = 0
        self.query_requests = 0
        self.orders: dict[tuple[str, UUID], tuple[bytes, str]] = {}
        self.rejections: dict[tuple[str, UUID], bytes] = {}
        self.guard = threading.Lock()
        self.journal = journal
        if journal is not None and journal.exists():
            content = json.loads(journal.read_text(encoding="utf-8"))
            if content["account"] != account:
                raise ValueError("Mock journal account mismatch")
            self.orders.update(
                ((account, UUID(operation)), (bytes.fromhex(digest), reference))
                for operation, digest, reference in content["orders"]
            )
            self.rejections.update(
                ((account, UUID(operation)), bytes.fromhex(digest))
                for operation, digest in content["rejections"]
            )

    def persist(self) -> None:
        """先提交隔离供应商账本，再允许返回有权威性的查询结果。"""
        if self.journal is None:
            return
        data = {
            "account": self.account,
            "orders": [
                (str(operation), digest.hex(), reference)
                for (_, operation), (digest, reference) in self.orders.items()
            ],
            "rejections": [
                (str(operation), digest.hex()) for (_, operation), digest in self.rejections.items()
            ],
        }
        temporary = self.journal.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(data, stream)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(self.journal)


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def do_GET(self):  # noqa: N802
        server = self.server
        path = "/isolated/flight/queries/"
        if (
            not self.path.startswith(path)
            or not hmac.compare_digest(
                self.headers.get("Authorization", ""), f"Bearer {server.query_secret.hex()}"
            )
            or self.headers.get("X-Mock-Account") != server.account
        ):
            self.send_error(403)
            return
        try:
            operation = UUID(self.path.removeprefix(path))
        except ValueError:
            self.send_error(400)
            return
        with server.guard:
            server.query_requests += 1
            key = server.account, operation
            result = server.orders.get(key)
            rejected_digest = server.rejections.get(key) if server.journal is not None else None
        if result is None and rejected_digest is None:
            self.send_error(404)
            return
        if result is not None:
            digest, reference = result
            value = {"outcome": "SUCCEEDED", "body_digest": digest.hex(), "reference": reference}
        else:
            value = {"outcome": "SEALED_REJECTION", "body_digest": rejected_digest.hex()}
        body = json.dumps(value, separators=(",", ":")).encode()
        signature = server.query_key.sign(query_signing_bytes(server.account, operation, body))
        self.send_response(200)
        self.send_header("X-Mock-Query-Signature", signature.hex())
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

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
            rejected = server.rejections.get(key)
            if (previous is not None and previous[0] != digest) or (
                rejected is not None and rejected != digest
            ):
                status, value = 409, {"outcome": "CONFLICT"}
            elif rejected is not None or (
                previous is None and server.mode in {"rejected", "rejected-lost"}
            ):
                server.rejections.setdefault(key, digest)
                status, value = 422, {"outcome": "FAILED_CONFIRMED"}
            else:
                _, reference = server.orders.setdefault(key, (digest, str(uuid4())))
                status, value = 201, {"outcome": "SUCCEEDED", "reference": reference}
            if previous is None and rejected is None:
                try:
                    server.persist()
                except OSError:
                    server.orders.pop(key, None)
                    server.rejections.pop(key, None)
                    self.send_error(503)
                    return
        if (server.mode, status) in {("lost", 201), ("rejected-lost", 422)}:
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

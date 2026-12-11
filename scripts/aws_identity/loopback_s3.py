"""Loopback fixture for the three signed S3 requests made by the example."""

import hmac
import re
import secrets
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

APP_ID = "aws-identity-example"
SOURCE = b"invoice,total\n1,42\n"
NAMESPACE = sha256(APP_ID.encode()).hexdigest()
MEDIA_BUCKET = "media-example"
BILLING_BUCKET = "billing-example"
MEDIA_OBJECT = f"/{MEDIA_BUCKET}/toolframe/{NAMESPACE}/billing-export/source.csv"
REPORT = f"source_bytes\n{len(SOURCE)}\n".encode()


@dataclass(frozen=True, repr=False)
class Identity:
    key: str
    secret: str
    token: str | None

    @classmethod
    def generate(cls, *, temporary=False):
        return cls(
            "TEST" + secrets.token_hex(8).upper(),
            secrets.token_hex(20),
            secrets.token_urlsafe(32) if temporary else None,
        )

    def variables(self):
        result = {"AWS_ACCESS_KEY_ID": self.key, "AWS_SECRET_ACCESS_KEY": self.secret}
        if self.token:
            result["AWS_SESSION_TOKEN"] = self.token
        return result


def verify_signature(request, body, expected):
    """Check path-style SigV4 for the fixture's literal paths and signed payloads."""
    headers = request.headers
    auth = re.fullmatch(
        r"AWS4-HMAC-SHA256 Credential=([^, ]+), SignedHeaders=([a-z0-9;-]+), "
        r"Signature=([a-f0-9]{64})",
        headers.get("Authorization", ""),
    )
    if not auth:
        return "invalid authorization"
    credential, signed_headers, signature = auth.groups()
    timestamp = headers.get("x-amz-date", "")
    scope = f"{timestamp[:8]}/us-east-1/s3/aws4_request"
    if credential != f"{expected.key}/{scope}":
        return "unexpected signer"
    names = signed_headers.split(";")
    required = {"host", "x-amz-date", "x-amz-content-sha256"}
    if expected.token:
        required.add("x-amz-security-token")
    if (
        not required.issubset(names)
        or headers.get("x-amz-security-token") != expected.token
    ):
        return "unexpected token or unsigned headers"
    if names != sorted(set(names)) or any(name not in headers for name in names):
        return "invalid signed headers"
    payload_hash = sha256(body).hexdigest()
    if headers["x-amz-content-sha256"] != payload_hash:
        return "incorrect payload digest"
    canonical_headers = "".join(
        f"{name}:{' '.join(headers[name].split())}\n" for name in names
    )
    canonical = (
        f"{request.command}\n{request.path}\n\n"
        f"{canonical_headers}\n{signed_headers}\n{payload_hash}"
    )
    to_sign = "\n".join(
        ["AWS4-HMAC-SHA256", timestamp, scope, sha256(canonical.encode()).hexdigest()]
    )
    key = ("AWS4" + expected.secret).encode()
    for part in scope.split("/"):
        key = hmac.digest(key, part.encode(), "sha256")
    calculated = hmac.new(key, to_sign.encode(), "sha256").hexdigest()
    return "verified" if hmac.compare_digest(calculated, signature) else "bad signature"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        # Include unsupported methods in the fixture's request history.
        self.server.events.append(("HTTP error", str(code)))
        super().send_error(code, message, explain)

    def do_HEAD(self):
        self.respond()

    def do_PUT(self):
        self.respond()

    def respond(self):
        routes = {
            ("HEAD", f"/{MEDIA_BUCKET}"): ("bucket", self.server.media),
            ("HEAD", MEDIA_OBJECT): ("source", self.server.media),
            ("PUT", f"/{BILLING_BUCKET}/report.csv"): ("report", self.server.billing),
        }
        route = routes.get((self.command, self.path))
        if route is None:
            self.send_error(404)
            return
        action, identity = route
        expected_length = len(REPORT) if action == "report" else 0
        if self.headers.get("Content-Length", "0") != str(expected_length):
            self.send_error(400)
            return
        body = self.rfile.read(expected_length)
        result = verify_signature(self, body, identity)
        if result == "verified" and action == "report" and body != REPORT:
            result = "unexpected report"
        self.server.events.append((action, result))
        self.send_response(200 if result == "verified" else 403)
        size = 0
        if action == "source" and result == "verified":
            size = len(SOURCE)
            self.send_header("Content-Type", "text/csv")
            self.send_header("x-amz-meta-sha256", sha256(SOURCE).hexdigest())
            self.send_header("x-amz-meta-modified-at", "1")
        self.send_header("Content-Length", str(size))
        self.send_header("Connection", "close")
        self.end_headers()


@contextmanager
def loopback_s3():
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.events = []
        server.url = f"http://127.0.0.1:{server.server_port}"
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()

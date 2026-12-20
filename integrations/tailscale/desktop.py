"""One ephemeral, peer-restricted desktop listener per approved transfer."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import re
import secrets
import time

from .bundle import CHUNK, NAMES, require
from .devices import PORT


class Desktop(HTTPServer):
    def __init__(self, local, peer, endpoint, port=PORT, *, lifetime=6 * 3600):
        self.endpoint = endpoint
        self.peer = peer
        self.deadline = time.monotonic() + lifetime
        self.pair = self.job = self.restoring = None
        self.finished = False
        self.token = secrets.token_hex(24)
        self.pool = ThreadPoolExecutor(max_workers=1)
        super().__init__((local, port), Handler)
        self.timeout = 1

    def verify_request(self, request, client_address):
        request.settimeout(90)
        return client_address[0] == self.peer

    def wait(self):
        try:
            while not self.finished and time.monotonic() < self.deadline:
                self.handle_request()
                for task in (self.job, self.restoring):
                    if task and task.done():
                        task.result()
            if not self.finished:
                raise TimeoutError("Desktop listener expired")
        finally:
            self.server_close()
            self.pool.shutdown(wait=True)


class Handler(BaseHTTPRequestHandler):
    server: Desktop

    def log_message(self, *args):
        pass

    def _reply(self, value, status=200, **headers):
        data = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for key, val in headers.items():
            self.send_header(key, val)
        self.end_headers()
        self.wfile.write(data)

    def _body(self, maximum):
        size = int(self.headers.get("Content-Length", "0"))
        require(0 < size <= maximum, "Incorrect request size")
        body = self.rfile.read(size)
        require(len(body) == size, "Interrupted upload")
        return body

    def _pair(self):
        s = self.server
        ep = s.endpoint
        data = json.loads(self._body(1024))
        require(isinstance(data, dict) and data.get("sending") is (not ep.sending)
                and data.get("journal") is ep.bundle.journal, "Direction or journal selection mismatch")
        require(s.pair is None or s.pair == data, "Another transfer is active")
        if s.pair is None:
            if ep.sending:
                ep.verify_recipient(data.get("recipient"))
                s.job = s.pool.submit(ep.export, data["recipient"])
            s.pair = data
        self._reply({"session": s.token, "recipient": ep.recipient})

    def _handle(self):
        s = self.server
        ep = s.endpoint
        method = self.command
        require(self.headers.get("Host") == f"{self.server.server_address[0]}:{self.server.server_port}"
                and "Transfer-Encoding" not in self.headers and "Origin" not in self.headers
                and len(self.headers.get_all("Content-Length", [])) <= 1, "Unsupported request")
        if method == "POST" and self.path == "/pair":
            return self._pair()
        require(s.pair and self.headers.get("X-Genomi-Session") == s.token, "Wrong session")
        bundle = ep.bundle
        if self.path == "/finish" and method == "POST":
            require(bundle.receipt and json.loads(self._body(256)) == bundle.receipt["snapshot"],
                    "Snapshot mismatch")
            if not ep.sending:
                if not s.restoring:
                    s.restoring = s.pool.submit(ep.restore)
                if not s.restoring.done():
                    return self._reply({}, 202)
                s.restoring.result()
            self._reply({"verified": bundle.receipt["snapshot"]})
            s.finished = True
            return
        require(not s.restoring, "Restore in progress")
        if self.path == "/receipt":
            if method == "GET" and ep.sending:
                if not s.job.done():
                    return self._reply({}, 202)
                return self._reply(s.job.result())
            if method == "PUT" and not ep.sending:
                bundle.accept(json.loads(self._body(2048)))
                return self._reply({"accepted": True})
        name = self.path.removeprefix("/")
        require(name in NAMES and bundle.receipt and name in bundle.receipt, "Unrecognized file")
        if method == "GET" and "X-Prefix-Length" in self.headers:
            require(ep.sending, "Expected a sender")
            length = int(self.headers["X-Prefix-Length"])
            return self._reply({"sha256": bundle.prefix_digest(name, length)})
        if not ep.sending:
            require(method in ("GET", "PUT"), "Invalid method")
            if method == "PUT":
                bundle.append(name, int(self.headers["Upload-Offset"]), self._body(CHUNK),
                              self.headers["X-Block-SHA256"])
            offset = bundle.offset(name)
            if method == "GET" and offset and "X-Verify-Offset" in self.headers:
                return self._reply({"offset": offset, "sha256": bundle.prefix_digest(name, offset)})
            return self._reply({"offset": offset})
        match = re.fullmatch(r"bytes=(\d{1,18})-(\d{1,18})", self.headers.get("Range", ""))
        require(method == "GET" and match, "Range required")
        data = bundle.read(name, int(match[1]), int(match[2]) + 1)
        self._reply(data, 206, **{"X-Block-SHA256": hashlib.sha256(data).hexdigest(),
                                  "Content-Range": f"bytes {match[1]}-{match[2]}/{bundle.receipt[name]['size']}"})

    def do_GET(self):
        try:
            self._handle()
        except (ValueError, TypeError, KeyError):
            self.send_error(409, "Check pairing, journal consent and block offset")
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            # Muse retries the block or probes the last committed upload offset.
            self.close_connection = True

    do_POST = do_PUT = do_GET

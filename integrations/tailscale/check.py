"""Automatic two-way reachability and resumption check. Only synthetic bytes."""
from __future__ import annotations

import argparse
import hashlib
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import re
import time

from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from integrations.tailscale.connector import connector_address  # noqa: E402
from integrations.tailscale.devices import PORT, address, discover  # noqa: E402

SIZE = 16 * 1024 * 1024
CUT = SIZE // 4


class Probe(HTTPServer):
    def __init__(self, local: str, peer: str, port: int = PORT):
        self.peer = peer
        self.sample = os.urandom(SIZE)
        self.digest = hashlib.sha256(self.sample).hexdigest()
        self.offset = 0
        self.resumed = self.finished = False
        self.deadline = time.monotonic() + 1800
        super().__init__((local, port), Handler)
        self.timeout = 1

    def verify_request(self, request, client_address):
        request.settimeout(30)
        return client_address[0] == self.peer

    def wait(self):
        while not self.finished and time.monotonic() < self.deadline:
            self.handle_request()
        if not self.finished:
            raise TimeoutError("Probe expired")


class Handler(BaseHTTPRequestHandler):
    server: Probe

    def log_message(self, *args):
        pass

    def _reply(self, status=200, data=None, **headers):
        s = self.server
        if data is None:
            data = json.dumps(dict(size=SIZE, offset=s.offset, sha256=s.digest,
                                   complete=s.offset == SIZE, verified=s.finished)).encode()
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/status":
            return self._reply()
        if self.path != "/sample":
            return self.send_error(404)
        match = re.fullmatch(r"bytes=(\d{1,9})-(\d{0,9})", self.headers.get("Range", ""))
        if not match:
            return self.send_error(416)
        start, stop = int(match[1]), int(match[2] or SIZE - 1) + 1
        if not 0 <= start < stop <= SIZE:
            return self.send_error(416)
        self.server.resumed |= start > 0
        self._reply(206, self.server.sample[start:stop],
                    **{"Content-Range": f"bytes {start}-{stop-1}/{SIZE}", "Accept-Ranges": "bytes"})

    def do_PUT(self):
        s = self.server
        if self.path != "/echo":
            return self.send_error(404)
        if self.headers.get("Upload-Offset") != str(s.offset):
            return self.send_error(409)
        length = self.headers.get("Content-Length", "")
        if "Transfer-Encoding" in self.headers or not re.fullmatch(r"[0-9]{1,9}", length):
            return self.send_error(411)
        end = s.offset + int(length)
        if not s.offset < end <= SIZE:
            return self.send_error(413)
        if self.rfile.read(int(length)) != s.sample[s.offset:end]:
            return self.send_error(400)
        s.offset = end
        self._reply()

    def do_POST(self):
        if self.path != "/finish" or self.server.offset != SIZE or not self.server.resumed:
            return self.send_error(409)
        self.server.finished = True
        self._reply()


def probe(host, port=PORT, proxy_port=None):
    target = connector_address(proxy_port) if proxy_port else (host, port)

    def request(method, path, code=200, data=None, **headers):
        url = f"http://{host}:{port}{path}" if proxy_port else path
        connection = HTTPConnection(*target, timeout=90)
        try:
            connection.request(method, url, body=data, headers=headers)
            response = connection.getresponse()
            if response.status != code:
                raise RuntimeError(f"{method} {path} returned HTTP {response.status}")
            body = response.read(SIZE + 1)
            return body if code == 206 else json.loads(body)
        finally:
            connection.close()

    meta = request("GET", "/status")
    if meta["size"] != SIZE:
        raise RuntimeError("Unexpected test size")
    sample = (request("GET", "/sample", 206, Range=f"bytes=0-{CUT-1}") +
              request("GET", "/sample", 206, Range=f"bytes={CUT}-"))
    if len(sample) != SIZE or hashlib.sha256(sample).hexdigest() != meta["sha256"]:
        raise RuntimeError("Incorrect download")
    offset = meta["offset"]
    if offset == 0:
        request("PUT", "/echo", data=sample[:CUT], **{"Upload-Offset": "0"})
        offset = request("GET", "/status")["offset"]
    if offset == CUT:
        response = request("PUT", "/echo", data=sample[CUT:], **{"Upload-Offset": str(CUT)})
        if not response["complete"] or response["sha256"] != meta["sha256"]:
            raise RuntimeError("Incorrect upload")
    elif offset != SIZE:
        raise RuntimeError("Incorrect checkpoint")
    return request("POST", "/finish")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="device", required=True)
    desktop = commands.add_parser("desktop")
    desktop.add_argument("--peer", default="muse")
    muse = commands.add_parser("muse")
    muse.add_argument("desktop", type=address)
    muse.add_argument("--proxy-port", type=int, required=True)
    args = parser.parse_args()
    if args.device == "desktop":
        local, peer = discover(args.peer)
        with Probe(local, peer) as server:
            print(json.dumps(dict(desktop=local, muse=peer, port=PORT, sha256=server.digest)), flush=True)
            server.wait()
            print(json.dumps(dict(verified=True, sha256=server.digest)))
    else:
        if not 1 <= args.proxy_port <= 65535:
            parser.error("Use the HTTP proxy port reported by the Tailscale connector.")
        print(json.dumps(probe(args.desktop, proxy_port=args.proxy_port)))


if __name__ == "__main__":
    main()

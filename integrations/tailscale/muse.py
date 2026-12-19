"""Outbound HTTP over Muse's native Tailscale connector, with bounded retries."""
from __future__ import annotations

from contextlib import closing
import hashlib
from http.client import HTTPConnection, HTTPException
import json
import secrets
import time

from .bundle import CHUNK, NAMES, require
from .devices import PORT


class Muse:
    def __init__(self, desktop, proxy_port, port=PORT, *, retry_window=600):
        self.desktop = desktop
        self.port = port
        self.proxy_port = proxy_port
        self.headers = {}
        self.retry_window = retry_window
        self.deadline = time.monotonic() + 6 * 3600

    def _request(self, method, path, payload, headers):
        body = payload if isinstance(payload, bytes) or payload is None else json.dumps(payload).encode()
        if self.proxy_port:
            url = f"http://{self.desktop}:{self.port}{path}"
            target = ("127.0.0.1", self.proxy_port)
        else:
            url, target = path, (self.desktop, self.port)
        with closing(HTTPConnection(*target, timeout=90)) as con:
            con.request(method, url, body=body, headers={**self.headers, **headers})
            response = con.getresponse()
            if response.status in (502, 503, 504):
                raise ConnectionError("Temporary transport error")
            require(response.status in (200, 202, 206), f"Desktop returned HTTP {response.status} at {path}")
            limit = CHUNK if response.status == 206 else 4096
            data = response.read(limit + 1)
            if response.length:
                raise ConnectionError("Interrupted block")
            require(len(data) <= limit, "Oversized response")
            if response.status == 206:
                require(response.getheader("X-Block-SHA256") == hashlib.sha256(data).hexdigest(),
                        "Download checksum mismatch")
                return data
            if response.status == 202:
                return None
            return json.loads(data)

    def request(self, method, path, payload=None, **headers):
        started = time.monotonic()
        delay = 1
        while time.monotonic() < self.deadline:
            try:
                value = self._request(method, path, payload, headers)
            except (OSError, HTTPException):
                if time.monotonic() - started > self.retry_window:
                    raise
                time.sleep(delay)
                delay = min(15, delay * 2)
                if isinstance(payload, bytes):
                    # A lost acknowledgement can mean the entire block was committed.
                    remote = self.request("GET", path)["offset"]
                    if remote == int(headers["Upload-Offset"]) + len(payload):
                        return {"offset": remote}
                    require(remote == int(headers["Upload-Offset"]), "Unrecognized checkpoint")
                continue
            if value is not None:
                return value
            started = time.monotonic()
            time.sleep(2)
        raise TimeoutError("Transfer expired")

    def _upload(self, bundle, name, size):
        path = "/" + name
        offset = self.request("GET", path)["offset"]
        require(type(offset) is int and 0 <= offset <= size, "Bad upload position")
        while offset < size:
            stop = min(size, offset + CHUNK)
            data = bundle.read(name, offset, stop)
            result = self.request("PUT", path, data, **{"Upload-Offset": str(offset),
                                                       "X-Block-SHA256": hashlib.sha256(data).hexdigest()})
            require(result["offset"] == stop, "Upload not acknowledged")
            offset = stop

    def _download(self, bundle, name, size):
        while (start := bundle.offset(name)) < size:
            stop = min(size, start + CHUNK)
            data = self.request("GET", "/" + name, Range=f"bytes={start}-{stop-1}")
            require(isinstance(data, bytes) and len(data) == stop - start, "Unexpected download size")
            bundle.append(name, start, data, hashlib.sha256(data).hexdigest())

    def run(self, ep):
        pair = self.request("POST", "/pair", {"sending": ep.sending, "recipient": ep.recipient,
                                               "journal": ep.bundle.journal, "nonce": secrets.token_hex(16)})
        self.headers = {"X-Genomi-Session": pair["session"]}
        if ep.sending:
            ep.verify_recipient(pair["recipient"])
            receipt = ep.export(pair["recipient"])
            self.request("PUT", "/receipt", receipt)
        else:
            receipt = self.request("GET", "/receipt")
            ep.bundle.accept(receipt)
        for name in NAMES:
            if name in receipt:
                copy = self._upload if ep.sending else self._download
                copy(ep.bundle, name, receipt[name]["size"])
        if not ep.sending:
            ep.restore()
        result = self.request("POST", "/finish", receipt["snapshot"])
        require(result["verified"] == receipt["snapshot"], "Missing restore acknowledgement")

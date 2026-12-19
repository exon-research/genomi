"""Outbound HTTP over Muse's native Tailscale connector, with bounded retries."""
from __future__ import annotations

from contextlib import closing
import hashlib
from http.client import HTTPConnection, HTTPException
import json
import secrets
import sys
import time

from .bundle import CHUNK, NAMES, require
from .connector import connector_address
from .devices import PORT


class Muse:
    def __init__(self, desktop, proxy_port, port=PORT, *, retry_window=600):
        self.desktop = desktop
        self.port = port
        self.proxy = connector_address(proxy_port)
        self.headers = {}
        self.retry_window = retry_window
        self.deadline = time.monotonic() + 6 * 3600

    def _request(self, method, path, payload, headers):
        body = payload if isinstance(payload, bytes) or payload is None else json.dumps(payload).encode()
        url = f"http://{self.desktop}:{self.port}{path}"
        with closing(HTTPConnection(*self.proxy, timeout=90)) as con:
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
            except (OSError, HTTPException) as exc:
                if time.monotonic() - started > self.retry_window:
                    raise
                print(json.dumps({"status": "retrying", "proxy_host": self.proxy[0], "proxy_port": self.proxy[1],
                                  "request": method + " " + path, "error": type(exc).__name__,
                                  "retry_seconds": delay}), file=sys.stderr, flush=True)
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
        position = self.request("GET", path, **{"X-Verify-Offset": "1"})
        offset = position["offset"]
        require(type(offset) is int and 0 <= offset <= size, "Bad upload position")
        if offset:
            require(position["sha256"] == bundle.prefix_digest(name, offset), "Upload checkpoint mismatch")
            progress(name, offset, size)
        while offset < size:
            stop = min(size, offset + CHUNK)
            data = bundle.read(name, offset, stop)
            result = self.request("PUT", path, data, **{"Upload-Offset": str(offset),
                                                       "X-Block-SHA256": hashlib.sha256(data).hexdigest()})
            require(result["offset"] == stop, "Upload not acknowledged")
            offset = stop
            progress(name, offset, size)

    def _download(self, bundle, name, size, checkpoint):
        if checkpoint:
            def prefix(count):
                return self.request("GET", "/" + name, **{"X-Prefix-Length": str(count)})["sha256"]

            offset = checkpoint.adopt(bundle, name, prefix)
            print(json.dumps({"status": "downloading", "file": name, "offset": offset, "size": size}),
                  file=sys.stderr, flush=True)
        while (start := bundle.offset(name)) < size:
            stop = min(size, start + CHUNK)
            data = self.request("GET", "/" + name, Range=f"bytes={start}-{stop-1}")
            require(isinstance(data, bytes) and len(data) == stop - start, "Unexpected download size")
            bundle.append(name, start, data, hashlib.sha256(data).hexdigest())
            progress(name, stop, size)

    def run(self, ep, checkpoint=None, *, restarting=False, verify_only=False):
        state = checkpoint.state if checkpoint else {}
        if checkpoint:
            self.deadline = time.monotonic() + state["expires"] - time.time()
            require(time.time() < state["expires"], "Transfer expired")
            if ep.sending and restarting:
                require("receipt" in state, "Export interrupted before publication. Confirm a fresh transfer.")
            if not ep.sending:
                require(state.get("recipient", ep.recipient) == ep.recipient, "Receiver identity changed")
                checkpoint.update(recipient=ep.recipient)
        print(json.dumps({"status": "connecting", "proxy_host": self.proxy[0], "proxy_port": self.proxy[1]}),
              file=sys.stderr, flush=True)
        pair = self.request("POST", "/pair", {"sending": ep.sending, "recipient": ep.recipient,
                                               "journal": ep.bundle.journal, "nonce": state.get("nonce") or secrets.token_hex(16)})
        self.headers = {"X-Genomi-Session": pair["session"]}
        if ep.sending:
            ep.verify_recipient(pair["recipient"])
            if checkpoint and restarting:
                require(pair["recipient"] == state["recipient"], "Receiver identity changed")
                receipt = checkpoint.recover_export(ep.bundle)
            else:
                receipt = ep.export(pair["recipient"])
                if checkpoint:
                    checkpoint.update(receipt=receipt, recipient=pair["recipient"])
            self.request("PUT", "/receipt", receipt)
            for name in NAMES:
                if name in receipt:
                    self._upload(ep.bundle, name, receipt[name]["size"])
        else:
            receipt = self.request("GET", "/receipt")
            require(state.get("receipt", receipt) == receipt, "Transfer receipt changed")
            if verify_only:
                ep.bundle.validate(receipt)
                ep.bundle.receipt = receipt
                ep.restore(recovering=True, verify_only=True)
                checkpoint.update(restored=True)
            elif not state.get("restored"):
                ep.bundle.accept(receipt, recovering=bool(checkpoint))
                if checkpoint:
                    checkpoint.update(receipt=receipt)
                for name in NAMES:
                    if name in receipt:
                        self._download(ep.bundle, name, receipt[name]["size"], checkpoint)
                ep.restore(recovering=restarting)
                if checkpoint:
                    checkpoint.update(restored=True)
            else:
                ep.bundle.receipt = receipt
        result = self.request("POST", "/finish", receipt["snapshot"])
        require(result["verified"] == receipt["snapshot"], "Missing restore acknowledgement")


def progress(name, offset, size):
    if offset == size or offset % (64 * 1024 * 1024) < CHUNK:
        print(json.dumps({"status": "transferring", "file": name, "offset": offset, "size": size}),
              file=sys.stderr, flush=True)

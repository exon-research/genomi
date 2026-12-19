"""Tailscale integration checks use loopback and isolated Genomi homes only."""
import threading
from http.client import HTTPConnection
from contextlib import closing, contextmanager

import pytest

from integrations.tailscale.check import Probe, probe
from integrations.tailscale.devices import address, endpoints


@contextmanager
def running(server):
    with server:
        thread = threading.Thread(target=server.wait, daemon=True)
        thread.start()
        try:
            yield server.server_address
        finally:
            server.finished = True
            thread.join(4)
            assert not thread.is_alive()


def test_detect_desktop_and_idle_muse():
    status = {"BackendState": "Running", "Self": {"TailscaleIPs": ["100.64.1.1"]},
              "Peer": {"id": {"DNSName": "muse.example.ts.net.", "Online": False,
                              "TailscaleIPs": ["100.64.1.2"]}}}
    assert endpoints(status) == ("100.64.1.1", "100.64.1.2")
    with pytest.raises(ValueError):
        endpoints(status, "unknown")
    status["Peer"]["id"]["Expired"] = True
    with pytest.raises(ValueError):
        endpoints(status)
    with pytest.raises(ValueError):
        address("192.168.1.23")


def test_synthetic_duplex_check():
    server = Probe("127.0.0.1", "127.0.0.1", 0)
    with running(server) as (host, port):
        with closing(HTTPConnection(host, port, timeout=3)) as client:
            client.request("POST", "/finish")
            assert client.getresponse().status == 409
        result = probe(host, port)
        assert result["verified"] and result["sha256"] == server.digest


def test_bidirectional_encrypted_transfer(tmp_path, monkeypatch, capsys):
    import os
    import shlex
    import sys
    from pathlib import Path

    from integrations.muse.muse_session import session
    from integrations.tailscale import desktop, muse
    from integrations.tailscale.transfer import Endpoint, staging

    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(str(Path(p).resolve()) for p in sys.path))
    import socket

    resolve = socket.getaddrinfo
    hosts = []

    def resolve_connector(host, *args, **kwargs):
        if host == "hatch-egress-proxy":
            hosts.append(host)
            host = "127.0.0.1"
        return resolve(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve_connector)
    monkeypatch.setenv("HTTPS_PROXY", "http://hatch-egress-proxy:3128")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(muse, "CHUNK", 8192)
    monkeypatch.setattr(desktop, "CHUNK", 8192)

    # Act like the native connector, accepting an absolute request target on
    # loopback and delivering its path and Host header to the desktop.
    class LocalProxy(desktop.Handler):
        def parse_request(self):
            if not super().parse_request():
                return False
            prefix = f"http://127.0.0.1:{self.server.server_port}"
            assert self.path.startswith(prefix + "/")
            self.path = self.path.removeprefix(prefix)
            return True

    def computer(name):
        shim = tmp_path / name / "bin/genomi"
        shim.parent.mkdir(parents=True)
        shim.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -m genomi "$@"\n')
        shim.chmod(0o700)
        return session(shim)

    from tests.test_multi_intake import vcf
    sample = vcf("synthetic.vcf", "1 23 rs42 A G . PASS . GT:DP:GQ 0/1:30:60")
    with computer("desktop") as a, computer("muse") as b:
        a.call("genomi.parse_source", source=sample["path"], user_nickname="Desktop owner")
        a.call("journal.append_entry", scope="genome", entry_type="patient_report", content="Synthetic note")
        for forward in (True, False):
            sender, receiver = (a, b) if forward else (b, a)
            original = sender.call("genomi.describe_context")["active_agi_snapshot_id"]
            with staging(tmp_path / "desktop") as left, staging(tmp_path / "muse") as right:
                source = Endpoint(sender, left if forward else right, snapshot=original, journal=True)
                target = Endpoint(receiver, right if forward else left,
                                  profile="Muse owner" if forward else "Desktop owner", journal=True)
                source.pin = target.recipient
                host = desktop.Desktop("127.0.0.1", "127.0.0.1", source if forward else target, 0)
                host.RequestHandlerClass = LocalProxy
                with running(host) as (addr, port):
                    client = muse.Muse(addr, port, port, retry_window=3)
                    original_request = client._request
                    dropped = []
                    def drop_one_response(method, path, body, headers):
                        value = original_request(method, path, body, headers)
                        if not dropped and path == "/index" and (method == "PUT" or forward):
                            dropped.append(method)
                            raise ConnectionError("deliberately lose the acknowledgement")
                        return value
                    client._request = drop_one_response
                    client.run(target if forward else source)
                    assert dropped == ["GET" if forward else "PUT"]
                receipt = source.bundle.receipt
                assert receipt["journal"]["size"] > 0
                assert receiver.call("genomi.describe_context")["active_agi_snapshot_id"] == receipt["snapshot"]
                entries = receiver.call("journal.search_entries", scope="genome")["entries"]
                assert any(entry["content"] == "Synthetic note" for entry in entries)
                assert sender.call("genomi.describe_context")["active_agi_snapshot_id"] == original
            assert not left.exists() and not right.exists()
    assert hosts
    import json
    events = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith("{")]
    assert any(event.get("status") == "retrying" and event.get("proxy_host") == "hatch-egress-proxy"
               for event in events)


def test_receipt_and_ciphertext_boundaries(tmp_path):
    import hashlib
    from integrations.tailscale.bundle import Bundle

    data = b"synthetic ciphertext"
    checksum = hashlib.sha256(data).hexdigest()
    info = {"size": len(data), "sha256": checksum}
    receipt = {"snapshot": "agi-snapshot-sha256-" + "a" * 64, "index": info}
    bundle = Bundle(tmp_path, journal=False)
    with pytest.raises(ValueError, match="Journal"):
        bundle.accept({**receipt, "journal": info})
    with pytest.raises(ValueError, match="Unexpected receipt"):
        bundle.accept({**receipt, "../anything": info})
    bundle.accept(receipt)
    bundle.accept(receipt)
    with pytest.raises(ValueError, match="checksum mismatch"):
        bundle.append("index", 0, b"altered", checksum)
    bundle.append("index", 0, data, checksum)
    with pytest.raises(ValueError, match="Invalid checkpoint"):
        bundle.append("index", 0, data, checksum)
    with pytest.raises(ValueError, match="Receipt changed"):
        bundle.accept({**receipt, "index": {**info, "size": 100}})
    bundle.paths["index"].write_bytes(b"x" * len(data))
    with pytest.raises(ValueError, match="Ciphertext"):
        bundle.restore(None, "receiver")


def test_staging_expires_abandoned_jobs_only(tmp_path):
    import os
    from integrations.tailscale.transfer import staging

    base = tmp_path / "transfer/tailnet"
    with staging(tmp_path):
        stale = base / "job-abandoned"
        stale.mkdir()
        os.utime(stale, (1, 1))
        retained = base.parent / "identity.agekey"
        retained.write_bytes(b"test identity")
        with pytest.raises(BlockingIOError):
            with staging(tmp_path):
                pytest.fail("Concurrent staging")
    with staging(tmp_path):
        assert not stale.exists()
        assert retained.read_bytes() == b"test identity"


def test_reject_wrong_peer_and_wrong_session():
    from integrations.tailscale.desktop import Desktop

    with Desktop("127.0.0.1", "100.64.0.22", None, 0) as server:
        assert not server.verify_request(server.socket, ("127.0.0.1", 1234))
    with running(Desktop("127.0.0.1", "127.0.0.1", None, 0)) as (host, port):
        with closing(HTTPConnection(host, port, timeout=2)) as client:
            client.request("GET", "/receipt")
            assert client.getresponse().status == 409


def test_native_connector_host_and_explicit_tailscale_port(monkeypatch):
    from integrations.tailscale.connector import connector_address

    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        monkeypatch.delenv(key, raising=False)
    assert connector_address(3130) == ("hatch-egress-proxy", 3130)
    monkeypatch.setenv("http_proxy", "localhost:3128")
    assert connector_address(3130) == ("localhost", 3130)
    monkeypatch.setenv("HTTPS_PROXY", "http://hatch-egress-proxy:3128/")
    assert connector_address(3130) == ("hatch-egress-proxy", 3130)
    monkeypatch.setenv("HTTPS_PROXY", "http://unrelated.example:3128")
    with pytest.raises(ValueError, match="Unrecognized Muse proxy"):
        connector_address(3130)

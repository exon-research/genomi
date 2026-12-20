"""Tailscale integration checks use loopback and isolated Genomi homes only."""
import threading
from http.client import HTTPConnection
from contextlib import closing, contextmanager

import pytest

from integrations.tailscale.check import Probe, probe
from integrations.tailscale.devices import address, inspect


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
    selected = inspect(status, "muse")
    assert selected["status"] == "ready"
    assert (selected["desktop"], selected["peer"]) == ("100.64.1.1", "100.64.1.2")
    assert inspect(status, "unknown")["status"] == "waiting_for_muse"
    status["Peer"]["id"]["Expired"] = True
    assert inspect(status, "muse")["status"] == "reauthorize_muse"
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


@pytest.mark.parametrize("restart", [False, True])
def test_bidirectional_encrypted_transfer(tmp_path, monkeypatch, capsys, restart):
    import os
    import shlex
    import sys
    from pathlib import Path

    from integrations.muse.muse_session import session
    from integrations.tailscale import desktop, muse
    from integrations.tailscale.transfer import Endpoint, staging
    from integrations.tailscale.checkpoint import Checkpoint, workspace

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
                    endpoint = target if forward else source
                    if restart:
                        with workspace(tmp_path / "persistent") as root:
                            checkpoint = Checkpoint.begin(root, {})
                            endpoint.bundle = muse_bundle = type(endpoint.bundle)(checkpoint.directory, True)
                            original_progress = muse.progress

                            def interrupt(name, offset, size):
                                if name == "index" and offset == 8192:
                                    raise SystemExit("VM replaced")

                            monkeypatch.setattr(muse, "progress", interrupt)
                            with pytest.raises(SystemExit, match="VM replaced"):
                                client.run(endpoint, checkpoint)
                            monkeypatch.setattr(muse, "progress", original_progress)
                            assert muse_bundle.receipt == checkpoint.state["receipt"]
                            job = checkpoint.job
                        with workspace(tmp_path / "persistent") as root:
                            saved = Checkpoint(root, job)
                            assert saved.load() == "pending"
                            endpoint = Endpoint(b, saved.directory, snapshot=endpoint.snapshot,
                                                profile=endpoint.profile, journal=True, pin=endpoint.pin)
                            resumed = muse.Muse(addr, port, port, retry_window=3)
                            request = resumed._request
                            offsets = []

                            def record(method, path, body, headers):
                                if path == "/index" and ("Range" in headers or "Upload-Offset" in headers):
                                    offsets.append(headers.get("Range") or headers["Upload-Offset"])
                                return request(method, path, body, headers)

                            resumed._request = record
                            resumed.run(endpoint, saved, restarting=True)
                            assert offsets[0] == ("bytes=8192-16383" if forward else "8192")
                            assert endpoint.bundle.receipt == muse_bundle.receipt
                            saved.clear()
                            assert saved.load() == "inactive"
                    else:
                        client.run(endpoint)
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


def test_resume_matches_actual_prefix_and_expires(tmp_path, monkeypatch):
    import hashlib
    from integrations.tailscale.bundle import Bundle
    from integrations.tailscale.checkpoint import Checkpoint, workspace

    with workspace(tmp_path) as root:
        original = b"encrypted-fixture" * 2048
        source = Bundle(root, False)
        source.paths["index"].write_bytes(original)
        source.receipt = {"snapshot": "agi-snapshot-sha256-" + "b" * 64,
                          "index": {"size": len(original), "sha256": hashlib.sha256(original).hexdigest()}}
        old = root / "job-interrupted"
        old.mkdir(mode=0o700)
        path = old / "copy.agi.age"
        path.touch(mode=0o600)
        path.write_bytes(original[:4567])
        checkpoint = Checkpoint.begin(root, {})
        assert Checkpoint.begin(root, {}).job == checkpoint.job
        with pytest.raises(ValueError, match="different transfer"):
            Checkpoint.begin(root, {"desktop": "100.64.0.2"})
        target = Bundle(checkpoint.directory, False)
        target.accept(source.receipt, recovering=True)

        def match():
            return checkpoint.adopt(target, "index", lambda count: source.prefix_digest("index", count))

        assert match() == 4567
        assert target.paths["index"].read_bytes() == original[:4567]
        target.paths["index"].write_bytes(b"mismatched")
        assert match() == target.offset("index") == 0
        monkeypatch.setattr("time.time", lambda: checkpoint.state["expires"] + 1)
        assert checkpoint.load() == "expired"
        assert checkpoint.load() == "inactive"


def test_scheduled_resume_runs_only_once_for_approved_job(tmp_path, monkeypatch, capsys):
    import json
    from integrations.tailscale import transfer
    from integrations.tailscale.checkpoint import workspace

    command = tmp_path / "bin/genomi"
    command.parent.mkdir()
    command.touch()
    monkeypatch.setattr(transfer, "ROOT", tmp_path / "genomi")
    calls = []

    @contextmanager
    def client(_command):
        yield object()

    def once(self, ep, checkpoint, *, restarting, verify_only):
        calls.append((checkpoint.job, ep.snapshot, self.desktop, restarting))
        if not restarting:
            raise SystemExit("VM stopped")
        ep.bundle.receipt = {"snapshot": "confirmed"}

    monkeypatch.setattr(transfer, "session", client)
    monkeypatch.setattr(transfer.Muse, "run", once)
    monkeypatch.setenv("HTTPS_PROXY", "http://hatch-egress-proxy:3128")
    monkeypatch.setattr(transfer.os, "umask", lambda _: None)
    monkeypatch.setattr(transfer.signal, "signal", lambda *_: None)
    monkeypatch.setattr(transfer.sys, "argv", ["transfer.py", "muse", "--desktop", "100.64.1.1",
                                              "--proxy-port", "3130",
                                              "--confirmed-by-user", "--send-snapshot", "approved"])
    transfer.main()
    plan = json.loads(capsys.readouterr().out)
    job = plan["job"]
    assert plan["status"] == "schedule_required"
    assert plan["cron"]["interval_minutes"] == 10
    assert plan["cron"]["name"] == "genomi-transfer-" + job
    assert plan["cron"]["command"] == ["python3", "muse_transfer.py", "resume", job]
    transfer.main()
    assert json.loads(capsys.readouterr().out) == plan
    resume = plan["cron"]["command"][1:]
    monkeypatch.setattr(transfer.sys, "argv", resume)
    transfer.main()
    assert json.loads(capsys.readouterr().out) == plan
    assert calls == []
    monkeypatch.setattr(transfer.sys, "argv", resume + ["--cron-id", "muse-task-1"])
    with pytest.raises(SystemExit):
        transfer.main()
    assert json.loads(capsys.readouterr().out)["status"] == "starting"
    monkeypatch.setattr(transfer.sys, "argv", resume + ["--cron-id", "other-task"])
    with pytest.raises(ValueError, match="Different schedule"):
        transfer.main()
    monkeypatch.setattr(transfer.sys, "argv", resume)
    with workspace(tmp_path):
        transfer.main()
        assert json.loads(capsys.readouterr().out)["status"] == "busy"
    transfer.main()
    result = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert result["status"] == "verified"
    assert result["delete_cron"] == "muse-task-1"
    transfer.main()
    assert json.loads(capsys.readouterr().out)["status"] == "inactive"
    assert calls == [(job, "approved", "100.64.1.1", restart) for restart in (False, True)]


def test_verify_registered_transfer_after_polling_interruption(tmp_path, monkeypatch):
    import os
    import shlex
    import sys
    from pathlib import Path

    from integrations.muse.muse_session import session
    from integrations.tailscale.transfer import Endpoint, staging
    from tests.test_multi_intake import vcf

    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(str(Path(p).resolve()) for p in sys.path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")
    monkeypatch.chdir(tmp_path)

    def client(name):
        entry = tmp_path / name / "bin/genomi"
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -m genomi "$@"\n')
        entry.chmod(0o700)
        return session(entry)

    sample = vcf("mini.vcf", "1 23 rs42 A G . PASS . GT:DP:GQ 0/1:30:60")
    with staging(tmp_path / "transfer") as directory:
        with client("mac") as mac, client("muse") as muse:
            mac.call("genomi.parse_source", source=sample["path"], user_nickname="Synthetic")
            origin = mac.call("genomi.describe_context")["active_agi_snapshot_id"]
            sender = Endpoint(mac, directory, snapshot=origin, journal=True)
            target = Endpoint(muse, directory, profile="Synthetic", journal=True)
            receipt = sender.export(target.recipient)
            target.bundle.receipt = receipt
            with pytest.raises(ValueError, match="no verified"):
                target.restore(recovering=True, verify_only=True)
            assert target.restore() == receipt["snapshot"]
        with client("muse") as fresh:
            target = Endpoint(fresh, directory, profile="Synthetic", journal=True)
            call = fresh.call

            def verify_calls(name, **params):
                if name == "genomi.invoke":
                    assert params["tool"] in {"active_genome_index.list", "active_genome_index.approve_access",
                                              "active_genome_index.summarize"}
                return call(name, **params)

            fresh.call = verify_calls
            target.bundle.receipt = receipt
            assert target.restore(recovering=True, verify_only=True) == receipt["snapshot"]
            target.profile = "Unrelated"
            with pytest.raises(ValueError, match="profile mismatch"):
                target.restore(recovering=True, verify_only=True)

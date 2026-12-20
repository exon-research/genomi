"""Desktop setup and cleanup use simulated CLI states, never a real VPN."""
import json
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired

import pytest

from integrations.tailscale import bootstrap, devices, transfer


def connected():
    return {"BackendState": "Running",
            "Self": {"TailscaleIPs": ["100.64.1.1"], "ID": "desktop-id"},
            "Peer": {"key": {"DNSName": "muse.example.ts.net.", "ID": "muse-id",
                             "TailscaleIPs": ["100.64.1.2"], "Online": False}}}


def result(*, output="", error="", code=0):
    return CompletedProcess([], code, output, error)


def test_missing_client_requires_consent(monkeypatch, capsys):
    monkeypatch.setattr(bootstrap, "executable", lambda: None)
    monkeypatch.setattr(bootstrap, "run", lambda *_: pytest.fail("unexpected side effect"))
    monkeypatch.setattr(transfer.signal, "signal", lambda *_: None)
    monkeypatch.setattr(transfer.os, "umask", lambda _: None)
    monkeypatch.setattr(transfer.sys, "argv", ["transfer.py", "setup"])
    transfer.main()
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "installation_required"
    assert "Tailscale" in data["ask_user"]["question"]


def test_mac_install_launch_login_and_wait_for_muse(monkeypatch, tmp_path):
    app = tmp_path / "Tailscale.app"
    cli = app / "Contents/MacOS/Tailscale"
    monkeypatch.setattr(bootstrap.sys, "platform", "darwin")
    monkeypatch.setattr(bootstrap, "MAC_APP", app)
    monkeypatch.setattr(bootstrap, "MAC_CLI", cli)
    monkeypatch.setattr(bootstrap.shutil, "which", lambda name: None)
    monkeypatch.setattr(bootstrap.os, "geteuid", lambda: 501)
    monkeypatch.setattr(bootstrap.time, "sleep", lambda _: None)
    shown = []
    opened = []
    calls = []
    link = "https://login.tailscale.com/a/example"
    monkeypatch.setattr(bootstrap.webbrowser, "open", lambda url: opened.append(url) or True)

    def simulate(*cmd, timeout=0):
        calls.append(cmd)
        if cmd[0] == "curl":
            assert cmd[-1] == bootstrap.MAC_PACKAGE
            Path(cmd[-2]).touch()
        elif cmd[0] == "/usr/sbin/pkgutil":
            return result(output=" 1. Developer ID Installer: Tailscale Inc. (W5364U7YZB)")
        elif cmd[0] == "sudo":
            return result(code=1)
        elif cmd[:2] == ("/usr/bin/open", "-W"):
            assert any(action[0] == "/usr/sbin/spctl" for action in calls)
            cli.parent.mkdir(parents=True)
            cli.touch()
        elif cmd[1] == "status":
            if ("/usr/bin/open", str(app)) not in calls:
                return result(code=1)
            if opened:
                return result(output=json.dumps({**connected(), "Peer": {}}))
            return result(output=json.dumps({"BackendState": "NeedsLogin"}))
        elif cmd[1] == "up":
            return result(output=json.dumps({"AuthURL": link}), code=1)
        return result()

    monkeypatch.setattr(bootstrap, "run", simulate)
    data = devices.setup("muse", confirmed=True, notify=lambda **event: shown.append(event))
    assert data == {"status": "waiting_for_muse", "desktop": "100.64.1.1", "port": 48731}
    assert opened == [link]
    assert shown == [{"status": name} for name in ("installing_tailscale", "starting_tailscale", "finish_sign_in")]
    assert sum(action[0] == "curl" for action in calls) == 1


@pytest.mark.parametrize("signature", ["wrong issuer", "1. Developer ID Installer: Tailscale Inc. (UNKNOWN)"])
def test_refuse_wrong_installer_before_privileged_actions(monkeypatch, tmp_path, signature):
    monkeypatch.setattr(bootstrap.sys, "platform", "darwin")
    monkeypatch.setattr(bootstrap, "MAC_APP", tmp_path / "Tailscale.app")

    def run(*args, **kwargs):
        assert args[0] in ("curl", "/usr/sbin/pkgutil")
        return result(output=signature)

    monkeypatch.setattr(bootstrap, "run", run)
    assert bootstrap.install() == "untrusted_installer"


def test_linux_install_connect_and_device_approval(monkeypatch):
    monkeypatch.setattr(bootstrap.sys, "platform", "linux")
    monkeypatch.setattr(bootstrap.platform, "release", lambda: "6.1")
    monkeypatch.setattr(bootstrap.os, "geteuid", lambda: 500)
    monkeypatch.setattr(bootstrap.shutil, "which", lambda name: name if name in {"sudo", "service"} else None)
    calls = []
    monkeypatch.setattr(bootstrap, "executable", lambda: "/usr/bin/tailscale" if "/bin/sh" in calls else None)

    def run(*args, **kwargs):
        calls.append(args[0])
        if args[0] == "curl":
            assert args[-1] == bootstrap.LINUX_INSTALLER
        if args == ("sudo", "-n", "service", "tailscaled", "start"):
            calls.append("started")
        if args[1] == "status":
            if "started" not in calls:
                return result(code=1)
            state = "NeedsMachineAuth" if "up" in calls else "Stopped"
            return result(output=json.dumps({"BackendState": state}))
        if args[1] == "up":
            calls.append("up")
        return result()

    monkeypatch.setattr(bootstrap, "run", run)
    assert devices.setup("muse", confirmed=True)["status"] == "approve_device"
    assert calls.count("up") == 1


def test_reuse_connected_client_and_limit_cleanup_to_verified_pair(monkeypatch):
    data = connected()
    monkeypatch.setattr(bootstrap, "executable", lambda: "tailscale")

    def run(*args, **kwargs):
        assert args == ("tailscale", "status", "--json")
        return result(output=json.dumps(data))

    monkeypatch.setattr(bootstrap, "run", run)
    pair = devices.setup("muse", confirmed=True)
    assert pair["grant"] == {"src": ["100.64.1.2"], "dst": ["100.64.1.1"], "ip": ["tcp:48731"]}
    assert devices.cleanup_prompt(pair, temporary_grant=True)["temporary_grant"] == pair["grant"]
    existing = devices.cleanup_prompt(pair)
    assert existing.get("temporary_grant") is None
    assert existing["muse_device_id"] == "muse-id"
    assert "uninstall" in existing["question"]
    data["Peer"]["key"]["ID"] = "replacement"
    changed = devices.cleanup_prompt(pair, temporary_grant=True)
    assert changed["status"] == "review_device_identity"
    assert changed.get("temporary_grant") is None


def test_setup_handles_stopped_timeout_and_untrusted_login(monkeypatch):
    monkeypatch.setattr(bootstrap, "executable", lambda: "tailscale")
    monkeypatch.setattr(bootstrap, "run", lambda *a, **kw: result(code=1))
    assert devices.setup("muse")["status"] == "start_tailscale"

    def timeout(*args, **kwargs):
        raise TimeoutExpired("status", 12)

    monkeypatch.setattr(bootstrap, "run", timeout)
    assert devices.setup("muse") == {"status": "setup_timeout"}
    assert bootstrap.login_url({"AuthURL": "https://login.tailscale.com.attacker.example/a/test"}, "") is None
    assert bootstrap.login_url({}, "https://login.tailscale.com@invalid.example/login/test") is None


def test_muse_setup_only_uses_native_connector(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(transfer, "ROOT", tmp_path / "genomi")
    monkeypatch.setattr(transfer.signal, "signal", lambda *_: None)
    monkeypatch.setattr(transfer.os, "umask", lambda _: None)
    monkeypatch.setattr(bootstrap, "prepare", lambda **kw: pytest.fail("Desktop setup on Muse"))
    for executable in ("muse_transfer.py", "transfer.py"):
        if executable == "transfer.py":
            (tmp_path / "muse-install.json").touch()
        monkeypatch.setattr(transfer.sys, "argv", [executable, "setup", "--confirmed-by-user"])
        transfer.main()
        step = json.loads(capsys.readouterr().out)
        assert step == {"status": "check_native_connector", "connector": "tailscale",
                        "disconnected": "join", "unavailable": "enable_connector", "connected": "resolve_desktop"}


def test_desktop_cleanup_offer_follows_verified_exit(monkeypatch, capsys, tmp_path):
    from contextlib import nullcontext

    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/genomi").touch()
    monkeypatch.setattr(transfer, "ROOT", tmp_path / "genomi")
    monkeypatch.setattr(transfer.signal, "signal", lambda *_: None)
    monkeypatch.setattr(transfer.os, "umask", lambda _: None)
    monkeypatch.setattr(transfer.sys, "argv", ["transfer.py", "desktop", "--temporary-grant",
                                              "--send-snapshot", "approved", "--confirmed-by-user"])
    monkeypatch.setattr(transfer, "session", lambda _: nullcontext(object()))
    monkeypatch.setattr(bootstrap, "prepare", lambda **kw: ("connected", connected()))
    verified = False

    class Listener:
        def __init__(self, local, peer, ep):
            assert (local, peer) == ("100.64.1.1", "100.64.1.2")
            self.ep = ep

        def wait(self):
            if not verified:
                raise TimeoutError("listener expired")
            self.ep.bundle.receipt = {"snapshot": "copy"}

    monkeypatch.setattr(transfer, "Desktop", lambda *args: nullcontext(Listener(*args)))
    with pytest.raises(TimeoutError):
        transfer.main()
    assert [json.loads(line)["status"] for line in capsys.readouterr().out.splitlines()] == ["listening"]
    verified = True
    transfer.main()
    listening, success = map(json.loads, capsys.readouterr().out.splitlines())
    assert listening["port"] == 48731
    assert success["status"] == "verified"
    assert success["ask_user"]["temporary_grant"] == devices.grant(listening["desktop"], listening["peer"])
    assert list((tmp_path / "transfer/tailnet").glob("job-*")) == []

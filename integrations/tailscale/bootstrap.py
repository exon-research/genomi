"""Desktop Tailscale lifecycle. Muse joins through its native connector."""
from __future__ import annotations

import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit
import webbrowser

MAC_APP = Path("/Applications/Tailscale.app")
MAC_CLI = MAC_APP / "Contents/MacOS/Tailscale"
MAC_PACKAGE = "https://pkgs.tailscale.com/stable/Tailscale-latest-macos.pkg"
LINUX_INSTALLER = "https://tailscale.com/install.sh"


def executable():
    if sys.platform == "darwin" and MAC_CLI.is_file():
        return str(MAC_CLI)
    return shutil.which("tailscale")


def run(*args, timeout=20):
    # Keep status, identities, login links and installer output out of the log.
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, "TAILSCALE_BE_CLI": "1", "LC_ALL": "C"})


def privileged(*args):
    if not os.geteuid():
        return list(args)
    if sys.platform == "linux" and (os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")):
        if shutil.which("pkexec"):
            return ["pkexec", *args]
    return ["sudo", "-n", *args]


def install():
    mac = sys.platform == "darwin"
    if not mac and sys.platform != "linux":
        return "unsupported_platform"
    if mac and MAC_APP.exists():
        return "repair_existing_installation"
    with tempfile.TemporaryDirectory(prefix="genomi-tailscale-") as tmp:
        target = str(Path(tmp) / ("Tailscale.pkg" if mac else "install.sh"))
        result = run("curl", "-q", "--fail", "--silent", "--show-error", "--location",
                     "--proto", "=https", "--proto-redir", "=https", "--max-time", "120",
                     "--output", target, MAC_PACKAGE if mac else LINUX_INSTALLER, timeout=130)
        if result.returncode:
            return "download_failed"
        if mac:
            signature = run("/usr/sbin/pkgutil", "--check-signature", target)
            if signature.returncode or not re.search(
                r"^\s*1\. Developer ID Installer: Tailscale Inc\. \(W5364U7YZB\)\s*$", signature.stdout, re.M
            ):
                return "untrusted_installer"
            if run("/usr/sbin/spctl", "--assess", "--type", "install", target, timeout=90).returncode:
                return "untrusted_installer"
            if os.geteuid() == 0 or run("sudo", "-n", "-v").returncode == 0:
                result = run(*privileged("/usr/sbin/installer", "-pkg", target, "-target", "/"), timeout=300)
            else:
                # macOS Installer handles its own approval prompt.
                result = run("/usr/bin/open", "-W", target, timeout=600)
        else:
            if not os.geteuid() or (shutil.which("sudo") and not run("sudo", "-n", "-v").returncode):
                result = run("/bin/sh", target, timeout=600)
            elif shutil.which("pkexec") and (os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")):
                result = run("pkexec", "/bin/sh", target, timeout=600)
            else:
                return "administrator_required"
        if result.returncode or not executable():
            return "installation_incomplete"
    return None


def status(binary):
    result = run(binary, "status", "--json", timeout=12)
    if result.returncode:
        return {}
    try:
        data = json.loads(result.stdout)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def launch(binary):
    if sys.platform == "darwin" and MAC_APP.is_dir():
        result = run("/usr/bin/open", str(MAC_APP))
    elif sys.platform == "linux":
        if shutil.which("systemctl") and Path("/run/systemd/system").is_dir():
            result = run(*privileged("systemctl", "start", "tailscaled"), timeout=120)
        elif shutil.which("service"):
            result = run(*privileged("service", "tailscaled", "start"), timeout=120)
        else:
            return "start_tailscaled"
    else:
        return "start_tailscaled"
    if result.returncode:
        return "start_tailscaled" if sys.platform == "darwin" else "administrator_required"
    for _ in range(15):
        if status(binary).get("BackendState"):
            return None
        time.sleep(1)
    return "approve_macos_extension" if sys.platform == "darwin" else "start_tailscaled"


def login_url(data, output):
    for candidate in [data.get("AuthURL"), *re.findall(r'https://[^\s"<>]+', output)]:
        if isinstance(candidate, str) and candidate.startswith("https://login.tailscale.com/"):
            parsed = urlsplit(candidate)
            if parsed.netloc == "login.tailscale.com" and parsed.path.startswith(("/a/", "/login/")):
                return candidate
    return None


def connect(binary, data, notify):
    state = data.get("BackendState")
    if state in {"NeedsLogin", "Stopped", "NoState"}:
        result = run(binary, "up", "--json", "--timeout=5s")
        if (sys.platform == "linux" and result.returncode and
                any(reason in result.stderr.lower() for reason in ("permission denied", "access denied", "sudo tailscale"))):
            result = run(*privileged(binary, "up", "--json", "--timeout=5s"), timeout=120)
            if result.returncode and "sudo:" in result.stderr:
                return {"BackendState": "StartDenied"}
        data = status(binary)
        if data.get("BackendState") == "NeedsLogin":
            link = login_url(data, result.stdout + "\n" + result.stderr)
            if not link or not webbrowser.open(link):
                return {"BackendState": "InteractiveLogin"}
            notify(status="finish_sign_in")
        elif result.returncode and data.get("BackendState") == "Stopped":
            return {"BackendState": "StartDenied"}
    deadline = time.monotonic() + 300
    while data.get("BackendState") in {"Starting", "NeedsLogin", "NoState"} and time.monotonic() < deadline:
        time.sleep(2)
        data = status(binary)
    return data


def prepare(*, confirmed, notify):
    """Return an actionable stage or the private status used to choose the peer."""
    binary = executable()
    if not binary:
        if not confirmed:
            return "installation_required", {}
        if "microsoft" in platform.release().lower():
            windows_cli = shutil.which("tailscale.exe")
            if windows_cli and status(windows_cli).get("BackendState") not in {"Stopped", "NeedsLogin"}:
                return "check_wsl_network", {}
        notify(status="installing_tailscale")
        problem = install()
        if problem:
            return problem, {}
        binary = executable()
    data = status(binary)
    if not data.get("BackendState"):
        if not confirmed:
            return "start_tailscale", {}
        notify(status="starting_tailscale")
        problem = launch(binary)
        if problem:
            return problem, {}
        data = status(binary)
    if confirmed and data.get("BackendState") != "Running":
        data = connect(binary, data, notify)
    state = data.get("BackendState")
    if state == "Running" and data.get("Self") and not data["Self"].get("Expired"):
        return "connected", data
    return {
        "NeedsMachineAuth": "approve_device", "Stopped": "connect_tailscale",
        "StartDenied": "administrator_required", "Starting": "starting_tailscale",
        "NeedsLogin": "sign_in_required", "InteractiveLogin": "sign_in_required",
        "NoState": "sign_in_required", "Running": "sign_in_required",
    }.get(state, "check_tailscale_service"), {}

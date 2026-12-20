"""Choose one registered Muse and identify the exact, temporary access to retire."""
from __future__ import annotations

import ipaddress
import subprocess

from . import bootstrap

PORT = 48731
NETWORK = ipaddress.IPv4Network("100.64.0.0/10")


def address(value: str) -> str:
    ip = ipaddress.ip_address(value)
    if ip not in NETWORK:
        raise ValueError("Expected a Tailscale IPv4 address")
    return str(ip)


def _ipv4(node: dict) -> str:
    return address(next((v for v in node.get("TailscaleIPs", []) if ":" not in v), ""))


def _matches(status, peer):
    return [
        p for p in (status.get("Peer") or {}).values()
        if (peer and (p.get("DNSName") or "").split(".")[0].casefold() == peer.casefold())
        or peer in (p.get("TailscaleIPs") or [])
    ]


def grant(local, peer):
    return {"src": [address(peer)], "dst": [address(local)], "ip": [f"tcp:{PORT}"]}


def inspect(status, peer):
    if status.get("BackendState") != "Running" or not status.get("Self"):
        return {"status": "connect_tailscale"}
    local = _ipv4(status["Self"])
    candidates = _matches(status, peer)
    result = {"desktop": local, "port": PORT}
    if not candidates:
        return {**result, "status": "waiting_for_muse"}
    if len(candidates) != 1:
        return {**result, "status": "select_muse"}
    device = candidates[0]
    if device.get("Expired"):
        return {**result, "status": "reauthorize_muse"}
    remote = _ipv4(device)
    if local == remote:
        raise ValueError("The two computers must be distinct.")
    # The outbound-only native connector can be asleep until its first request.
    return {**result, "status": "ready", "peer": remote, "grant": grant(local, remote),
            "device_id": device.get("ID"), "desktop_id": status["Self"].get("ID")}


def setup(peer, *, confirmed=False, notify=lambda **_: None):
    try:
        stage, data = bootstrap.prepare(confirmed=confirmed, notify=notify)
        if stage != "connected":
            result = {"status": stage}
            if not confirmed and stage in {"installation_required", "start_tailscale",
                                           "connect_tailscale", "sign_in_required"}:
                action = "download and install" if stage == "installation_required" else "start"
                result["ask_user"] = {
                    "question": f"Automatic migration uses Tailscale. May I {action} Tailscale "
                                "on this computer and open sign-in if needed?"
                }
            return result
        return inspect(data, peer)
    except subprocess.TimeoutExpired:
        return {"status": "setup_timeout"}
    except FileNotFoundError as exc:
        return {"status": "missing_command", "command": exc.filename}
    except OSError:
        return {"status": "check_tailscale_service"}
    except ValueError:
        return {"status": "check_tailnet_ipv4"}


def discover(peer: str = "muse") -> tuple[str, str]:
    result = setup(peer)
    if result["status"] != "ready":
        raise ValueError(result["status"])
    return result["desktop"], result["peer"]


def cleanup_prompt(pair, *, temporary_grant=False):
    """Describe a choice after verification. It never authorizes a change."""
    question = {
        "question": "The migration is verified. Keep Tailscale for future transfers, "
                    "remove migration access, or also uninstall the desktop app?",
        "desktop": pair["desktop"],
        "peer": pair["peer"],
    }
    current = setup(pair["peer"])
    if (current != pair or not pair.get("device_id") or not pair.get("desktop_id")):
        question["status"] = "review_device_identity"
    else:
        if temporary_grant:
            question["temporary_grant"] = pair["grant"]
        question["muse_device_id"] = pair["device_id"]
    return question

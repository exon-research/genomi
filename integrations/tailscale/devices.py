"""Resolve the local computer and one registered Muse peer from the signed-in Tailscale client."""
from __future__ import annotations

import ipaddress
import json
from pathlib import Path
import shutil
import subprocess


PORT = 48731
NETWORK = ipaddress.IPv4Network("100.64.0.0/10")


def address(value: str) -> str:
    ip = ipaddress.ip_address(value)
    if ip not in NETWORK:
        raise ValueError("Expected a Tailscale IPv4 address")
    return str(ip)


def _ipv4(node: dict) -> str:
    return address(next((v for v in node.get("TailscaleIPs", []) if ":" not in v), ""))


def endpoints(status: dict, peer: str = "muse") -> tuple[str, str]:
    if status.get("BackendState") != "Running" or not status.get("Self"):
        raise ValueError("Connect the desktop to Tailscale first.")
    matches = [
        p for p in (status.get("Peer") or {}).values()
        if peer and (p.get("DNSName") or "").split(".")[0].casefold() == peer.casefold()
        or peer in (p.get("TailscaleIPs") or [])
    ]
    # The outbound-only Muse connector can sleep until its first request.
    if len(matches) != 1 or matches[0].get("Expired"):
        raise ValueError("Select exactly one registered Muse device in this tailnet.")
    local, remote = _ipv4(status["Self"]), _ipv4(matches[0])
    if local == remote:
        raise ValueError("The two computers must be distinct.")
    return local, remote


def discover(peer: str = "muse") -> tuple[str, str]:
    binary = shutil.which("tailscale") or "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
    if not Path(binary).is_file():
        raise ValueError("Install Tailscale and sign in on this computer.")
    result = subprocess.run([binary, "status", "--json"], timeout=12, capture_output=True, text=True)
    if result.returncode or not result.stdout.lstrip().startswith('{'):
        raise ValueError("Start Tailscale and sign in on this computer.")
    return endpoints(json.loads(result.stdout), peer)

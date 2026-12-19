"""Use Muse's native HTTP proxy host and the connector's own Tailscale port."""
from __future__ import annotations

import os
from urllib.parse import urlsplit


def connector_address(port: int) -> tuple[str, int]:
    # Only the hostname is shared with the VM's normal outbound HTTP proxy.
    # Never forward its credentials, URL path or default port to the connector.
    if not 1 <= port <= 65535:
        raise ValueError("Invalid Tailscale connector port")
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        value = os.environ.get(key, "").strip()
        if value:
            host = urlsplit(value if "://" in value else "//" + value).hostname
            if host not in {"hatch-egress-proxy", "localhost", "127.0.0.1", "::1"}:
                raise ValueError("Unrecognized Muse proxy. Check the native Tailscale connector before transferring.")
            return host, port
    return "hatch-egress-proxy", port

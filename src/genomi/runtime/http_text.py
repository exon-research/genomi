from __future__ import annotations

import urllib.request
from collections.abc import Callable
from typing import Any

from .http_json import USER_AGENT


def fetch_text(
    url: str,
    *,
    timeout: int = 30,
    accept: str = "text/html,text/plain,*/*",
    user_agent: str = USER_AGENT,
    urlopen: Callable[..., Any] | None = None,
) -> str:
    request = urllib.request.Request(
        url,
        headers={
            "Accept": accept,
            "User-Agent": user_agent,
        },
    )
    open_url = urlopen or urllib.request.urlopen
    with open_url(request, timeout=timeout) as response:
        return response.read().decode("utf-8", "replace")


def fetch_bytes(url: str, *, timeout: int = 30, accept: str = "*/*") -> bytes:
    request = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()

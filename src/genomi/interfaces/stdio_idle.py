"""Release an unused stdio server without interrupting a request or a worker."""

from __future__ import annotations

import os
import queue
import threading
import time
from collections.abc import Iterator
from typing import TextIO

from ..runtime import background_jobs

IDLE_SECONDS = 60 * 60


def _read_lines(fd: int, inbox: queue.Queue[str | Exception | None]) -> None:
    # Use a private descriptor. A daemon blocked on sys.stdin's buffered lock
    # would prevent clean interpreter shutdown while the host keeps it open.
    try:
        with os.fdopen(fd, encoding="utf-8") as stream:
            for line in stream:
                inbox.put(line)
    except Exception as exc:
        inbox.put(exc)
    else:
        inbox.put(None)


def requests(stream: TextIO, *, timeout: float = IDLE_SECONDS) -> Iterator[str]:
    """Only wait on the clock between responses. EOF always disconnects."""
    inbox: queue.Queue[str | Exception | None] = queue.Queue(maxsize=1)
    threading.Thread(
        target=_read_lines, args=(os.dup(stream.fileno()), inbox), daemon=True, name="genomi-stdio"
    ).start()
    while True:
        # Resuming after yield means the response has already been flushed.
        deadline = time.monotonic() + timeout
        while True:
            try:
                line = inbox.get(timeout=max(0.0, deadline - time.monotonic()))
                break
            except queue.Empty:
                from ..lab.agent_runtime import has_active_workspace

                idle_since = background_jobs.workers_idle_since()
                if idle_since is None or has_active_workspace():
                    deadline = time.monotonic() + timeout
                elif idle_since + timeout > time.monotonic():
                    deadline = idle_since + timeout
                else:
                    return
        if line is None:
            return
        if isinstance(line, Exception):
            raise line
        yield line

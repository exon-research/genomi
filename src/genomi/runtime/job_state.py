"""Atomic publication and state transitions for detached jobs."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .external import utc_now
from .paths import genomi_data_root
from .private_storage import (
    atomic_write_private_json,
    open_private_binary_append,
    private_root_for_path,
    read_private_json,
)

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]

JsonObject = dict[str, Any]
ACTIVE_STATUSES = {"queued", "running"}
TERMINAL_STATUSES = {"completed", "failed"}
_held = threading.local()


@contextmanager
def job_lock(path: Path) -> Iterator[None]:
    """Lock a stable sidecar. A signal handler may reenter on its own job."""
    held = getattr(_held, "paths", frozenset())
    if path in held:
        yield
        return
    with open_private_binary_append(path, private_root=private_root_for_path(path, genomi_data_root())) as handle:
        if fcntl is not None:
            fcntl.flock(handle, fcntl.LOCK_EX)
        else:
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        _held.paths = held | {path}
        try:
            yield
        finally:
            _held.paths = held


def read_record(path: str | Path) -> JsonObject:
    value = read_private_json(path)
    if not isinstance(value, dict):
        raise ValueError("background job file must contain a JSON object")
    return value


def write_job(path: str | Path, job: JsonObject) -> None:
    resolved = Path(path)
    payload = {**job, "updated_at": job.get("updated_at") or utc_now()}
    atomic_write_private_json(
        resolved,
        payload,
        private_root=private_root_for_path(resolved, genomi_data_root()),
        default=str,
    )


def update_active_job(
    path: str | Path,
    changes: JsonObject,
    *,
    expected: JsonObject | None = None,
) -> JsonObject:
    """Apply a partial update to the current active record, never a stale snapshot."""
    path = Path(path)
    with job_lock(path.with_suffix(".lock")):
        job = read_record(path)
        if job.get("status") not in ACTIVE_STATUSES:
            return job
        if expected and any(job.get(key) != value for key, value in expected.items()):
            return job
        job.update(changes, updated_at=utc_now())
        write_job(path, job)
        return job

"""Reuse completed immutable index attestations inside one synchronous operation or evidence batch."""

from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class _Attestation:
    fingerprint: tuple
    identity: dict[str, Any]
    readiness: dict[str, Any]


_scope: ContextVar[dict[Path, _Attestation] | None] = ContextVar(
    "agi_read_scope", default=None
)


class SnapshotChanged(ValueError):
    """A second registered revision would mix evidence from different indexes."""


_batch_snapshot: ContextVar[str | None] = ContextVar("agi_batch_snapshot", default=None)


@contextmanager
def single_snapshot_batch():
    if _batch_snapshot.get() is not None:
        yield
        return
    token = _batch_snapshot.set("")
    try:
        with agi_read_scope():
            yield
    finally:
        _batch_snapshot.reset(token)


def check_snapshot(snapshot: str | None) -> None:
    """Reject a conflicting registration before hashing or opening its data."""
    pinned = _batch_snapshot.get()
    if pinned is not None and (not snapshot or (pinned and pinned != snapshot)):
        raise SnapshotChanged("An evidence batch requires one registered genome snapshot.")


def bind_snapshot(snapshot: str | None) -> None:
    if _batch_snapshot.get() is not None:
        check_snapshot(snapshot)
        _batch_snapshot.set(snapshot)


@contextmanager
def agi_read_scope():
    if _scope.get() is not None:
        yield
        return
    cache = {}
    token = _scope.set(cache)
    try:
        yield
    finally:
        cache.clear()
        _scope.reset(token)


def fingerprint(path: Path) -> tuple | None:
    if _scope.get() is None:
        return None
    from .revisions import revision_fingerprint

    return revision_fingerprint(path)


def _current(path: Path) -> _Attestation | None:
    cache = _scope.get()
    entry = cache.get(path.absolute()) if cache else None
    if entry:
        from .revisions import require_same_revision

        require_same_revision(path, entry.fingerprint)
    return entry


def check_registered_file(path: Path) -> None:
    """Path-based AGI helpers must retain the reader's pin across reopens."""
    _current(path)


def verified_identity(path: Path, digest: str, snapshot: str | None):
    entry = _current(path)
    if (
        entry
        and entry.identity["agi_artifact_sha256"] == digest
        and entry.identity.get("agi_snapshot_id") == snapshot
    ):
        return entry.identity
    return None


def completed_readiness(path: Path):
    entry = _current(path)
    return deepcopy(entry.readiness) if entry else None


def remember(path: Path, before: tuple | None, identity: dict, readiness: dict) -> None:
    cache = _scope.get()
    if (
        cache is not None
        and readiness.get("complete")
        and before
        and before == fingerprint(path)
    ):
        cache[path.absolute()] = _Attestation(before, identity, deepcopy(readiness))

"""Keep implicit AGI grants inside one anonymous host and its own jobs."""

from __future__ import annotations

import hashlib
import os
import secrets
from pathlib import Path

_WORKER_SEED = "_GENOMI_JOB_SESSION_SEED"
_seed = secrets.token_hex(16)


def begin_anonymous_session() -> None:
    global _seed
    _seed = secrets.token_hex(16)


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=begin_anonymous_session)


def anonymous_session_id() -> str:
    # Changing workspaces can narrow this scope, never identify a chat.
    identity = f"{_seed}:{Path.cwd().resolve()}"
    return "anonymous-" + hashlib.sha256(os.fsencode(identity)).hexdigest()[:32]


def worker_environment() -> dict[str, str]:
    """Pass the seed to a job worker without changing the host environment."""
    from .storage import context_scope

    env = os.environ.copy()
    env.pop(_WORKER_SEED, None)
    if context_scope()["type"] == "anonymous":
        env[_WORKER_SEED] = _seed
    return env


def inherit_worker_session() -> None:
    """Consume the private handoff only in a worker, before executing any job."""
    global _seed
    seed = os.environ.pop(_WORKER_SEED, None)
    if seed:
        _seed = seed

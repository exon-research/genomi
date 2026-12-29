from __future__ import annotations

import argparse
import contextlib
import os
import signal
import threading
import traceback
from pathlib import Path
from typing import Any

from ..operations import OperationError, call_operation
from . import file_digests
from .background_jobs import (
    HEARTBEAT_INTERVAL_SECONDS,
    bind_active_job,
    read_job,
    record_heartbeat,
    require_job_context,
)
from .context.anonymous import inherit_worker_session
from .external import utc_now
from .job_context import bound_job_revisions
from .job_state import update_active_job

JsonObject = dict[str, Any]

# Signals worth catching so a terminated worker records a `failed` status
# instead of leaving the job stuck on `running` forever. SIGKILL cannot be
# caught — the heartbeat-staleness check in background_jobs covers that.
_TERMINATION_SIGNALS = ("SIGTERM", "SIGINT", "SIGHUP")


class _Termination(BaseException):
    """Unwind the interrupted operation before writing its terminal record."""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run one Genomi operation background job.")
    parser.add_argument("--job", required=True, help="Path to a Genomi background job JSON file.")
    parser.add_argument("--digest-cache-fd", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    job_path = Path(args.job)
    inherit_worker_session()
    if args.digest_cache_fd is not None:
        os.set_inheritable(args.digest_cache_fd, False)

    stop_heartbeat = threading.Event()
    previous: dict[int, Any] = {}
    try:
        _install_termination_handlers(previous)
        return _run_job(job_path, args.digest_cache_fd, stop_heartbeat)
    except _Termination as exc:
        stop_heartbeat.set()
        _write_failure(job_path, {
            "code": "background_job_signal",
            "message": f"The background worker received signal {exc} and stopped before completing.",
        })
        return 1
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def _run_job(job_path: Path, digest_cache_fd: int | None, stop_heartbeat: threading.Event) -> int:
    try:
        job = read_job(job_path=job_path)
        operation = str(job.get("operation") or "")
        params = job.get("params") or {}
        if not operation:
            raise OperationError("invalid_background_job", "background job is missing operation")
        if not isinstance(params, dict):
            raise OperationError("invalid_background_job", "background job params must be an object")

        state = require_job_context(job)
        now = utc_now()
        job = update_active_job(job_path, {
            "status": "running", "pid": os.getpid(), "started_at": job.get("started_at") or now, "heartbeat_at": now,
        })
        if job.get("status") != "running":
            return 0 if job.get("status") == "completed" else 1

        # Bump the heartbeat on a side thread so liveness stays visible even
        # while call_operation makes no externally observable progress (e.g. a
        # multi-worker parse whose merge has not started).
        heartbeat = threading.Thread(target=_heartbeat_loop, args=(job_path, stop_heartbeat), daemon=True)
        heartbeat.start()

        try:
            with file_digests.use_descriptor(digest_cache_fd), bound_job_revisions(state), bind_active_job(job_path):
                result = call_operation(operation, params)
            if state is not None:
                require_job_context(job)
        finally:
            stop_heartbeat.set()

        final = update_active_job(job_path, {"status": "completed", "result": result, "finished_at": utc_now()})
        return 0 if final.get("status") == "completed" else 1
    except OperationError as exc:
        stop_heartbeat.set()
        _write_failure(job_path, exc.to_job_error())
        return 1
    except Exception as exc:
        stop_heartbeat.set()
        _write_failure(
            job_path,
            {
                "code": "background_job_exception",
                "message": str(exc),
                "traceback": traceback.format_exc(limit=12),
            },
        )
        return 1


def _heartbeat_loop(job_path: Path, stop: threading.Event) -> None:
    while not stop.wait(HEARTBEAT_INTERVAL_SECONDS):
        record_heartbeat(job_path)


def _install_termination_handlers(previous: dict[int, Any]) -> None:
    # The handler is inherited across fork(), so an operation's own
    # multiprocessing Pool workers carry it too. When that Pool finishes and
    # tears down its workers — by sending them SIGTERM, even on success — each
    # forked child would otherwise run this handler and falsely stamp the
    # shared job file as failed while the real worker is still merging results.
    # Only the process that installed the handler (the job worker itself) may
    # record failure; a signalled child just dies quietly.
    owner_pid = os.getpid()
    stopping = False

    def _handle(signum: int, _frame: Any) -> None:
        nonlocal stopping
        if os.getpid() != owner_pid:
            os._exit(128 + signum)
            return
        if not stopping:
            stopping = True
            raise _Termination(signum)

    for name in _TERMINATION_SIGNALS:
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        # signal.signal raises in non-main threads / unsupported platforms.
        with contextlib.suppress(ValueError, OSError):
            previous[sig] = signal.signal(sig, _handle)


def _write_failure(job_path: Path, error: JsonObject) -> None:
    update_active_job(job_path, {"status": "failed", "error": error, "finished_at": utc_now()})


if __name__ == "__main__":
    raise SystemExit(main())

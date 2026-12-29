from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from genomi.interfaces import mcp
from genomi.runtime import background_jobs as jobs
from genomi.runtime import job_worker


@pytest.fixture(autouse=True)
def job_home(tmp_path, monkeypatch):
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path))
    monkeypatch.setenv("GENOMI_SESSION_ID", "lifecycle")
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "1")
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND_TIMEOUT_SECONDS", "0")


OPERATION = "research.list_sources"


def test_worker_completion_during_retry_survives_replay():
    first = jobs.start_operation_job(OPERATION, {})
    original = jobs.find_active_job

    def finish_while_retrying(*args):
        snapshot = original(*args)
        assert snapshot["status"] == "running"
        finished = jobs.wait_for_job(snapshot["job_id"], timeout_seconds=30)
        assert finished["status"] == "completed"
        return snapshot

    with patch.object(jobs, "find_active_job", finish_while_retrying):
        second = jobs.start_operation_job(OPERATION, {})
    assert second["job_id"] == first["job_id"]
    assert second["reused_existing"]
    replay = jobs.read_job(job_id=first["job_id"])
    assert replay["status"] == "completed"
    assert replay["result"]["sources"]


def test_simultaneous_requests_claim_a_single_worker():
    ready = threading.Barrier(2)

    def request(_):
        ready.wait(timeout=10)
        return jobs.start_operation_job(OPERATION, {})

    with (
        patch.object(jobs.subprocess, "Popen", return_value=Mock(pid=os.getpid())) as launch,
        patch.object(jobs, "_reap_detached_process"),
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        pair = list(pool.map(request, range(2)))
    assert pair[0]["job_id"] == pair[1]["job_id"]
    assert sum(bool(j.get("reused_existing")) for j in pair) == 1
    launch.assert_called_once()


def test_reuse_is_a_property_of_the_request():
    with patch.object(jobs.subprocess, "Popen", return_value=Mock(pid=os.getpid())), patch.object(jobs, "_reap_detached_process"):
        first = mcp._call_tool(OPERATION, {})
        second = mcp._call_tool(OPERATION, {})
    assert second["job_id"] == first["job_id"]
    assert (first["reused_existing"], second["reused_existing"]) == (False, True)
    stored = jobs.read_job(job_id=first["job_id"])
    assert jobs.public_job_status(stored)["reused_existing"] is False


def test_interruption_before_launch_does_not_strand_the_next_request():
    with patch.object(jobs.file_digests, "host_scope", side_effect=InterruptedError), pytest.raises(InterruptedError):
        jobs.start_operation_job(OPERATION, {})
    with patch.object(jobs.subprocess, "Popen", return_value=Mock(pid=os.getpid())), patch.object(jobs, "_reap_detached_process"):
        retry = jobs.start_operation_job(OPERATION, {})
    assert (retry["status"], retry["pid"]) == ("running", os.getpid())


@pytest.mark.skipif(jobs.fcntl is None, reason="Needs inherited descriptor locking")
def test_abandoned_launch_releases_its_claim():
    with patch.object(jobs.subprocess, "Popen", side_effect=KeyboardInterrupt), pytest.raises(KeyboardInterrupt):
        jobs.start_operation_job(OPERATION, {})
    path, = jobs.jobs_dir().glob("*.json")
    assert jobs.read_job(job_path=path)["status"] == "failed"
    with patch.object(jobs.subprocess, "Popen", return_value=Mock(pid=os.getpid())), patch.object(jobs, "_reap_detached_process"):
        retry = jobs.start_operation_job(OPERATION, {})
    assert retry["status"] == "running"
    assert Path(retry["job_path"]) != path


def test_late_worker_failure_preserves_the_finished_result():
    path = jobs.jobs_dir() / "done.json"
    jobs.write_job(path, {"status": "completed", "result": {"count": 1}})
    job_worker._write_failure(path, {"code": "background_job_signal"})
    jobs.record_heartbeat(path)
    with jobs.bind_active_job(path):
        jobs.report_job_progress({"count": 2})
    job = jobs.read_job(job_path=path)
    assert (job["status"], job["result"]) == ("completed", {"count": 1})


def test_expired_queue_without_a_launch_log_is_recoverable():
    path = jobs.jobs_dir() / "lost.json"
    jobs.write_job(path, {
        "job_id": "lost", "status": "queued", "operation": OPERATION,
        "params_digest": jobs.operation_params_digest(OPERATION, {}), "created_at": "2000-01-01T00:00:00Z",
    })
    assert jobs.read_job(job_path=path)["error"]["code"] == "background_job_start_failed"
    assert jobs.find_active_job(OPERATION, jobs.operation_params_digest(OPERATION, {})) is None


def test_fast_worker_finishes_before_parent_records_pid():
    def fast_worker(command, **kwargs):
        path = Path(command[command.index("--job") + 1])
        jobs.write_job(path, {**jobs.read_job(job_path=path), "status": "completed", "result": {"count": 42}})
        return Mock(pid=os.getpid())

    with patch.object(jobs.subprocess, "Popen", side_effect=fast_worker), patch.object(jobs, "_reap_detached_process"):
        response = jobs.start_operation_job(OPERATION, {})
    assert (response["status"], response["result"]) == ("completed", {"count": 42})
    assert jobs.wait_for_job(response["job_id"], timeout_seconds=0)["result"] == response["result"]


@pytest.mark.skipif(jobs.fcntl is None, reason="Needs POSIX process signals and file locking")
def test_worker_stops_when_signalled_as_it_takes_the_job_lock():
    import subprocess
    import sys
    import textwrap

    from genomi.runtime.job_state import read_record

    path = jobs.jobs_dir() / "signalled.json"
    jobs.write_job(path, {
        "job_id": "signalled", "operation": OPERATION, "params": {}, "status": "queued",
        "params_digest": jobs.operation_params_digest(OPERATION, {}), "created_at": jobs.utc_now(),
    })
    program = textwrap.dedent("""
        import fcntl
        import signal
        import sys
        from unittest.mock import patch
        from genomi.runtime import job_worker

        original = fcntl.flock
        signalled = False

        def interrupt(handle, flags):
            global signalled
            original(handle, flags)
            if not signalled and flags == fcntl.LOCK_EX:
                signalled = True
                signal.alarm(5)
                signal.raise_signal(signal.SIGTERM)

        with patch.object(fcntl, "flock", interrupt):
            sys.exit(job_worker.main(["--job", sys.argv[1]]))
    """)
    child = subprocess.run([sys.executable, "-c", program, str(path)], timeout=60)
    assert child.returncode == 1
    stored = read_record(path)
    assert stored["status"] == "failed"
    assert stored["error"]["code"] == "background_job_signal"

"""Stdio lifetime tests using a pipe whose host remains connected."""

import os
import subprocess
import sys
import threading
from unittest import mock

from genomi.interfaces import stdio_idle
from genomi.runtime import background_jobs


def test_server_exits_with_a_silent_connected_host():
    script = """
import sys
from genomi.interfaces.stdio_idle import requests
for request in requests(sys.stdin, timeout=0.1):
    print(request.strip(), flush=True)
"""
    with subprocess.Popen(
        [sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as process:
        process.stdin.write("first\nsecond\n")
        process.stdin.flush()
        assert process.stdout.readline() == "first\n"
        assert process.stdout.readline() == "second\n"
        assert process.wait(timeout=10) == 0


def test_active_request_and_buffered_input_survive_timeout():
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd) as reader, os.fdopen(write_fd, "w") as writer:
        writer.write("first\n")
        writer.flush()
        lines = stdio_idle.requests(reader, timeout=0.1)
        assert next(lines) == "first\n"
        threading.Event().wait(0.15)
        writer.write("second\n")
        writer.close()
        assert list(lines) == ["second\n"]


def test_worker_and_lab_protect_session_and_worker_completion_resets_clock():
    from genomi.lab import agent_runtime

    assert stdio_idle.IDLE_SECONDS == 3600
    clock = mock.Mock()
    clock.monotonic.side_effect = lambda: now[0]
    now = [0.0]
    waits = []

    def wait(*, timeout):
        waits.append(timeout)
        now[0] += timeout
        raise stdio_idle.queue.Empty

    with (
        mock.patch.object(stdio_idle, "time", clock),
        mock.patch.object(stdio_idle.queue.Queue, "get", side_effect=wait),
        mock.patch.object(background_jobs, "workers_idle_since", side_effect=[None, 3700, 7500, 7500]),
        mock.patch.object(agent_runtime, "has_active_workspace", side_effect=[True, False, False]),
        open(os.devnull) as stream,
    ):
        assert list(stdio_idle.requests(stream)) == []
    assert waits == [3600, 3600, 3600, 300]


def test_reaper_tracks_only_this_servers_worker():
    release = threading.Event()
    process = mock.Mock(pid=123, wait=release.wait)
    with mock.patch.object(background_jobs, "_workers", set()), mock.patch.object(background_jobs, "_last_worker_exit", 0):
        background_jobs._reap_detached_process(process)
        try:
            assert background_jobs.workers_idle_since() is None
        finally:
            release.set()
            for thread in threading.enumerate():
                if thread.name == "genomi-job-reaper-123":
                    thread.join(timeout=5)
        assert background_jobs.workers_idle_since() > 0

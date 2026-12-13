"""Exercise completion and reuse without accessing existing personal job data."""

import json
import os
import statistics
import tempfile
import threading
import time


def repeat(label, fn, n=5):
    times = []
    for i in range(n):
        start = time.perf_counter()
        result = fn()
        times.append(round((time.perf_counter() - start) * 1000, 2))
        if i == 0:
            expected = result
        assert result == expected
    print(
        label,
        "first_ms",
        times[0],
        "median_all_ms",
        statistics.median(times),
        flush=True,
    )


def run():
    from genomi.runtime import background_jobs as jobs
    from genomi.interfaces import mcp
    from genomi.operations import require_params_in_input_schema

    name = "health_markers.list_domains"
    require_params_in_input_schema(name, {})
    digest = jobs.operation_params_digest(name, {})

    def short():
        job = dict(
            job_id="fast",
            operation=name,
            params={},
            params_digest=digest,
            status="queued",
        )
        path = jobs.jobs_dir() / "fast.json"
        jobs.write_job(path, job)
        worker = threading.Timer(
            0.04,
            lambda: jobs.write_job(
                path, dict(job, status="completed", result={"count": 1})
            ),
        )
        worker.start()
        result = jobs.wait_for_job("fast")
        worker.join()
        assert result["result"]["count"] == 1

    def call():
        payload = mcp.handle_request(
            dict(
                jsonrpc="2.0",
                id=1,
                method="tools/call",
                params=dict(name="genomi.invoke", arguments=dict(tool=name, params={})),
            ),
            transport="stdio",
        )
        assert not payload["result"].get("isError")
        return json.loads(payload["result"]["content"][0]["text"])

    repeat("40ms completion", short)
    repeat("small history", call, 6)
    template = json.loads(next(jobs.jobs_dir().glob("health*.json")).read_text())
    print("history file bytes", len(json.dumps(template, indent=2)))
    for i in range(len(list(jobs.jobs_dir().glob("*.json"))), 2000):
        key = jobs._new_job_id(name)
        path = jobs.jobs_dir() / (key + ".json")
        path.write_text(json.dumps(dict(template, job_id=key), indent=2))
    repeat("active search", lambda: jobs.find_active_job(name, digest))
    repeat("large history", call, 6)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        os.environ.update(
            HOME=tmp,
            GENOMI_HOME=tmp,
            GENOMI_CONTEXT="",
            GENOMI_SESSION_ID="synthetic",
            GENOMI_MCP_BACKGROUND="1",
        )
        run()

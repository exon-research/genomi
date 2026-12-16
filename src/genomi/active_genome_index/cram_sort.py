"""Sort a SAM stream into bounded in-memory batches and merge reference-bound CRAM runs."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading

from .identity import source_content_sha256
from .import_space import SpaceLimit, _RESERVE, remaining, record_peak

_BATCH = 384 << 20
_FAN_IN = 16


def _batches(stream):
    header = bytearray()
    line = stream.readline()
    while line.startswith(b"@"):
        header.extend(line)
        line = stream.readline()
    if not header or not line:
        raise ValueError("missing_alignment_records")
    while line:
        block = bytearray(header)
        while line:
            block.extend(line)
            if len(block) >= _BATCH:
                break
            line = stream.readline()
        yield block
        line = stream.readline()


@contextmanager
def _producer(command, block=None):
    """Drain output while feeding SAM. Fail even if the encoder accepts a truncated pipe."""
    failure = []
    with subprocess.Popen(command, stdin=subprocess.PIPE if block else subprocess.DEVNULL,
                          stdout=subprocess.PIPE) as process:
        def send():
            try:
                with process.stdin:
                    process.stdin.write(block)
            except OSError as exc:
                failure.append(exc)

        writer = threading.Thread(target=send) if block else None
        if writer:
            writer.start()
        try:
            yield process.stdout
            if writer:
                writer.join()
            if process.wait() or failure:
                raise ValueError("alignment_subprocess_failed")
        finally:
            if process.poll() is None:
                process.kill()
            if writer:
                writer.join()


def _sum_files(folder):
    return sum(p.stat().st_size for p in folder.iterdir() if p.is_file())


def _run(command, target, limit, block=None):
    folder = target.parent
    used = _sum_files(folder)
    allowed = min(limit - used, shutil.disk_usage(folder).free - _RESERVE)
    pending = target.with_suffix(".partial")
    try:
        with _producer(command, block) as stream, pending.open("xb") as out:
            while chunk := stream.read(1 << 20):
                if len(chunk) > allowed or shutil.disk_usage(folder).free < _RESERVE + len(chunk):
                    raise SpaceLimit(limit, used, shutil.disk_usage(folder).free)
                out.write(chunk)
                allowed -= len(chunk)
                used += len(chunk)
        if not pending.stat().st_size:
            raise ValueError("empty_alignment_output")
        os.replace(pending, target)
        return used
    finally:
        pending.unlink(missing_ok=True)


def _merge(runs, executable, reference, threads, limit):
    """Bound open files and retire each group only after its successor closes."""
    peak = 0
    level = 0
    while len(runs) > 1:
        successors = []
        for i in range(0, len(runs), _FAN_IN):
            group = runs[i:i + _FAN_IN]
            if len(group) == 1:
                successors.extend(group)
                continue
            target = group[0].parent / f"merged-{level}-{i}.cram"
            command = [executable, "merge", "-@", str(threads), "-c", "-p", "--no-PG",
                       "--reference", str(reference), "-O", "cram", "-o", "-", *map(str, group)]
            peak = max(peak, _run(command, target, limit))
            for source in group:
                source.unlink()
            successors.append(target)
        runs = successors
        level += 1
    return runs[0], peak


def compact_sort(command, executable, reference, target, threads, limit):
    # Only the completed, content-checked coordinate alignment is a restart point.
    # A partial aligner stream must never be treated as a complete read set.
    limit = remaining(limit)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        folder = Path(tmp)
        runs = []
        peak = 0
        with _producer(command) as stream:
            for batch in _batches(stream):
                out = folder / f"run-{len(runs)}.cram"
                sort = [executable, "sort", "--no-PG", "-m", "768M", "-@", "2",
                        "-T", str(folder / "overflow"), "--reference", str(reference), "-O", "cram", "-"]
                peak = max(peak, _run(sort, out, limit, batch))
                runs.append(out)
        final, merged_peak = _merge(runs, executable, reference, threads, limit)
        subprocess.run([executable, "quickcheck", str(final)], check=True)
        os.replace(final, target)
        record_peak(max(peak, merged_peak))
        return {"alignment_peak_bytes": max(peak, merged_peak), "sorted_runs": len(runs)}


def checkpoint_inputs(paths, command):
    return {"sha256": [source_content_sha256(p) for p in paths],
            "command": hashlib.sha256(json.dumps(command).encode()).hexdigest()}


def reusable(path, manifest, inputs):
    if not manifest or manifest.get("checkpoint") != inputs or path.is_symlink() or not path.is_file():
        return False
    return manifest.get("alignment_sha256") == source_content_sha256(path)

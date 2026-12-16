"""Account for files created by one locked import, independently of the user's originals."""
from __future__ import annotations

from contextvars import ContextVar
from pathlib import Path
import os
import shutil
import sqlite3
import threading

_RESERVE = 512 << 20
_current: ContextVar[ImportSpace | None] = ContextVar("import_space", default=None)


class SpaceLimit(RuntimeError):
    def __init__(self, limit, used, free):
        self.details = dict(input_bytes=limit, workspace_bytes=used, free_bytes=free)
        super().__init__("insufficient_import_space")


def _sizes(root):
    seen = {}
    for parent, _, files in os.walk(root):
        for name in files:
            path = Path(parent) / name
            try:
                if not path.is_symlink():
                    s = path.stat()
                    seen[s.st_dev, s.st_ino] = s.st_size
            except FileNotFoundError:
                continue
    return seen


class ImportSpace:
    """Sample the private workspace and check free space at write boundaries.

    The new snapshot can itself exceed a small compressed input. Enforce
    the aggregate cap on request or for large sequencing imports.
    """

    def __init__(self, root, input_bytes, *, cap=False):
        self.root = root
        self.limit = input_bytes
        self.cap = cap
        self.peak = 0
        self.error = None
        self.stop = threading.Event()
        self.worker = threading.Thread(target=self._sample, daemon=True)

    def _sample(self):
        while not self.stop.wait(.25):
            self.measure()
            if self.error:
                break

    def measure(self):
        used = sum(max(0, size - self.initial.get(key, 0)) for key, size in _sizes(self.root).items())
        free = shutil.disk_usage(self.root).free
        self.peak = max(used, self.peak)
        if free < _RESERVE or (self.cap and used > self.limit):
            self.error = SpaceLimit(self.limit, used, free)
        return used

    def check(self):
        if self.error:
            raise self.error

    def __enter__(self):
        self.initial = _sizes(self.root)
        # Charge resumable intermediates even when they predate the retry.
        for key in _sizes(self.root / "partitions"):
            self.initial.pop(key, None)
        self.measure()
        self.check()
        self.token = _current.set(self)
        self.worker.start()
        return self

    def __exit__(self, *exc):
        finished = self.stop.is_set()
        self.stop.set()
        self.worker.join()
        _current.reset(self.token)
        if not finished and exc[1] is None:
            self.measure()
        if (self.cap and isinstance(exc[1], sqlite3.Error)
                and getattr(exc[1], "sqlite_errorcode", None) == sqlite3.SQLITE_FULL):
            self.error = SpaceLimit(self.limit, self.peak, shutil.disk_usage(self.root).free)
        if self.error and exc[1] is not self.error:
            raise self.error from exc[1]

    def finish(self):
        # Do not report an interrupted intake after the active revision is pinned.
        if self.stop.is_set():
            return self.peak
        self.stop.set()
        self.worker.join()
        self.measure()
        self.check()
        return self.peak

    def interrupt(self):
        return int(self.error is not None)


def remaining(limit):
    scope = _current.get()
    if scope:
        used = scope.measure()
        scope.check()
        if scope.cap:
            return min(limit, scope.limit - used)
    return limit


def check_workspace(db=None):
    scope = _current.get()
    if scope:
        scope.measure()
        scope.check()
        if db is not None:
            db.set_progress_handler(scope.interrupt, 100000)
            if scope.cap:
                page = db.execute("pragma page_size").fetchone()[0]
                # Only bytes already on disk were included in measure().
                # page_count can include dirty pages still in SQLite's cache.
                path = db.execute("pragma database_list").fetchone()[2]
                if not path:
                    return
                allocated = Path(path).stat().st_size
                maximum = (allocated + remaining(scope.limit)) // page
                if not maximum:
                    raise SpaceLimit(scope.limit, scope.peak, shutil.disk_usage(scope.root).free)
                applied = db.execute(f"pragma max_page_count={maximum}").fetchone()[0]
                if applied > maximum:
                    raise SpaceLimit(scope.limit, scope.peak, shutil.disk_usage(scope.root).free)


def record_peak(value):
    scope = _current.get()
    if scope:
        scope.peak = max(scope.peak, value)


def finish_workspace():
    scope = _current.get()
    return scope.finish() if scope else None


def input_size(paths):
    return sum(p.stat().st_size if p.is_file() else sum(_sizes(p).values()) for p in paths)


def bounded_workspace():
    scope = _current.get()
    return bool(scope and scope.cap)


def require_capacity(size):
    """Check known output sizes before copying bytes, including a resumed workspace."""
    if size < 0:
        raise ValueError("invalid_output_size")
    scope = _current.get()
    if not scope:
        return 0
    used = scope.measure()
    scope.check()
    free = shutil.disk_usage(scope.root).free
    if free < _RESERVE + size or (scope.cap and used + size > scope.limit):
        raise SpaceLimit(scope.limit, used, free)
    return used


def reserve_revision(size):
    """SQLite backup has to coexist with the build until the registry pins it."""
    record_peak(require_capacity(size) + size)

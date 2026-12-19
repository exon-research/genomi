"""One approved Muse operation, across runtime replacements. No proxy or session credentials."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import tempfile
import time

from .bundle import NAMES, require

LIFETIME = 6 * 3600


def regular(path):
    mode = path.lstat().st_mode
    return stat.S_ISREG(mode) and not mode & 0o077


def private_dir(path):
    mode = path.lstat().st_mode
    return stat.S_ISDIR(mode) and not mode & 0o077


@contextmanager
def workspace(home):
    root = home / "transfer" / "tailnet"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    require(private_dir(root), "Expected a private staging directory")
    with (root / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for old in root.glob("job-*"):
            if old.is_dir() and not old.is_symlink() and time.time() - old.stat().st_mtime > 86400:
                shutil.rmtree(old)
        yield root


@contextmanager
def staging(home):
    with workspace(home) as root, tempfile.TemporaryDirectory(prefix="job-", dir=root) as directory:
        yield Path(directory)


def save(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        out.write(json.dumps(data).encode())
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, path)


class Checkpoint:
    def __init__(self, root, job):
        require(re.fullmatch("[a-f0-9]{32}", job), "Invalid transfer ID")
        self.job = job
        self.directory = root / ("job-" + job)
        self.path = self.directory / "state.json"
        self.state = {}

    @classmethod
    def begin(cls, root, options):
        for path in root.glob("job-*/state.json"):
            if private_dir(path.parent) and regular(path):
                prior = json.loads(path.read_text())
                if prior["expires"] > time.time():
                    require(prior["options"] == options, "A different transfer is pending")
                    current = cls(root, path.parent.name[4:])
                    current.state = prior
                    return current
                shutil.rmtree(path.parent)
        current = cls(root, secrets.token_hex(16))
        current.directory.mkdir(mode=0o700)
        current.update(options=options, nonce=secrets.token_hex(16), expires=int(time.time()) + LIFETIME)
        return current

    def schedule(self):
        """The Muse agent owns the native cron tool. Give it one idempotent task."""
        return {
            "status": "scheduled" if self.state.get("cron_id") else "schedule_required",
            "job": self.job,
            "cron": {
                "name": "genomi-transfer-" + self.job,
                "interval_minutes": 10,
                "expires": self.state["expires"],
                "command": ["python3", "muse_transfer.py", "resume", self.job],
                **({"id": self.state["cron_id"]} if self.state.get("cron_id") else {}),
            },
        }

    def bind(self, cron_id):
        current = self.state.get("cron_id")
        if cron_id is not None:
            require(cron_id.strip() == cron_id and 0 < len(cron_id) <= 256 and cron_id.isprintable(),
                    "Invalid cron ID")
            require(not current or current == cron_id, "Different schedule already registered")
            if not current:
                self.update(cron_id=cron_id)
        return self.state.get("cron_id")

    def update(self, **fields):
        self.state.update(fields)
        save(self.path, self.state)

    def load(self):
        if not self.directory.exists():
            return "inactive"
        require(private_dir(self.directory) and regular(self.path), "Invalid checkpoint")
        self.state = json.loads(self.path.read_text())
        if time.time() >= self.state["expires"]:
            self.clear()
            return "expired"
        return "pending"

    def clear(self):
        shutil.rmtree(self.directory)

    def adopt(self, bundle, name, expected_digest):
        """Reclaim only matching ciphertext, including an interrupted final block."""
        target = bundle.paths[name]
        candidates = [target] if target.exists() else []
        for folder in self.directory.parent.glob("job-*"):
            if folder == self.directory or not private_dir(folder) or (folder / "state.json").exists():
                continue
            path = folder / target.name
            if path.exists() and regular(path):
                candidates.append(path)
        for path in candidates:
            require(regular(path), "Invalid checkpoint file")
            count = path.stat().st_size
            if not count or count > bundle.receipt[name]["size"]:
                continue
            with path.open("rb") as f:
                digest = hashlib.file_digest(f, "sha256").hexdigest()
            if digest == expected_digest(count):
                if path != target:
                    os.replace(path, target)
                    if not any(path.parent.iterdir()):
                        path.parent.rmdir()
                return count
        if target.exists():
            require(regular(target), "Invalid checkpoint file")
            target.unlink()
        target.touch(mode=0o600, exist_ok=False)
        return 0

    def recover_export(self, bundle):
        receipt = self.state["receipt"]
        bundle.validate(receipt)
        for name in NAMES:
            if name in receipt:
                path = bundle.paths[name]
                require(regular(path) and path.stat().st_size == receipt[name]["size"], "Missing ciphertext")
                with path.open("rb") as f:
                    require(hashlib.file_digest(f, "sha256").hexdigest() == receipt[name]["sha256"],
                            "Changed ciphertext")
        bundle.receipt = receipt
        return receipt

"""Check the public Genomi branch and apply one confirmed Muse update."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

UPSTREAM = "https://github.com/exon-research/genomi.git"
BRANCH = "refs/heads/master"
DAY = 24 * 60 * 60
COMMIT = re.compile("[a-f0-9]{40}")


def _git(repo: Path, *args: str, timeout: int = 5) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, timeout=timeout,
    ).stdout.strip()


def _install(repo: Path, skill: Path, settings: dict, target: str) -> None:
    # Keep the current response profile in the existing registry. Never replay
    # an import, a forced download, or an access grant.
    python = settings["python"]
    command = [
        python, "scripts/install_for_agents.py", "--muse",
        "--genomi-home", str(repo.parent), "--host-skill-dir", str(skill.parent),
        "--libraries", settings["libraries"],
    ]
    if settings["skip_package"]:
        command.append("--skip-package")
        changed = _git(repo, "diff", "--name-only", settings["installed_commit"], target,
                       "--", "pyproject.toml", "setup.py", "setup.cfg", "uv.lock")
        if changed:
            subprocess.run(["uv", "pip", "install", "--python", python, "-e", str(repo)],
                           cwd=repo, check=True, stdout=sys.stderr)
    if pin := settings.get("pharmcat_version"):
        command.extend(["--pharmcat-version", pin])
    subprocess.run(command, cwd=repo, check=True, stdout=sys.stderr)


def _check(repo: Path, current: str, settings: dict, if_due: bool) -> dict:
    # No fetch or checkout on a reminder. Only request the public ref.
    target, ref = _git(repo, "ls-remote", "--exit-code", UPSTREAM, BRANCH,
                       timeout=3 if if_due else 15).split()
    if ref != BRANCH or not COMMIT.fullmatch(target):
        return {"status": "unavailable"}
    versions = {"current_commit": current, "latest_commit": target, "libraries": settings["libraries"]}
    if target == current == settings["installed_commit"]:
        return {"status": "up_to_date", **versions}
    if target == current:
        question = f"Finish setting up Genomi {target[:8]} on Muse with your saved settings?"
        status = "setup_incomplete"
    else:
        question = f"Update Genomi on Muse from {current[:8]} to {target[:8]} with your saved settings?"
        status = "update_available"
    return {"status": status, "ask_user": {"question": question}, **versions}


def _update(skill: Path, home: Path, *, if_due: bool, approved: tuple[str, str] | None) -> dict:
    repo = home / "genomi"
    if not (repo / ".git").is_dir() or (repo / "integrations/muse/muse_update.py").resolve() != Path(__file__).resolve():
        return {"status": "unsupported_checkout"}
    state = home / "muse-install.json"
    settings = json.loads(state.read_text())
    if not (isinstance(settings, dict) and isinstance(settings.get("libraries"), str)
            and isinstance(settings.get("skip_package"), bool)
            and COMMIT.fullmatch(str(settings.get("installed_commit")))
            and Path(settings.get("python", "")).is_absolute()):
        return {"status": "invalid_settings"}
    if not os.access(settings["python"], os.X_OK):
        return {"status": "interpreter_missing"}
    if (_git(repo, "config", "--local", "--get", "remote.origin.url") not in
            (UPSTREAM, UPSTREAM.removesuffix(".git")) or _git(repo, "branch", "--show-current") != "master"):
        return {"status": "unsupported_checkout"}
    current = _git(repo, "rev-parse", "HEAD")
    if _git(repo, "status", "--porcelain"):
        return {"status": "local_changes"}
    if approved is None:
        return _check(repo, current, settings, if_due)
    if current != approved[0] or not COMMIT.fullmatch(approved[1]):
        return {"status": "confirmation_expired"}
    _git(repo, "fetch", "--no-tags", UPSTREAM, BRANCH, timeout=120)
    target = _git(repo, "rev-parse", "FETCH_HEAD")
    if (target != approved[1] or current != _git(repo, "rev-parse", "HEAD")
            or _git(repo, "branch", "--show-current") != "master" or _git(repo, "status", "--porcelain")):
        return {"status": "confirmation_expired"}
    if target == current == settings["installed_commit"]:
        return {"status": "up_to_date", "installed_commit": current}
    if target != current:
        if _git(repo, "merge-base", current, target) != current:
            return {"status": "history_diverged"}
        _git(repo, "merge", "--ff-only", target, timeout=60)
    if _git(repo, "rev-parse", "HEAD") != target:
        return {"status": "confirmation_expired"}
    try:
        _install(repo, skill, settings, target)
    except (OSError, subprocess.SubprocessError):
        return {"status": "setup_incomplete", "current_commit": target}
    if json.loads(state.read_text()).get("installed_commit") != target:
        return {"status": "setup_incomplete", "current_commit": target}
    return {"status": "updated", "installed_commit": target, "libraries": settings["libraries"]}


def update(*, if_due: bool = False, approved: tuple[str, str] | None = None) -> dict:
    """Serialize checks and installs per home, also across separate Muse chats."""
    skill = Path(__file__).absolute().parent
    try:
        home = (skill / "genomi").resolve(strict=True).parent.parent
        lock = home / ".muse-update-check"
        with os.fdopen(os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+") as stamp:
            fcntl.flock(stamp, fcntl.LOCK_EX | fcntl.LOCK_NB)
            now = time.time()
            if if_due and 0 <= now - float(stamp.read() or 0) < DAY:
                return {"status": "not_due"}
            if not approved:
                stamp.seek(0)
                stamp.write(str(now))
                stamp.truncate()
            return _update(skill, home, if_due=if_due, approved=approved)
    except BlockingIOError:
        return {"status": "busy"}
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return {"status": "unavailable"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    check = commands.add_parser("check")
    check.add_argument("--if-due", action="store_true")
    apply = commands.add_parser("apply")
    apply.add_argument("--current", required=True)
    apply.add_argument("--target", required=True)
    apply.add_argument("--confirmed-by-user", action="store_true", required=True)
    args = parser.parse_args()
    if args.action == "apply":
        result = update(approved=(args.current, args.target))
    else:
        result = update(if_due=args.if_due)
    print(json.dumps(result))
    success = {"up_to_date", "updated"} if args.action == "apply" else {
        "up_to_date", "not_due", "update_available", "setup_incomplete",
    }
    return int(result["status"] not in success)


if __name__ == "__main__":
    raise SystemExit(main())

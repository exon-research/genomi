"""Run on both computers for a single user-approved, index-only Tailscale migration."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
if not __package__:
    sys.path.insert(0, str(ROOT))

from integrations.muse.muse_session import session  # noqa: E402
from integrations.tailscale.bundle import Bundle, invoke, require  # noqa: E402
from integrations.tailscale.desktop import Desktop  # noqa: E402
from integrations.tailscale.devices import PORT, address, discover  # noqa: E402
from integrations.tailscale.muse import Muse  # noqa: E402


@contextmanager
def staging(home):
    """The private home has space for large files even on hosts with a small /tmp."""
    root = home / "transfer" / "tailnet"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    require(not root.is_symlink() and not root.stat().st_mode & 0o077, "Expected a private staging directory")
    with (root / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Reap workspaces left by a power loss, only under our exclusive lock.
        for old in root.glob("job-*"):
            if old.is_dir() and not old.is_symlink() and time.time() - old.stat().st_mtime > 86400:
                shutil.rmtree(old)
        with tempfile.TemporaryDirectory(prefix="job-", dir=root) as directory:
            yield Path(directory)


def report(**values):
    print(json.dumps(values), flush=True)


class Endpoint:
    def __init__(self, client, directory, *, snapshot=None, profile=None, journal=False, pin=None):
        require(bool(snapshot) != bool(profile), "Select one direction")
        self.sending = bool(snapshot)
        self.client = client
        self.bundle = Bundle(directory, journal)
        self.snapshot = snapshot
        self.profile = profile
        self.pin = pin
        self.recipient = None if self.sending else invoke(client, "prepare_transfer")["recipient"]

    def verify_recipient(self, recipient):
        require(isinstance(recipient, str) and recipient.startswith("age1") and len(recipient) == 62,
                "Invalid recipient")
        require(not self.pin or self.pin == recipient, "Receiver identity changed")

    def export(self, recipient):
        self.verify_recipient(recipient)
        receipt = self.bundle.export(self.client, self.snapshot, recipient)
        report(status="exported", recipient=recipient, receipt=receipt)
        return receipt

    def restore(self):
        return self.bundle.restore(self.client, self.profile)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=["desktop", "muse"])
    parser.add_argument("--desktop", type=address, help="The chosen desktop's Tailscale IPv4 on Muse")
    parser.add_argument("--peer", help="Muse's exact Tailscale name or IPv4 on the desktop")
    parser.add_argument("--proxy-port", type=int, help="HTTP proxy port of the native Muse Tailscale connector")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--send-snapshot", help="Exact approved, currently selected snapshot")
    action.add_argument("--receive-profile", help="Confirmed receiving nickname")
    parser.add_argument("--recipient", help="Pin a previously verified age recipient when sending")
    parser.add_argument("--with-journal", action="store_true")
    parser.add_argument("--confirmed-by-user", action="store_true", required=True)
    args = parser.parse_args()
    if args.role == "muse":
        if not args.desktop or not 1 <= (args.proxy_port or 0) <= 65535 or args.peer:
            parser.error("Muse needs --desktop and the native connector's --proxy-port")
    elif args.desktop or args.proxy_port is not None:
        parser.error("The desktop discovers its address from Tailscale")
    if args.recipient and not args.send_snapshot:
        parser.error("--recipient pins the receiver when sending")
    if args.role == "desktop":
        local, peer = discover(args.peer or "muse")
    command = (ROOT.parent / "bin/genomi").resolve(strict=True)
    home = command.parent.parent
    os.umask(0o077)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    with staging(home) as directory, session(command) as client:
        ep = Endpoint(client, directory, snapshot=args.send_snapshot, profile=args.receive_profile,
                      journal=args.with_journal, pin=args.recipient)
        if args.role == "desktop":
            with Desktop(local, peer, ep) as server:
                report(status="listening", desktop=local, peer=peer, port=PORT, recipient=ep.recipient)
                server.wait()
        else:
            Muse(args.desktop, args.proxy_port).run(ep)
        receipt = ep.bundle.receipt
    report(status="verified", receipt=receipt)


if __name__ == "__main__":
    try:
        main()
    except BlockingIOError:
        sys.exit("Another transfer is active for this Genomi home.")
    except RuntimeError:
        sys.exit("Genomi did not verify the migration. Check the selected snapshot, recipient and profile.")
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))

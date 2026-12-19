"""Run on both computers for a single user-approved, index-only Tailscale migration."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import sys

ROOT = Path(__file__).resolve().parents[2]
if not __package__:
    sys.path.insert(0, str(ROOT))

from integrations.muse.muse_session import session  # noqa: E402
from integrations.tailscale.bundle import Bundle, invoke, require  # noqa: E402
from integrations.tailscale.checkpoint import Checkpoint, staging, workspace  # noqa: E402
from integrations.tailscale.desktop import Desktop  # noqa: E402
from integrations.tailscale.devices import PORT, address, discover  # noqa: E402
from integrations.tailscale.muse import Muse  # noqa: E402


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

    def restore(self, *, recovering=False, verify_only=False):
        return self.bundle.restore(self.client, self.profile, recovering=recovering, verify_only=verify_only)


def resumable(home, command, job, cron_id, *, verify_only=False):
    with workspace(home) as root:
        checkpoint = Checkpoint(root, job)
        status = checkpoint.load()
        if status != "pending":
            report(status=status, job=job)
            return
        schedule = checkpoint.bind(cron_id)
        if not schedule:
            report(**checkpoint.schedule())
            return
        options = checkpoint.state["options"]
        host = address(options["desktop"])
        restarting = checkpoint.state.get("started", False)
        if verify_only:
            require(restarting and options["endpoint"]["profile"] and "receipt" in checkpoint.state
                    and "journal" not in checkpoint.state["receipt"], "Expected a pending index-only receipt")
        with session(command) as client:
            ep = Endpoint(client, checkpoint.directory, **options["endpoint"])
            if not restarting:
                checkpoint.update(started=True)
            report(status="resuming" if restarting else "starting", job=job, cron_id=schedule)
            Muse(host, options["port"]).run(ep, checkpoint, restarting=restarting, verify_only=verify_only)
        checkpoint.clear()
        report(status="verified", job=job, receipt=ep.bundle.receipt, delete_cron=schedule)


def main():
    command = ROOT.parent / "bin/genomi"
    home = command.parent.parent
    os.umask(0o077)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    if sys.argv[1:2] == ["resume"]:
        parser = argparse.ArgumentParser(description="Continue only the specified pending Muse transfer.")
        parser.add_argument("job")
        parser.add_argument("--cron-id", help="ID returned by Muse after registering the recovery task")
        parser.add_argument("--verify-only", action="store_true",
                            help="Verify an already registered index-only restore without downloading or restoring")
        args = parser.parse_args(sys.argv[2:])
        try:
            resumable(home, command.resolve(strict=True), args.job, args.cron_id, verify_only=args.verify_only)
        except BlockingIOError:
            report(status="busy")
        return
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
        parser.error("The desktop accepts no Muse connector or scheduling options")
    if args.recipient and not args.send_snapshot:
        parser.error("--recipient pins the receiver when sending")
    command = command.resolve(strict=True)
    options = dict(snapshot=args.send_snapshot, profile=args.receive_profile,
                   journal=args.with_journal, pin=args.recipient)
    if args.role == "muse":
        with workspace(home) as root:
            request = dict(desktop=args.desktop, port=args.proxy_port, endpoint=options)
            report(**Checkpoint.begin(root, request).schedule())
        return
    local, peer = discover(args.peer or "muse")
    with staging(home) as directory, session(command) as client:
        ep = Endpoint(client, directory, **options)
        with Desktop(local, peer, ep) as server:
            report(status="listening", desktop=local, peer=peer, port=PORT, recipient=ep.recipient)
            server.wait()
        receipt = ep.bundle.receipt
    report(status="verified", receipt=receipt)


if __name__ == "__main__":
    try:
        main()
    except BlockingIOError:
        sys.exit("Another transfer is active for this Genomi home.")
    except RuntimeError as exc:
        detail = exc.args[0] if exc.args and isinstance(exc.args[0], dict) else {}
        error = detail.get("error", {})
        code = error.get("code") if isinstance(error, dict) else error
        if not isinstance(code, str) or not code.isidentifier() or len(code) > 96:
            code = "genomi_operation_failed"
        report(status="unverified", error=code)
        sys.exit(1)
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))
